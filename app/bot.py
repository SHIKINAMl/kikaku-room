"""Discordボット本体。"""
import asyncio
import logging
import re
import shutil
from collections import defaultdict

import discord
from discord import app_commands

from . import config as config_module
from . import admin, docs_sync
from .agent import Setup, Turn
from .common import Common
from .settings import COMMON, MODES, Settings
from .store import Store
from .ui import QUIET, DiscordUI, change_message
from .workspace import GitError, Workspace

log = logging.getLogger("kikaku-room")
NAME = "企画ルーム"
PERMISSIONS = discord.Permissions(
    view_channel=True, send_messages=True, send_messages_in_threads=True, create_public_threads=True,
    manage_threads=True, manage_channels=True, manage_roles=True, embed_links=True, attach_files=True,
    read_message_history=True)


def invite_url(app_id: int) -> str:
    return discord.utils.oauth_url(app_id, permissions=PERMISSIONS, scopes=("bot", "applications.commands"))


def overwrites(guild, me, member, dev) -> dict[str, dict]:
    """チャンネルごとの権限。#資料 と #出力 は全員が閲覧専用。"""
    O = discord.PermissionOverwrite
    base = {
        guild.default_role: O(view_channel=False),
        me: O(view_channel=True, send_messages=True, send_messages_in_threads=True, create_public_threads=True,
              manage_threads=True, embed_links=True, attach_files=True, read_message_history=True),
    }
    look = dict(view_channel=True, read_message_history=True, send_messages=False, send_messages_in_threads=False,
                create_public_threads=False, create_private_threads=False)
    talk = {**look, "send_messages": True, "send_messages_in_threads": True, "attach_files": True}
    return {
        "企画": {**base, member: O(**{**talk, "create_public_threads": True}), dev: O(view_channel=True)},
        "作業": {**base, member: O(**look), dev: O(**talk)},
        "資料": {**base, member: O(**look), dev: O(**look)},
        "出力": {**base, member: O(**look), dev: O(**look)},
    }


class Bot(discord.Client):
    def __init__(self, cfg, store: Store):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents, allowed_mentions=QUIET)
        self.cfg, self.store = cfg, store
        self.guild_id = cfg.guild_id
        self.tree = app_commands.CommandTree(self)
        self.spaces: dict[int, Workspace] = {}
        self.locks = defaultdict(asyncio.Lock)       # (企画, 種類) ごとに1つずつ実行
        self.queues: dict[int, list[str]] = {}       # 実行中スレッドへの追加指示
        self.turns: dict[int, Turn] = {}
        self.tasks: set[asyncio.Task] = set()
        self.recovered = False
        self.settings = Settings(store, cfg)
        self.common = Common(cfg.data_dir / "common")
        register(self)
        admin.register(self)

    # ---- 共通 ----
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

    def is_dev(self, user, p):
        return self.has_role(user, p["dev_role"])

    def is_member(self, user, p):
        return self.has_role(user, p["dev_role"], p["member_role"])

    def is_admin(self, user) -> bool:
        return user.guild_permissions.manage_guild or self.has_role(user, int(self.store.meta("admin_role") or 0))

    def setup_for(self, category_id, *, planning: bool) -> Setup:
        def get(key):
            return self.settings.get(category_id, key)
        return Setup(model=get("model_plan" if planning else "model_work"), effort=get("effort"), web=get("web") == "on",
                     commands=tuple(get("commands").splitlines()), rules=self.common.rules,
                     skills=tuple(admin.skills_for(self, category_id)), plugin=self.common.plugin)

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)

        def done(t):
            self.tasks.discard(t)
            if not t.cancelled() and t.exception():
                log.error("処理に失敗", exc_info=t.exception())
        task.add_done_callback(done)

    async def sync_docs(self, p):
        async with self.locks[p["category_id"], "docs"]:
            channel = self.get_channel(p["docs_ch"])
            if channel:
                try:
                    await docs_sync.sync(self.store, p["category_id"], channel, self.space(p["category_id"]).documents())
                except discord.HTTPException:
                    log.exception("#資料 の更新に失敗")

    async def sync_common(self):
        async with self.locks[COMMON, "docs"]:
            if channel := self.get_channel(int(self.store.meta("shared_ch") or 0)):
                try:
                    await docs_sync.sync(self.store, COMMON, channel, self.common.documents())
                except discord.HTTPException:
                    log.exception("#共通資料 の更新に失敗")

    def budget(self, p) -> float:
        scope = p["category_id"]
        return min(self.settings.number(scope, "turn_limit"),
                   self.settings.number(scope, "monthly_limit") - self.store.used(scope),
                   self.settings.number(COMMON, "total_limit") - self.store.used_total())

    # ---- 起動 ----
    async def setup_hook(self):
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

    async def on_ready(self):
        log.info("%s が起動しました（%s）", NAME, self.user)
        if self.recovered:
            return
        self.recovered = True
        for row in self.store.all("SELECT thread_id FROM threads WHERE running=1"):
            self.store.run("UPDATE threads SET running=0 WHERE thread_id=?", row["thread_id"])
            try:
                thread = await self.fetch_channel(row["thread_id"])
                await thread.send("🔄 ボットが再起動したため、作業が途中で止まりました。「続けて」と書くと再開します。")
            except discord.HTTPException:
                pass

    # ---- 受信 ----
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild or message.guild.id != self.guild_id:
            return
        if message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return
        channel = message.channel
        p = self.project_of(channel)
        if not p or p["archived"]:
            return
        if channel.id == p["plan_ch"]:
            if self.user in message.mentions and self.is_member(message.author, p):
                self.spawn(self.run_plan(p["category_id"], message))
        elif channel.id == p["work_ch"]:
            if self.is_dev(message.author, p):
                name = re.sub(r"\s+", " ", message.clean_content).strip()[:60] or "作業"
                thread = await message.create_thread(name=name, auto_archive_duration=10080)
                self.store.run("INSERT INTO threads(thread_id, category_id, mode) VALUES(?,?,?)", thread.id, p["category_id"],
                               self.settings.get(p["category_id"], "mode"))
                await self.enqueue(thread, p, message)
        elif self.store.one("SELECT 1 FROM threads WHERE thread_id=?", channel.id):
            if self.is_dev(message.author, p):
                await self.enqueue(channel, p, message)

    async def to_prompt(self, message, p) -> str:
        lines = [f"[{message.author.display_name}] {message.clean_content}"]
        for a in message.attachments:
            if a.size > 20 * 1024 * 1024:
                lines.append(f"（添付 {a.filename} は20MBを超えるため受け取れません）")
                continue
            name = re.sub(r"[^\w.\-]", "_", a.filename).lstrip(".") or "file"
            folder = self.space(p["category_id"]).root / "uploads"
            folder.mkdir(exist_ok=True)
            await a.save(folder / f"{a.id}_{name}")
            lines.append(f"（添付ファイル: uploads/{a.id}_{name}）")
        return "\n".join(lines)

    # ---- #作業 ----
    async def enqueue(self, thread, p, message):
        prompt = await self.to_prompt(message, p)
        if thread.id in self.queues:
            self.queues[thread.id].append(prompt)
            await message.add_reaction("⏳")  # 今の作業のあとに続けて対応
            return
        self.queues[thread.id] = [prompt]
        self.spawn(self.work_loop(thread, p["category_id"]))

    async def work_loop(self, thread, category_id):
        try:
            while self.queues[thread.id]:
                lock = self.locks[category_id, "work"]
                if lock.locked():
                    await thread.send("⏳ 同じ企画の別の作業が終わるのを待っています。")
                async with lock:
                    prompt = "\n\n".join(self.queues[thread.id])
                    self.queues[thread.id].clear()
                    await self.run_work(thread, category_id, prompt)
        finally:
            self.queues.pop(thread.id, None)

    async def run_work(self, thread, category_id, prompt):
        p = self.store.project(category_id)
        row = self.store.one("SELECT * FROM threads WHERE thread_id=?", thread.id)
        budget = self.budget(p)
        if budget <= 0:
            await thread.send("💰 今月の費用の上限（この企画または全体）に達しています。")
            return
        ws, out = self.space(category_id), self.get_channel(p["out_ch"])
        ui = DiscordUI(thread, ws.root, lambda u: self.is_dev(u, p),
                       int(self.settings.number(category_id, "wait_minutes")), out)
        turn = Turn(ws, ui, self.setup_for(category_id, planning=False), planning=False, mode=row["mode"],
                    session_id=row["session_id"], budget=budget)
        self.turns[thread.id] = turn
        self.store.run("UPDATE threads SET running=1 WHERE thread_id=?", thread.id)
        try:
            await ui.begin(turn)
            result = await turn.run(prompt)
        finally:
            self.turns.pop(thread.id, None)
            self.store.run("UPDATE threads SET running=0 WHERE thread_id=?", thread.id)
        # 実行中に /mode で変えられていたら、そちらを優先する
        now = self.store.one("SELECT mode FROM threads WHERE thread_id=?", thread.id)["mode"]
        self.store.run("UPDATE threads SET session_id=?, mode=? WHERE thread_id=?",
                       result.session_id, result.mode if now == row["mode"] else now, thread.id)
        self.store.add_usage(category_id, result.cost)

        change = await ws.commit(thread.name)
        mark = "⏹️ 停止しました" if turn.stopped.is_set() else f"⚠️ {result.error}" if result.error else "✅ 完了"
        await ui.end(f"{mark}（${result.cost:.3f}）")
        if change:
            self.store.run("INSERT INTO commits(thread_id, sha) VALUES(?,?)", thread.id, change.sha)
            await thread.send(**change_message(change, "**変更点**　戻すときは `/undo`"))
            if out:
                await out.send(f"**{thread.name}** {thread.mention}\n{result.text}"[:1900], suppress_embeds=True)
                await out.send(**change_message(change, "**変更点**"))
        await self.sync_docs(p)

    # ---- #企画 ----
    async def run_plan(self, category_id, message):
        async with self.locks[category_id, "plan"]:
            p = self.store.project(category_id)
            budget = self.budget(p)
            if budget <= 0:
                await message.reply("💰 今月の費用の上限（この企画または全体）に達しています。")
                return
            after = discord.Object(p["plan_last_msg"]) if p["plan_last_msg"] else None
            recent = [m async for m in message.channel.history(limit=50, before=message, after=after, oldest_first=False)]
            talk = [await self.to_prompt(m, p) for m in reversed(recent) if not m.author.bot and m.content]
            prompt = ("これまでの会話:\n" + "\n".join(talk) + "\n\n" if talk else "") \
                + "あなたへの呼びかけ:\n" + await self.to_prompt(message, p)
            ws = self.space(category_id)
            ui = DiscordUI(message.channel, ws.root, lambda u: self.is_member(u, p),
                           int(self.settings.number(category_id, "wait_minutes")))
            turn = Turn(ws, ui, self.setup_for(category_id, planning=True), planning=True,
                        session_id=p["plan_session"], budget=budget)
            ui.stopped = turn.stopped
            async with message.channel.typing():
                result = await turn.run(prompt)
            self.store.run("UPDATE projects SET plan_session=?, plan_last_msg=? WHERE category_id=?",
                           result.session_id, message.id, category_id)
            self.store.add_usage(category_id, result.cost)
            if result.error:
                await message.channel.send(f"⚠️ {result.error}")
            if await ws.commit("企画の相談で文書を更新", only_docs=True):
                await message.channel.send(f"📄 資料を更新しました → <#{p['docs_ch']}>")
            await self.sync_docs(p)


# ---- コマンド ----
def register(bot: Bot):
    tree, store = bot.tree, bot.store
    group = app_commands.Group(name="project", description="企画の管理", guild_only=True,
                               default_permissions=discord.Permissions(manage_channels=True))

    async def here(i, check=None):
        """この企画と権限を確かめる。だめなら理由を返して None。"""
        p = bot.project_of(i.channel)
        problem = "企画のカテゴリの中で使ってください。" if not p else \
            "この企画は保管済みです。" if p["archived"] else \
            "この操作をする権限がありません。" if check and not check(i.user, p) else None
        if problem:
            await i.response.send_message(problem, ephemeral=True)
            return None
        return p

    @group.command(name="new", description="新しい企画のカテゴリを作る")
    @app_commands.describe(name="企画の名前")
    async def new(i: discord.Interaction, name: app_commands.Range[str, 1, 50]):
        await i.response.defer(ephemeral=True)
        made = []
        try:
            member = await i.guild.create_role(name=f"{name}-参加")
            made.append(member)
            dev = await i.guild.create_role(name=f"{name}-開発")
            made.append(dev)
            rules = overwrites(i.guild, i.guild.me, member, dev)
            category = await i.guild.create_category(name, overwrites=rules["資料"])
            made.append(category)
            ch = {}
            for key, topic in {"企画": "企画の相談。@でボットを呼ぶとClaudeが参加します。",
                               "作業": "作業の依頼。1つの投稿が1つのスレッドになります。",
                               "資料": "企画書・決定事項・メモ（閲覧専用。変更はClaudeに頼んでください）",
                               "出力": "完成物と変更のまとめ（閲覧専用）"}.items():
                ch[key] = await category.create_text_channel(key, topic=topic, overwrites=rules[key])
                made.append(ch[key])
            await bot.space(category.id).create(name)
            await i.user.add_roles(member, dev)
        except (discord.HTTPException, GitError, OSError) as e:
            log.exception("企画の作成に失敗")
            for item in reversed(made):
                try:
                    await item.delete()
                except discord.HTTPException:
                    pass
            why = "ボットの権限が足りません。README の権限を確認してください。" if isinstance(e, discord.Forbidden) else "ログを確認してください。"
            await i.followup.send(f"作成に失敗したので元に戻しました。{why}", ephemeral=True)
            return
        store.run("INSERT INTO projects(category_id,name,plan_ch,work_ch,docs_ch,out_ch,member_role,dev_role)"
                  " VALUES(?,?,?,?,?,?,?,?)", category.id, name, ch["企画"].id, ch["作業"].id, ch["資料"].id,
                  ch["出力"].id, member.id, dev.id)
        await bot.sync_docs(store.project(category.id))
        await ch["企画"].send(f"**{name}** を始めます。{bot.user.mention} と呼びかけると、Claudeが会話を読んで参加します。\n"
                            "決まったことは `/decide`、メンバーの追加は `/invite` を使ってください。")
        await i.followup.send(f"作成しました → {ch['企画'].mention}", ephemeral=True)

    @group.command(name="list", description="企画の一覧と今月の費用")
    async def list_(i: discord.Interaction):
        lines = [f"{'🗄️' if p['archived'] else '📁'} {p['name']}　${store.used(p['category_id']):.2f} / ${bot.settings.number(p['category_id'], 'monthly_limit'):.0f}"
                 for p in store.projects()]
        lines.append(f"合計　${store.used_total():.2f} / ${bot.settings.number(COMMON, 'total_limit'):.0f}")
        await i.response.send_message("\n".join(lines)[:1900], ephemeral=True)

    @group.command(name="archive", description="この企画を保管する（全員が閲覧専用になる）")
    async def archive(i: discord.Interaction):
        p = await here(i)
        if not p:
            return
        if bot.locks[p["category_id"], "work"].locked():
            await i.response.send_message("作業中です。終わってから保管してください。", ephemeral=True)
            return
        await i.response.defer(ephemeral=True)
        store.run("UPDATE projects SET archived=1 WHERE category_id=?", p["category_id"])
        rules = overwrites(i.guild, i.guild.me, i.guild.get_role(p["member_role"]) or i.guild.me,
                           i.guild.get_role(p["dev_role"]) or i.guild.me)["資料"]
        for key in ("plan_ch", "work_ch"):
            if channel := bot.get_channel(p[key]):
                await channel.edit(overwrites=rules)
        await i.followup.send("保管しました。ファイルは残っています。", ephemeral=True)

    tree.add_command(group)

    @tree.command(name="invite", description="この企画にメンバーを追加する")
    @app_commands.guild_only()
    @app_commands.describe(user="追加する人", dev="作業の依頼と許可もできるようにする")
    async def invite(i: discord.Interaction, user: discord.Member, dev: bool = False):
        if not (p := await here(i, bot.is_dev)):
            return
        roles = [r for r in (i.guild.get_role(p["member_role"]), dev and i.guild.get_role(p["dev_role"])) if r]
        await user.add_roles(*roles)
        await i.response.send_message(f"{user.display_name} を追加しました{'（開発）' if dev else ''}。")

    @tree.command(name="decide", description="決定事項に記録する")
    @app_commands.guild_only()
    async def decide(i: discord.Interaction, text: app_commands.Range[str, 1, 500]):
        if not (p := await here(i, bot.is_member)):
            return
        await i.response.defer()
        await bot.space(p["category_id"]).decide(text, i.user.display_name)
        await i.followup.send(f"📌 決定：{text}")
        await bot.sync_docs(p)

    @tree.command(name="mode", description="このスレッドでの進め方を変える")
    @app_commands.guild_only()
    @app_commands.choices(mode=[app_commands.Choice(name=v, value=k) for k, v in MODES.items()])
    async def mode(i: discord.Interaction, mode: app_commands.Choice[str]):
        if not (p := await here(i, bot.is_dev)):
            return
        if not store.one("SELECT 1 FROM threads WHERE thread_id=?", i.channel_id):
            await i.response.send_message("#作業 のスレッドの中で使ってください。", ephemeral=True)
            return
        store.run("UPDATE threads SET mode=? WHERE thread_id=?", mode.value, i.channel_id)
        note = "（次の依頼から）" if i.channel_id in bot.turns else ""
        await i.response.send_message(f"進め方を「{mode.name}」にしました{note}。")

    @tree.command(name="undo", description="このスレッドの直前の変更を元に戻す")
    @app_commands.guild_only()
    async def undo(i: discord.Interaction):
        if not (p := await here(i, bot.is_dev)):
            return
        lock = bot.locks[p["category_id"], "work"]
        row = store.one("SELECT * FROM commits WHERE thread_id=? AND undone=0 ORDER BY id DESC", i.channel_id)
        if not row or lock.locked():
            await i.response.send_message("作業中のため戻せません。" if lock.locked() else "戻せる変更がありません。", ephemeral=True)
            return
        await i.response.defer()
        async with lock:
            try:
                change = await bot.space(p["category_id"]).undo(row["sha"])
            except GitError:
                await i.followup.send("その後の変更と重なっていて、自動では戻せませんでした。Claudeに戻すよう頼んでください。")
                return
        store.run("UPDATE commits SET undone=1 WHERE id=?", row["id"])
        await i.followup.send(**change_message(change, "↩️ **元に戻しました**"))
        await bot.sync_docs(p)

    @tree.error
    async def on_error(i: discord.Interaction, error):
        log.error("コマンドに失敗", exc_info=error)
        send = i.followup.send if i.response.is_done() else i.response.send_message
        await send("うまくいきませんでした。ボットのログを確認してください。", ephemeral=True)


def main():
    discord.utils.setup_logging()
    cfg = config_module.load()
    if not shutil.which("git"):
        raise SystemExit("git が見つかりません。")
    (cfg.data_dir / "projects").mkdir(parents=True, exist_ok=True)
    try:
        Bot(cfg, Store(cfg.data_dir / "bot.db")).run(cfg.discord_token, log_handler=None)
    except discord.LoginFailure:
        raise SystemExit("Discordにログインできません。.env の DISCORD_TOKEN を確認してください。") from None
    except discord.PrivilegedIntentsRequired:
        raise SystemExit("Developer Portal の Bot ページで Message Content Intent をオンにしてください。") from None


if __name__ == "__main__":
    main()
