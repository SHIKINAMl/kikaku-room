"""Discordボット本体。"""
import asyncio
import logging
import re
import shutil
from collections import defaultdict
from pathlib import Path

import discord
from discord import app_commands

from . import admin, ai, assets, desk, docs_sync, plaza, polls, roles, rooms, server, state, stick, takeover, topics, tracker, upkeep, voice
from . import config as config_module
from . import hub  # noqa: F401 （読み込むと、ボタンの処理が登録される）
from . import talk as talk_module
from .agent import Setup, Turn
from .common import Common
from .github import GitHub, GitHubError
from .settings import COMMON, KINDS, LFS, VISIBILITY, Settings
from .store import Store
from .text import cut
from .ui import BLUE, GREEN, QUIET, Act, DiscordUI, Modal, Refuse, SafeView, buttons, explain_error, field, on, say
from .workspace import DOCS_BRANCH, GitError, Workspace

log = logging.getLogger("kikaku-room")
NAME = "企画ルーム"
_VERSION = Path(__file__).parent / "VERSION"
VERSION = _VERSION.read_text(encoding="utf-8").strip() if _VERSION.exists() else "不明"
EVERY = 90   # GitHubを見に行く間隔（秒）
GUIDES = {
    "bug_ch": "**不具合を1件につき1つ、投稿してください。**\n1. 右上の「新しい投稿」を押し、題名に何が起きたかを短く書く\n2. 本文に、何をしたら、どうなったか、本当はどうなるはずかを書く（画像や動画があると助かります）\n"
              "3. 投稿すると、ボットがスレッドの中に**ボタン**を出します。話がまとまったら **［Issueにする］** のボタンを押す\n\n直ると、同じスレッドに結果が届きます。",
    "talk_ch": "**新機能、仕様変更、公開の準備などを、1つの話題につき1つ投稿してください。**\n投稿すると、ボットがスレッドの中に**ボタン**を出します。\n- **［Issueにする］** 作業として登録する\n"
               "- **［投票で決める］** 選択肢を出して決める\n- **［会議で話す］** 次の会議の議題に入れる",
    "asset_ch": "**絵・音・3Dの依頼と提出の場所です。素材1つにつき1つ投稿してください。**\n投稿すると、ボットがスレッドの中に**ボタン**を出します。\n- 作ってほしいとき: **［依頼にする］** を押す\n"
                "- できたとき: スレッドにファイルを投稿し、出てくる **［提出する］** を押す\n\nGitHubを使わなくても参加できます。"}
FILES = Path(__file__).parent / "repo_files"
PERMISSIONS = discord.Permissions(
    view_channel=True, send_messages=True, send_messages_in_threads=True, create_public_threads=True,
    manage_threads=True, manage_channels=True, manage_roles=True, manage_messages=True, embed_links=True,
    # ここから下は、ほかの人に禁止するために必要（自分が持つ権限しか変えられない）。ボット自身は使わない
    create_private_threads=True, create_instant_invite=True, mention_everyone=True,
    attach_files=True, read_message_history=True, add_reactions=True, pin_messages=True)


def invite_url(app_id: int) -> str:
    return discord.utils.oauth_url(app_id, permissions=PERMISSIONS, scopes=("bot", "applications.commands"))


def overwrites(guild, me, viewer, member, lead) -> dict[str, dict]:
    """look = 閲覧専用、talk = メンバーが書き込める、panel = ボタンと、スレッドの中の書き込みだけ使える。"""
    O = discord.PermissionOverwrite
    see = dict(view_channel=True, read_message_history=True, send_messages=False, send_messages_in_threads=False,
               create_public_threads=False, create_private_threads=False)
    say_ = {**see, "send_messages": True, "send_messages_in_threads": True, "create_public_threads": True, "attach_files": True, "embed_links": True}
    base = {guild.default_role: O(view_channel=False), viewer: O(**see),
            me: O(view_channel=True, send_messages=True, send_messages_in_threads=True, create_public_threads=True,
                  manage_threads=True, manage_messages=True, embed_links=True, attach_files=True, read_message_history=True)}
    return {"look": {**base, member: O(**see), lead: O(**see)}, "talk": {**base, member: O(**say_), lead: O(**say_)},
            "panel": {**base, **{r: O(**{**say_, "send_messages": False, "create_public_threads": False}) for r in (member, lead)}}}


class Bot(discord.Client):
    def __init__(self, cfg, store: Store):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True   # 新しく入った人に気づくため
        super().__init__(intents=intents, allowed_mentions=QUIET)
        self.cfg, self.store = cfg, store
        self.guild_id = cfg.guild_id
        self.tree = app_commands.CommandTree(self)
        self.spaces: dict[int, Workspace] = {}
        self.locks = defaultdict(asyncio.Lock)       # (企画, 種類) ごとに1つずつ実行
        self.tasks: set[asyncio.Task] = set()
        self.settings = Settings(store, cfg)
        self.common = Common(cfg.data_dir / "common")
        self.github = GitHub(cfg.github_token, cfg.github_org, cfg.github_personal)
        self.patrol: asyncio.Task | None = None
        self.flow: dict[int, int] = {}   # 案内より下に重なった投稿の数
        register(self)
        admin.register(self)
        server.register(self)

    # ---- 権限 ----
    def space(self, category_id) -> Workspace:
        if category_id not in self.spaces:
            self.spaces[category_id] = Workspace(self.cfg.data_dir / "projects" / str(category_id))
        return self.spaces[category_id]

    def project_of(self, channel):
        parent = channel.parent if isinstance(channel, discord.Thread) else channel
        category_id = getattr(parent, "category_id", None)
        return self.store.project(category_id) if category_id else None

    @staticmethod
    def has_role(user, *role_ids) -> bool:
        return any(r.id in role_ids for r in getattr(user, "roles", []))

    def is_admin(self, user) -> bool:
        return user.guild_permissions.manage_guild or self.has_role(user, int(self.store.meta("admin_role") or 0))

    def is_lead(self, user, p) -> bool:
        return self.has_role(user, p["lead_role"])

    def is_member(self, user, p) -> bool:
        return self.has_role(user, p["lead_role"], p["member_role"])

    def _open(self, category_id):
        p = self.store.project(category_id)
        if not p or p["archived"]:
            raise Refuse("この企画は保管済みです。")
        return p

    def need_member(self, user, category_id):
        p = self._open(category_id)
        if not self.is_member(user, p):
            raise Refuse("この企画のメンバーだけが使えます。")
        return p

    def need_lead(self, user, category_id, text="まとめ役か管理者だけが使えます。"):
        p = self._open(category_id)
        if not self.is_lead(user, p) and not self.is_admin(user):
            raise Refuse(text)
        return p

    def need_repo(self, category_id):
        p = self._open(category_id)
        if not p["repo"]:
            raise Refuse("まだGitHubとつながっていません。管理者に `/project link` を頼んでください。")
        return p

    # ---- AI ----
    def budget(self, category_id, once: float | None = None) -> float:
        if not self.cfg.ai:
            raise Refuse("ClaudeのAPIキーがまだ設定されていないため、この機能は使えません。")
        left = min(once or self.settings.number(category_id, "turn_limit"),
                   self.settings.number(category_id, "monthly_limit") - self.store.used(category_id),
                   self.settings.number(COMMON, "total_limit") - self.store.used_total())
        if left <= 0:
            raise Refuse("今月の費用の上限（この企画または全体）に達しています。")
        return left

    async def ask(self, category_id, system: str, material: str, deep: bool = False, *, model: str = "", once: float | None = None) -> str:
        """1回だけの問い合わせ。費用を記録して返事を返す。model は設定の名前、once は1回の上限（ドル）。"""
        rules = self.common.rules.strip()
        text, cost = await ai.ask(self.settings.get(category_id, model or ("model_deep" if deep else "model_light")),
                                  system + (f"\n\n共通のルール:\n{rules}" if rules else ""), material, self.budget(category_id, once))
        self.store.add_usage(category_id, cost)
        if not text:
            raise ai.AIError("Claudeの返事が空でした。もう一度試してください。")
        return text

    async def chat(self, category_id, channel, message=None, deep=False, call: str = "") -> None:
        """#企画 や話し合いのスレッドで、Claudeが会話に参加する。call は、投稿ではなくボタンで頼まれた内容。"""
        async with self.locks[category_id, "chat"]:
            p = self.store.project(category_id)
            try:
                budget = self.budget(category_id)
            except Refuse as e:
                await channel.send(f"{'💰' if self.cfg.ai else '🔌'} {e}")
                return
            row = self.store.one("SELECT * FROM sessions WHERE channel_id=?", channel.id)
            newest = message.id if message else row["last_msg"] if row else None
            if message or call:
                after = discord.Object(row["last_msg"]) if row and row["last_msg"] else None
                recent = [m async for m in channel.history(limit=50, **({"before": message} if message else {}), after=after, oldest_first=False)]
                talk = [await self.to_prompt(m, category_id) for m in reversed(recent) if not m.author.bot and m.content]
                place = f"場所: 「{channel.name}」のスレッド" if isinstance(channel, discord.Thread) else "場所: #企画"
                newest = message.id if message else recent[0].id if recent else newest
                prompt = "\n\n".join([place, f"一覧（ほかの話し合いとGitHubの写し）:\n{cut(await talk_module.sync(self, category_id), 9000)}", *(["これまでの会話:\n" + "\n".join(talk)] if talk else []),
                                      "あなたへの呼びかけ:\n" + (await self.to_prompt(message, category_id) if message else call)])
            else:
                prompt = "直前の呼びかけに、もっと深く考えて答え直してください。前の答えの弱い点、見落とし、別の案も示してください。"
            s = self.settings
            setup = Setup(model=s.get(category_id, "model_deep" if deep else "model_light"), web=s.get(category_id, "web") == "on",
                          rules=self.common.rules, skills=tuple(admin.skills_for(self, category_id)), plugin=self.common.plugin)
            ui = DiscordUI(channel, lambda u: self.is_member(u, p), int(s.number(category_id, "wait_minutes")))
            async with channel.typing():
                result = await Turn(self.space(category_id), ui, setup, session_id=row["session_id"] if row else None, budget=budget).run(prompt)
            self.store.run("REPLACE INTO sessions VALUES(?,?,?)", channel.id, result.session_id,
                           newest)
            self.store.add_usage(category_id, result.cost)
            if result.error:
                await channel.send(f"⚠️ {result.error}")
            elif not deep and ui.last:
                await ui.last.edit(view=buttons(Act("deeper", category_id, channel.id, "もっと深く考える")))
            if await self.space(category_id).commit("相談で文書を更新"):
                await channel.send(f"📄 資料を更新しました → <#{p['docs_ch']}>")
                await self.sync_docs(category_id)

    async def to_prompt(self, message, category_id) -> str:
        lines = [f"[{message.author.display_name}] {message.clean_content}"]
        for a in message.attachments:
            if a.size > 10 * 1024 * 1024:
                lines.append(f"（添付 {a.filename} は10MBを超えるため読めません）")
                continue
            name = re.sub(r"[^\w.\-]", "_", a.filename).lstrip(".") or "file"
            folder = self.space(category_id).root / ".git" / "uploads"   # 記録やGitHubには残さない
            folder.mkdir(exist_ok=True)
            await a.save(folder / f"{a.id}_{name}")
            lines.append(f"（添付ファイル: .git/uploads/{a.id}_{name}）")
        return "\n".join(lines)

    # ---- 文書 ----
    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)

        def done(t):
            self.tasks.discard(t)
            if not t.cancelled() and t.exception():
                log.error("処理に失敗", exc_info=t.exception())
        task.add_done_callback(done)

    async def sync_docs(self, category_id, force: bool = False) -> list[str]:
        """#資料 とGitHubに出す。出せなかった文書の名前を返す。"""
        failed = []
        async with self.locks[category_id, "docs"]:
            if channel := self.get_channel(self.store.project(category_id)["docs_ch"]):
                failed = await docs_sync.sync(self.store, category_id, channel, self.space(category_id).documents(), force)
        await self.push_docs(category_id)
        return failed

    async def connect_repo(self, category_id, data: dict, push: bool) -> None:
        """企画とリポジトリをひも付け、今の状況を取り込む。"""
        for table in ("issues", "prs", "branches", "commits", "notices", "releases"):
            self.store.run(f"DELETE FROM {table} WHERE category_id=?", category_id)
        self.store.set_project(category_id, repo=data["full_name"], base=data["default_branch"], public=int(not data["private"]), push_docs=int(push),
                               polled_at=None, board_msg=None, board_hash=None)
        await self.push_docs(category_id)
        await self.visit(category_id, 0)

    async def push_docs(self, category_id):
        p = self.store.project(category_id)
        if not p["repo"] or not p["push_docs"] or not self.github.key(p["repo"]):
            return
        try:
            await self.space(category_id).push(p["repo"], self.github.key(p["repo"]))
            self.store.run("DELETE FROM notices WHERE category_id=? AND key='push'", category_id)
        except GitError as e:
            log.error("文書をGitHubに送れません: %s", e)
            if self.store.once(category_id, "push"):
                await tracker.feed(self, category_id, f"⚠️ 文書をGitHubの `{DOCS_BRANCH}` ブランチに送れませんでした。鍵の「Contents」の権限と、このブランチが保護されていないかを確認してください。")

    async def sync_common(self):
        async with self.locks[COMMON, "docs"]:
            if channel := self.get_channel(int(self.store.meta("shared_ch") or 0)):
                try:
                    await docs_sync.sync(self.store, COMMON, channel, self.common.documents())
                except discord.HTTPException:
                    log.exception("#共通資料 の更新に失敗")

    # ---- チャンネル ----
    async def open_channels(self, guild, category_id) -> None:
        """役割分担が決まったら、開発用のチャンネルを開く。"""
        p, category = self.store.project(category_id), self.get_channel(category_id)
        viewer, member, lead = (guild.get_role(p[k]) for k in ("viewer_role", "member_role", "lead_role"))
        rules = overwrites(guild, guild.me, viewer, member, lead)
        for key, name, topic, tags in (("bug_ch", "バグ報告", "1件につき1つ。何をしたら、どうなったかを書いてください。", ["遊べない", "見た目", "音", "その他"]),
                                       ("talk_ch", "議論", "新機能、仕様変更、公開の準備など。1つの話題につき1つ。", topics.TAGS),
                                       ("asset_ch", "素材", "絵・音・3Dの依頼と提出。素材1つにつき1つ。", ["絵", "音", "3D", "募集中"])):
            if self.get_channel(p[key] or 0):
                continue
            try:
                made = await guild.create_forum(name, category=category, topic=topic, overwrites=rules["talk"],
                                                available_tags=[discord.ForumTag(name=t) for t in tags], default_reaction_emoji="👍")
            except discord.Forbidden:
                raise
            except discord.HTTPException:
                # フォーラムが使えないサーバーでは、普通のチャンネルにして投稿ごとにスレッドを作る
                made = await category.create_text_channel(name, topic=topic, overwrites=rules["talk"])
            self.store.set_project(category_id, **{key: made.id})
        p = self.store.project(category_id)
        await self.dress_forums(category_id)
        if not self.get_channel(p["progress_ch"] or 0):
            made = await category.create_text_channel("進捗", topic="Issue、PR、ブランチの状況（自動。閲覧専用）", overwrites=rules["look"])
            self.store.set_project(category_id, progress_ch=made.id)
            if not p["repo"]:
                await made.send("GitHubとつなぐと、ここに状況が出ます。管理者が `/project link` を実行してください。")
        for key, name, topic in (("meet", "会議", "会議の日時、議題、議事録"), ("test", "テストプレイ", "遊べる版と、遊んだ感想")):
            if not self.get_channel(self.store.place(category_id, key)):
                made = await category.create_text_channel(name, topic=topic, overwrites=rules["panel"])
                self.store.set_place(category_id, key, made.id)
        for key in ("plan", "progress", "meet", "test"):
            await desk.put(self, category_id, key, move=True)

    async def freshen(self, guild, create: bool = False) -> list[str]:
        """ボタンと案内を今の版にそろえる。create なら、足りないチャンネルも作る。うまくいかなかった場所を返す。"""
        bad = []

        async def attempt(name, work):
            try:
                await work
            except (discord.HTTPException, Refuse, TypeError, ValueError) as e:
                log.exception("更新に失敗（%s）", name)
                bad.append(f"{name}（{type(e).__name__}: {cut(str(e), 100)}）")
        for key in ("board", "idea", "shelf"):
            await attempt(desk.PLACES[key][0], desk.put(self, 0, key, move=True))
        for p in self.store.projects():
            if p["archived"]:
                continue
            c = p["category_id"]
            if create and p["confirmed"]:
                await attempt(f"{p['name']}のチャンネル", self.open_channels(guild, c))
            await self.dress_forums(c)
            if room := self.store.one("SELECT thread_id FROM rooms WHERE category_id=? AND kind='take'", c):
                await attempt(f"{p['name']}の引き継ぎ", rooms.refresh(self, room["thread_id"]))
            for key in ("plan", "progress", "meet", "test"):
                await attempt(f"{p['name']}の{desk.PLACES[key][0]}", desk.put(self, c, key, move=True))
        return bad

    async def dress_forums(self, category_id) -> None:
        p = self.store.project(category_id)
        for key, tags in (("bug_ch", ["遊べない", "見た目", "音", "その他"]), ("talk_ch", topics.TAGS), ("asset_ch", ["絵", "音", "3D", "募集中"])):
            try:
                await self.dress_forum(category_id, key, self.get_channel(p[key] or 0), tags)
            except discord.HTTPException as e:
                log.warning("フォーラムの設定を整えられません（%s）: %s", key, e)

    async def dress_forum(self, category_id, key: str, forum, tags: list[str]) -> None:
        """絵文字、タグ、最初の投稿をそろえる。足りないと、管理する人にDiscordの準備リストが出続けるため。"""
        if getattr(forum, "type", None) != discord.ChannelType.forum:
            return
        change = {} if forum.default_reaction_emoji else {"default_reaction_emoji": "👍"}
        if not forum.available_tags:
            change["available_tags"] = [discord.ForumTag(name=t) for t in tags]
        if change:
            await forum.edit(**change)
        if old := self.store.place(category_id, f"guide_{key}"):
            guide = self.get_channel(old) or await self.fetch_channel(old)
            if guide.archived:
                await guide.edit(archived=False)
            await guide.get_partial_message(guide.id).edit(content=GUIDES[key])   # フォーラムでは、最初の投稿とスレッドの番号が同じ
        else:
            made = await forum.create_thread(name="📖 このチャンネルの使い方", content=GUIDES[key], auto_archive_duration=10080)
            self.store.set_place(category_id, f"guide_{key}", made.thread.id)
            await made.thread.edit(pinned=True, locked=True)

    # ---- 起動 ----
    async def setup_hook(self):
        self.add_dynamic_items(Act)
        self.add_view(admin.PanelView(self, COMMON))
        if not self.guild_id:
            guilds = [g async for g in self.fetch_guilds(limit=2)]
            if len(guilds) > 1:
                raise SystemExit("ボットが複数のサーバーに参加しています。使うサーバーのIDを .env の GUILD_ID に書いてください。")
            self.guild_id = guilds[0].id if guilds else None
        if self.guild_id:
            await self.sync_commands()
        else:
            log.warning("まだサーバーに参加していません。次のURLから招待してください:\n%s", invite_url(self.application_id))

    async def sync_commands(self):
        guild = discord.Object(self.guild_id)
        self.tree.copy_global_to(guild=guild)
        try:
            await self.tree.sync(guild=guild)
        except discord.Forbidden:
            raise SystemExit("サーバーにコマンドを登録できません。GUILD_ID を確認し、次のURLから招待してください:\n"
                             + invite_url(self.application_id)) from None

    async def on_guild_join(self, guild):
        if self.guild_id is None:
            self.guild_id = guild.id
            await self.sync_commands()
            log.info("%s で使えるようになりました。", guild.name)
        if guild.id == self.guild_id:
            await server.try_prepare(self, guild)

    async def on_member_join(self, member):
        if member.guild.id == self.guild_id:
            await server.arrived(self, member)

    async def on_member_remove(self, member):
        if member.guild.id == self.guild_id:
            await server.left(self, member)

    async def on_ready(self):
        log.info("%s が起動しました（%s）", NAME, self.user)
        # 起動していない間に招待された場合も、ここで案内を出す
        if guild := self.get_guild(self.guild_id or 0):
            await server.try_prepare(self, guild)
            await server.catch_up(self, guild)
        await upkeep.awake(self) if not self.patrol else None
        if guild and self.store.meta("prepared") and self.store.meta("version") != VERSION:   # 新しい版にしたら、ボタンも新しくする
            await self.freshen(guild)
            self.store.meta("version", VERSION)
        if not self.patrol:
            self.patrol = asyncio.create_task(self.watch())

    async def close(self):
        if self.github.session:
            await self.github.session.close()
        await super().close()

    async def watch(self):
        """見回り。1つの失敗で、ほかを止めない。"""
        count = 0
        while not self.is_closed():
            await self.patrol_once(count)
            for p in self.store.projects():
                if p["repo"] and not p["archived"]:
                    await self.visit(p["category_id"], count)
            count += 1
            await asyncio.sleep(EVERY)

    async def patrol_once(self, count: int = 0) -> None:
        """GitHubを使わない見回り。会議、投票、締め切り、バックアップなど。"""
        jobs = [("運用", upkeep.tick, count), ("掲示板", plaza.tick), ("共通の案内", desk.sink, 0), ("文字起こし", voice.tick)]
        for p in self.store.projects():
            if not p["archived"]:
                jobs += [(f"{p['name']}の{t}", f, p["category_id"]) for t, f in (("会議", rooms.tick), ("投票", polls.tick), ("話題", talk_module.tick), ("案内", desk.sink), ("ボタン", stick.tick), ("今の状況", state.tick), ("朝の連絡", upkeep.morning))]
        for name, func, *args in jobs:
            try:
                await func(self, *args)
            except Exception:
                log.exception("見回りに失敗（%s）", name)

    async def visit(self, category_id, count):
        try:
            await tracker.round_trip(self, category_id, count)
            self.store.run("DELETE FROM notices WHERE category_id=? AND key LIKE 'github:%'", category_id)
        except GitHubError as e:
            log.warning("GitHubの確認に失敗（%s）: %s", category_id, e)
            if e.status in (401, 403, 404) and self.store.once(category_id, f"github:{e.status}"):
                await tracker.feed(self, category_id, f"⚠️ GitHubの状況を取れません。{e}")
        except Exception:
            log.exception("見回りに失敗（%s）", category_id)

    async def open_topic(self, thread, message, category_id, kind):
        if kind == "asset":
            await assets.opened(self, thread, message, category_id)
            await assets.posted(self, message, category_id)
        else:
            await topics.opened(self, thread, message, category_id, kind)

    # ---- 受信 ----
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild or message.guild.id != self.guild_id:
            return
        if message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return
        channel = message.channel
        if await plaza.posted(self, message):
            return await voice.memo(self, message)
        p = self.project_of(channel)
        if not p or p["archived"] or not self.is_member(message.author, p):
            return
        c, kinds = p["category_id"], {p["bug_ch"]: "bug", p["talk_ch"]: "talk", p["asset_ch"]: "asset"}
        if channel.id in kinds and channel.id:            # 普通のチャンネルで代用している場合
            name = cut(re.sub(r"\s+", " ", message.clean_content).strip(), 80) or "話題"
            channel = await message.create_thread(name=name, auto_archive_duration=10080)
            await self.open_topic(channel, message, c, kinds[message.channel.id])
        elif isinstance(channel, discord.Thread) and channel.parent_id in kinds and channel.id == message.id:
            await self.open_topic(channel, message, c, kinds[channel.parent_id])
        elif isinstance(channel, discord.Thread) and (room := rooms.get(self.store, channel.id)):
            await rooms.posted(self, message, room)
            await voice.memo(self, message)
        elif isinstance(channel, discord.Thread):
            topic = self.store.one("SELECT kind FROM topics WHERE thread_id=?", channel.id)
            if not topic and channel.parent_id in kinds:   # ボットが止まっている間に立った話題
                await self.open_topic(channel, message, c, kinds[channel.parent_id])
            elif not topic:
                return
            elif topic["kind"] == "asset":
                await assets.posted(self, message, c)
        elif channel.id != p["plan_ch"]:
            return
        if channel.id == p["plan_ch"] and message.clean_content.strip() == "ボタン":
            await desk.put(self, c, "plan", move=True)
        if isinstance(channel, discord.Thread) and message.id != channel.id:
            await topics.typed(self, message, channel, c)
        if message.id != channel.id and channel.id not in kinds:
            await stick.spoke(self, c, channel, plan=channel.id == p["plan_ch"])
        # ボットには同じ名前のロールもある。どちらを選んでも、呼びかけとして受け取る
        if self.user in message.mentions or message.guild.self_role in message.role_mentions:
            self.spawn(self.chat(c, channel, message))

    async def on_raw_reaction_add(self, payload):
        if payload.guild_id != self.guild_id or not payload.member or payload.member.bot:
            return
        if await plaza.reacted(self, payload, True):
            return
        room = rooms.get(self.store, payload.channel_id)
        if room and self.is_member(payload.member, self.store.project(room["category_id"])):
            await rooms.reacted(self, payload, room)

    async def on_raw_reaction_remove(self, payload):
        if payload.guild_id == self.guild_id:
            await plaza.reacted(self, payload, False)

    async def on_raw_message_delete(self, payload):
        if payload.guild_id == self.guild_id:
            plaza.removed(self, payload.message_id)

    async def on_voice_state_update(self, member, before, after):
        if member.guild.id == self.guild_id:
            await voice.moved(self, member, before, after)

    # ---- ボタンとコマンドの両方から使うもの ----
    def set_login(self, user, name: str) -> str:
        name = name.strip().lstrip("@").removeprefix("https://github.com/").strip("/")
        if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", name):
            raise Refuse("GitHubのユーザー名を、半角で書いてください。")
        if (other := self.store.user_of(name)) and other != user.id:
            raise Refuse("その名前は、ほかの人が登録しています。")
        self.store.run("REPLACE INTO accounts VALUES(?,?)", user.id, name)
        self.store.run("UPDATE issues SET assignee_id=? WHERE assignee_login=? COLLATE NOCASE", user.id, name)
        return f"`{name}` を登録しました。"

    async def add_member(self, i, category_id, user, view_only: bool) -> None:
        self.need_member(i.user, category_id)
        if user.bot:
            raise Refuse("ボットは追加できません。")
        store, p = self.store, self.store.project(category_id)
        # まとめ役が決まるまでは、企画を作った人たちで集められるようにする
        if p["confirmed"] or not self.is_member(i.user, p):
            self.need_lead(i.user, category_id)
        common = int(store.meta("member_role") or 0)
        if common and not self.has_role(user, common):
            raise Refuse(f"{user.display_name} さんは、まだサーバーの参加を承認されていません。管理者が <#{store.meta('requests_ch')}> で承認してから追加してください。")
        await i.response.defer()
        await user.add_roles(i.guild.get_role(p["viewer_role" if view_only else "member_role"]))
        if not view_only:
            await roles.join(self, category_id, user)
            await roles.refresh(self, category_id)
        await i.followup.send(f"{user.mention} さんが参加しました。" + ("" if view_only else f"<#{p['roles_ch']}> で「自己申告」をお願いします。"),
                              allowed_mentions=discord.AllowedMentions(users=[user]))


@on("deeper")
async def deeper(bot, i, category_id, _):
    bot.need_member(i.user, category_id)
    await i.response.edit_message(view=None)
    bot.spawn(bot.chat(category_id, i.channel, deep=True))


LFS_TYPES = ("png jpg jpeg gif webp tga psd wav mp3 ogg flac aif aiff m4a fbx obj glb bin blend stl vrm dae mp4 mov zip ttf otf").split()


def repo_plan(bot, visibility=None, kind=None, lfs=None) -> dict:
    """選ばれなかった項目は、#設定 の初期値を使う。"""
    s = bot.settings
    return {"visibility": visibility or s.get(COMMON, "repo_visibility"), "kind": kind or s.get(COMMON, "repo_kind"), "lfs": lfs or s.get(COMMON, "repo_lfs")}


def plan_text(plan: dict) -> str:
    text = f"公開範囲: **{VISIBILITY[plan['visibility']]}** / 種類: {KINDS[plan['kind']][0]} / Git LFS: {LFS[plan['lfs']]}"
    if plan["visibility"] == "public":
        text += "\n🌐 登録したIssueは誰でも見られます。企画書や役割分担などの文書は、GitHubには送りません。"
    return text


def repo_files() -> dict[str, str]:
    """企画のリポジトリに入れる、手元用のスキルとPRのひな形。"""
    files = {f".claude/skills/{f.parent.name}/SKILL.md": f.read_text(encoding="utf-8") for f in sorted(FILES.glob("*/SKILL.md"))}
    return {**files, ".github/pull_request_template.md": (FILES / "pull_request_template.md").read_text(encoding="utf-8")}


def repo_name(text: str) -> str:
    name = text.strip().lower().replace(" ", "-")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}", name) or name.endswith(".git"):
        raise Refuse("リポジトリの名前は、半角の英数字と - _ . で書いてください（例: magic-circle）。")
    return name


async def check_repo(bot, user, text: str) -> str:
    """リポジトリを作ってよいか、先に確かめる。"""
    if not bot.is_admin(user):
        raise Refuse("リポジトリを作れるのは管理者だけです。")
    if not bot.cfg.github_token or not bot.cfg.github_org:
        raise Refuse(".env の GITHUB_TOKEN か GITHUB_ORG が空です。`room config` で設定してください。")
    name = repo_name(text)
    try:
        await bot.github.repo(f"{bot.cfg.github_org}/{name}")
    except GitHubError as e:
        if e.status == 404:
            return name
        raise
    raise Refuse(f"`{bot.cfg.github_org}/{name}` はもうあります。使う場合は、企画の中で `/project link {bot.cfg.github_org}/{name}` を実行してください。")


async def make_repo(bot, category_id, name: str, plan: dict) -> str:
    """リポジトリを作り、スキルを入れて、企画とつなぐ。結果の文を返す。"""
    async with bot.locks[category_id, "repo"]:
        p = bot._open(category_id)
        if p["repo"]:
            raise Refuse(f"この企画は、もう `{p['repo']}` とつながっています。")
        private, (_, gitignore, folder) = plan["visibility"] != "public", KINDS[plan["kind"]]
        data = await bot.github.create_repo(bot.cfg.github_org, name, f"{p['name']}（企画ルームで作成）", private, gitignore)
        files = repo_files()
        if plan["lfs"] == "on":
            files[".gitattributes"] = "".join(f"*.{x} filter=lfs diff=lfs merge=lfs -text\n" for x in LFS_TYPES)
        if folder:
            bot.settings.set(category_id, "asset_root", folder)
        note = ""
        try:
            if not await bot.github.start_repo(data["full_name"], data["default_branch"], files, "企画ルーム用のスキルと初期設定を追加"):
                note = "\nmainの保護は、今のGitHubのプランでは設定できませんでした。変更は必ずPRで行うのを約束にしてください。"
        except GitHubError as e:
            log.warning("最初のファイルを入れられませんでした: %s", e)
            note = "\n手元用のスキルは入れられませんでした。`/project link` をもう一度実行すると、入れるボタンが出ます。"
        await bot.connect_repo(category_id, data, push=private)
    return f"📦 {'非公開' if private else '公開'}のリポジトリを作り、つなぎました → <{data['html_url']}>{note}\n開発するメンバーには、GitHubでこのリポジトリの **Write** の権限を付けてください。"


@on("repo_new")
async def repo_new(bot, i, category_id, _):
    plan = repo_plan(bot)

    async def done(i, v):
        await i.response.defer(ephemeral=True, thinking=True)
        name = await check_repo(bot, i.user, v[0])

        async def go(i):
            await i.response.edit_message(content="作っています…（1分ほどかかることがあります）", view=None)
            await say(i, await make_repo(bot, category_id, name, plan))
        # 選択肢は、押したときの初期値から変えられる
        view = SafeView()
        for key, label, choices in (("visibility", "公開範囲", VISIBILITY), ("kind", "種類", {k: x[0] for k, x in KINDS.items()}), ("lfs", "Git LFS", LFS)):
            menu = discord.ui.Select(options=[discord.SelectOption(label=f"{label}: {t}", value=k, default=k == plan[key]) for k, t in choices.items()])

            async def chosen(i, key=key, menu=menu):
                plan[key] = menu.values[0]
                for o in menu.options:
                    o.default = o.value == plan[key]
                await i.response.edit_message(content=ask(), view=view)
            menu.callback = chosen
            view.add_item(menu)
        view.button("作る", go, GREEN)

        def ask():
            return f"**{bot.cfg.github_org}/{name}** を作ります。\n{plan_text(plan)}"
        await say(i, ask(), view=view)
    if not bot.is_admin(i.user):
        raise Refuse("リポジトリを作れるのは管理者だけです。")
    await i.response.send_modal(Modal("リポジトリを作る", [
        field(f"名前（{bot.cfg.github_org}/ のあと）", limit=80, hint="例: magic-circle")], done))


@on("skills_pr")
async def skills_pr(bot, i, category_id, _):
    bot.need_lead(i.user, category_id)
    p = bot.need_repo(category_id)
    await i.response.defer(ephemeral=True, thinking=True)
    files = repo_files()
    pr = await bot.github.propose_files(p["repo"], p["base"], f"{DOCS_BRANCH}-setup", files, "企画ルーム用のスキルとPRのひな形を追加",
                                        "マージして `git pull` すると、Claude Codeで次が使えます。\n\n- `/start-task 番号`: 作業を始める\n- `/share-progress`: 途中を共有する\n"
                                        "- `/finish-task`: 仕上げてPRを出す\n- `/catch-up`: いない間の変化を知る\n\n同じ名前のファイルがある場合は、内容を確かめてからマージしてください。")
    await say(i, f"PRを作りました。中身を確かめてマージしてください → <{pr['html_url']}>")


# ---- 企画を作る ----
async def start_project(bot, i, name: str, repo=None, visibility=None, kind=None, lfs=None, made=None) -> None:
    """企画を作る。made は、カテゴリができたあとにすること。"""
    await i.response.defer(ephemeral=True)
    if not repo and (visibility or kind or lfs):
        raise Refuse("公開範囲や種類を選ぶときは、`repo` にリポジトリの名前も入れてください。")
    if not repo:
        category_id = await create_project(bot, i, name)
        if made:
            await made(category_id)
        return await done_new(bot, i, category_id, bool(bot.cfg.github_org) and bot.is_admin(i.user))
    plan = repo_plan(bot, visibility, kind, lfs)
    repo = await check_repo(bot, i.user, repo)   # カテゴリを作る前に、名前と権限を確かめる

    async def go(i):
        await i.response.edit_message(content="作っています…（1分ほどかかることがあります）", view=None)
        category_id = await create_project(bot, i, name)
        if made:
            await made(category_id)
        try:
            text = await make_repo(bot, category_id, repo, plan)
        except GitHubError as e:
            await say(i, f"⚠️ Discordのカテゴリは作りましたが、リポジトリは作れませんでした。{e}")
            return await done_new(bot, i, category_id, True)
        await say(i, text)
        await done_new(bot, i, category_id, False)
    await say(i, f"次の2つを作ります。\n- Discordのカテゴリ: **{name}**\n- GitHubのリポジトリ: **{bot.cfg.github_org}/{repo}**\n{plan_text(plan)}",
              view=SafeView().button("作る", go, GREEN))


async def done_new(bot, i, category_id, offer: bool):
    view = {"view": buttons(Act("repo_new", category_id, label="GitHubのリポジトリも作る", style=BLUE))} if offer else {}
    await say(i, f"作成しました → <#{bot.store.project(category_id)['roles_ch']}>", **view)


async def create_project(bot, i, name: str) -> int:
    guild, made = i.guild, []
    try:
        for label in ("見るだけ", "メンバー", "まとめ役"):
            made.append(await guild.create_role(name=f"{name}-{label}"))
        viewer, member, lead = made
        rules = overwrites(guild, guild.me, viewer, member, lead)
        category = await guild.create_category(name, overwrites=rules["look"])
        made.append(category)
        ids = {}
        for key, label, topic, kind in (("roles_ch", "役割分担", "だれが何をするかを決める場所", "talk"),
                                        ("plan_ch", "企画", "企画の相談。@でボットを呼ぶとClaudeが参加します。", "talk"),
                                        ("docs_ch", "資料", "企画書・決定事項・役割分担（閲覧専用。変更はClaudeに頼んでください）", "look")):
            made.append(await category.create_text_channel(label, topic=topic, overwrites=rules[kind]))
            ids[key] = made[-1].id
        await bot.space(category.id).create(name)
        await i.user.add_roles(member)
    except (discord.HTTPException, GitError, OSError) as e:
        log.exception("企画の作成に失敗")
        for item in reversed(made):
            try:
                await item.delete()
            except discord.HTTPException:
                pass
        raise Refuse("作成に失敗したので元に戻しました。" + (
            "ボットの権限が足りません。README の招待URLから入れ直してください。" if isinstance(e, discord.Forbidden) else "ログを確認してください。")) from e
    bot.store.run(f"INSERT INTO projects(category_id, name, viewer_role, member_role, lead_role, {', '.join(ids)}) VALUES(?,?,?,?,?,?,?,?)",
                  category.id, name, viewer.id, member.id, lead.id, *ids.values())
    await roles.join(bot, category.id, i.user)
    await roles.refresh(bot, category.id)
    await bot.sync_docs(category.id)
    await bot.get_channel(ids["plan_ch"]).send(
        f"**{name}** を始めます。{bot.user.mention} と呼びかけると、Claudeが会話を読んで参加します。\n"
        f"メンバーの追加や、決まったことの記録は、下のボタンからできます。まず <#{ids['roles_ch']}> で役割を決めましょう。")
    await desk.put(bot, category.id, "plan")
    return category.id


async def ask_project(bot, i, made=None, name: str = "") -> None:
    """ボタンから企画を作るときの入力画面。"""
    async def done(i, v):
        await start_project(bot, i, v[0].strip(), v[1].strip() if len(v) > 1 else None, made=made)
    fields = [field("企画の名前", name, limit=50)]
    if bot.cfg.github_token and bot.cfg.github_org:
        fields.append(field("GitHubのリポジトリの名前（作らないなら空）", required=False, limit=80, hint="半角。例: magic-circle"))
    await i.response.send_modal(Modal("新しい企画を作る", fields, done))


# ---- コマンド ----
def register(bot: Bot):
    tree, store = bot.tree, bot.store
    group = app_commands.Group(name="project", description="企画の管理", guild_only=True,
                               default_permissions=discord.Permissions(manage_channels=True))

    def here(i, need=None) -> int:
        """この企画の番号。権限が足りなければ理由を出して止める。"""
        p = bot.project_of(i.channel)
        if not p:
            raise Refuse("企画のカテゴリの中で使ってください。")
        (need or bot.need_member)(i.user, p["category_id"])
        return p["category_id"]

    def pick(choices: dict):
        return [app_commands.Choice(name=v, value=k) for k, v in choices.items()]

    @group.command(name="new", description="新しい企画を作り、役割分担から始める")
    @app_commands.describe(name="企画の名前", repo="GitHubのリポジトリも作る場合の名前（半角。例: magic-circle）",
                           visibility="公開範囲（選ばなければ #設定 の初期値）", kind="作るものの種類（選ばなければ #設定 の初期値）",
                           lfs="絵・音・3Dの保管にGit LFSを使うか（選ばなければ #設定 の初期値）")
    @app_commands.choices(visibility=pick(VISIBILITY), kind=pick({k: x[0] for k, x in KINDS.items()}), lfs=pick(LFS))
    async def new(i: discord.Interaction, name: app_commands.Range[str, 1, 50], repo: app_commands.Range[str, 1, 80] | None = None,
                  visibility: str | None = None, kind: str | None = None, lfs: str | None = None):
        await start_project(bot, i, name, repo, visibility, kind, lfs)

    @group.command(name="link", description="この企画をGitHubのリポジトリとつなぐ（管理者用）")
    @app_commands.describe(repo="例: your-name/your-game")
    async def link(i: discord.Interaction, repo: str):
        def admin_only(user, category_id):
            if not bot.is_admin(user):   # 鍵で見られる、ほかのリポジトリの中身を出させないため
                raise Refuse("GitHubとつなげるのは管理者だけです。")
        category_id = here(i, admin_only)
        repo = takeover.full_name(repo)
        if not bot.github.key(repo):
            raise Refuse("GitHubの鍵がありません。README の「GitHubの鍵」を見て、`room config` で設定してください。")
        await i.response.defer(ephemeral=True, thinking=True)
        data = await bot.github.repo(repo)
        try:
            safe = (await bot.github.branch(repo, data["default_branch"]))["protected"]
        except GitHubError as e:
            raise GitHubError(409) if e.status == 404 else e

        async def finish(i, push):
            await i.response.defer(ephemeral=True, thinking=True)
            await bot.connect_repo(category_id, data, push)
            tip = "" if safe else f"\n⚠️ `{data['default_branch']}` が保護されていません。GitHubの Settings → Rules で、PRなしの変更を禁止するのがおすすめです。"
            await i.followup.send(f"つなぎました → <{data['html_url']}>{tip}\n次に、手元用のスキルをリポジトリに入れます。",
                                  view=buttons(Act("skills_pr", category_id, label="スキルを入れるPRを作る", style=BLUE)), ephemeral=True)
        if data["private"]:
            view, text = SafeView().button("つなぐ", lambda i: finish(i, True), GREEN), "非公開リポジトリです。企画書などの文書も、専用のブランチに保存します。"
        else:
            view = SafeView().button("文書は送らずにつなぐ", lambda i: finish(i, False), GREEN).button("文書も公開してつなぐ", lambda i: finish(i, True))
            text = ("🌐 **公開リポジトリです。** 登録したIssueは誰でも見られます。\n企画書、決定事項、役割分担（メンバーの表示名を含む）も送りますか？ "
                    "送ると、手元のスキルが決定事項や作業の重なりを確かめられます。")
        await i.followup.send(f"**{data['full_name']}**\n{text}", view=view, ephemeral=True)

    @group.command(name="rename", description="企画の名前や、GitHubのリポジトリの名前を変える")
    @app_commands.describe(name="新しい企画の名前（Discordのカテゴリとロール）", repo="新しいリポジトリの名前（半角。管理者用）")
    async def rename(i: discord.Interaction, name: app_commands.Range[str, 1, 50] | None = None, repo: app_commands.Range[str, 1, 80] | None = None):
        category_id = here(i, bot.need_lead)
        if not name and not repo:
            raise Refuse("`name` か `repo` のどちらかに、新しい名前を入れてください。")
        await i.response.defer(ephemeral=True)
        p, lines = store.project(category_id), []
        if name:
            lines.append(f"- 企画: **{p['name']}** → **{name}**")
        if repo:
            old = bot.need_repo(category_id)["repo"]
            repo = await check_repo(bot, i.user, repo)
            if old.split("/")[0].lower() != bot.cfg.github_org.lower():
                raise Refuse(f"ここから変えられるのは、{bot.cfg.github_org} にあるリポジトリだけです。`{old}` はGitHubの画面で変えてください。")
            lines.append(f"- リポジトリ: **{old}** → **{bot.cfg.github_org}/{repo}**\n  古いURLは新しい名前に転送されます。古い名前で別のリポジトリを作ると、転送は止まります。")

        async def go(i):
            await i.response.edit_message(content="変えています…", view=None)
            async with bot.locks[category_id, "issue"]:   # 見回りと行き違わないように
                if repo:
                    data = await bot.github.rename_repo(bot.need_repo(category_id)["repo"], repo)
                    await tracker.renamed(bot, category_id, data["full_name"])
            done = [f"リポジトリを `{data['full_name']}` に変えました。"] if repo else []
            if name:
                store.set_project(category_id, name=name, board_hash=None)
                await roles.refresh(bot, category_id)
                try:
                    # Discordは短い間に何度も名前を変えられないので、長く待たされるときは切り上げる
                    async with asyncio.timeout(30):
                        for key, label in (("viewer_role", "見るだけ"), ("member_role", "メンバー"), ("lead_role", "まとめ役")):
                            if role := i.guild.get_role(p[key]):
                                await role.edit(name=f"{name}-{label}")
                        await bot.get_channel(category_id).edit(name=name)
                    done.append(f"企画の名前を **{name}** に変えました。")
                except TimeoutError:
                    done.append("Discordの回数制限で、カテゴリかロールの名前がまだ変わっていません。10分ほどたってから、もう一度実行してください。")
            await tracker.board(bot, category_id)
            await say(i, "\n".join(done))
        await say(i, "次のように変えます。\n" + "\n".join(lines), view=SafeView().button("変える", go, GREEN))

    @group.command(name="list", description="企画の一覧と今月の費用")
    async def list_(i: discord.Interaction):
        lines = [f"{'🗄️' if p['archived'] else '📁'} {p['name']}　${store.used(p['category_id']):.2f} / ${bot.settings.number(p['category_id'], 'monthly_limit'):.0f}"
                 for p in store.projects()]
        lines.append(f"合計　${store.used_total():.2f} / ${bot.settings.number(COMMON, 'total_limit'):.0f}")
        await say(i, "\n".join(lines))

    @group.command(name="archive", description="この企画を保管する（全員が閲覧専用になる）")
    async def archive(i: discord.Interaction):
        category_id = here(i, bot.need_lead)
        await i.response.defer(ephemeral=True)
        p, guild = store.project(category_id), i.guild
        store.set_project(category_id, archived=1)
        given = [guild.get_role(p[k]) for k in ("viewer_role", "member_role", "lead_role")]
        ids = [p[k] for k in ("roles_ch", "plan_ch", "bug_ch", "talk_ch", "asset_ch")] + [store.place(category_id, k) for k in ("meet", "test")]
        for channel_id in ids:
            if (channel := bot.get_channel(channel_id or 0)) and all(given):
                await channel.edit(overwrites=overwrites(guild, guild.me, *given)["look"])
        await say(i, "保管しました。ファイルは残っています。")

    tree.add_command(group)

    @tree.error
    async def on_error(i: discord.Interaction, error):
        await explain_error(i, error)


def main():
    discord.utils.setup_logging()
    cfg = config_module.load()
    if not shutil.which("git"):
        raise SystemExit("git が見つかりません。")
    (cfg.data_dir / "projects").mkdir(parents=True, exist_ok=True)
    try:
        Bot(cfg, Store(cfg.data_dir / "room.db")).run(cfg.discord_token, log_handler=None)
    except discord.LoginFailure:
        raise SystemExit("Discordにログインできません。.env の DISCORD_TOKEN を確認してください。") from None
    except discord.PrivilegedIntentsRequired:
        raise SystemExit("Developer Portal の Bot ページで Message Content Intent と Server Members Intent を両方オンにしてください。") from None


if __name__ == "__main__":
    main()
