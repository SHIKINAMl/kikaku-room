"""途中まで進んでいる企画の引き継ぎ。リポジトリのIssue・PR・公開予定・文書と、人が覚えていることをまとめて移す。"""
import logging
import re

from . import roles, rooms, when
from .github import GitHubError
from .store import now
from .text import cut
from .ui import BLUE, GREEN, Act, Modal, Refuse, SafeView, buttons, field, on, say

log = logging.getLogger(__name__)
# 見出しの言葉 → 記録の種類。上から順に見る
HEADS = ((r"決ま|決定", "decision"), (r"残っ|残り|やること|課題|todo", "todo"), (r"注意|気をつけ", "care"), (r"状況|現状|できてい", "state"))
SKIP = re.compile(r"(^|/)(node_modules|vendor|\.[^/]+|Library|Packages|addons|third_party)/|(^|/)(license|changelog|code_of_conduct|contributing)[^/]*$", re.I)
GOOD = re.compile(r"企画|仕様|設計|計画|方針|決定|ルール|design|spec|plan|gdd|roadmap|todo", re.I)


def full_name(text: str) -> str:
    repo = re.sub(r"^https?://github\.com/", "", text.strip()).removesuffix(".git").strip("/")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise Refuse("リポジトリは「持ち主/リポジトリ名」の形か、GitHubのURLで書いてください。")
    return repo


def wanted(path: str) -> int | None:
    """引き継ぐ文書か。企画に関わりそうなものから先に選ぶ。"""
    if not path.lower().endswith(".md") or SKIP.search(path):
        return None
    if path.lower() == "readme.md":
        return 0
    return 1 if GOOD.search(path) else 2 if path.lower().startswith(("docs/", "doc/")) else None


@on("take_new")
async def take_new(bot, i, _a, _b):
    if not bot.is_admin(i.user):
        raise Refuse("企画を引き継げるのは管理者だけです。")

    async def done(i, v):
        await i.response.defer(ephemeral=True, thinking=True)
        name, data, docs, lines = v[0].strip(), None, {}, []
        if v[1].strip():
            repo = full_name(v[1])
            if not bot.github.key(repo):
                raise Refuse("GitHubの鍵がありません。`room config` で設定してください。")
            try:
                data = await bot.github.repo(repo)
                # 書き込めない鍵だと、あとで担当や登録に失敗するので先に確かめる
                issues, pulls, goals = await bot.github.issues(repo, None), await bot.github.pulls(repo), await bot.github.milestones(repo)
                docs = await bot.github.texts(data["full_name"], data["default_branch"], wanted)
            except GitHubError as e:
                hint = f"\n`{repo}` に届く鍵か確かめてください。Organizationの外にあるリポジトリは、`room config` の「個人アカウントのリポジトリ用の鍵」を使います。" if e.status in (401, 403, 404) else ""
                raise Refuse(f"{e}{hint}") from None
            if old := bot.store.one("SELECT name FROM projects WHERE repo=? COLLATE NOCASE AND archived=0", data["full_name"]):
                raise Refuse(f"このリポジトリは、もう「{old['name']}」とつながっています。")
            lines = [f"- リポジトリ: **{data['full_name']}**（{'非公開' if data['private'] else '🌐 公開'}）", f"- 開いているIssue: {sum('pull_request' not in x for x in issues)}件",
                     f"- 開いているPR: {sum(x['state'] == 'open' for x in pulls)}件", f"- 公開予定（マイルストーン）: {len(goals)}件",
                     f"- 文書: {'、'.join(f'`{x}`' for x in docs) or '見つかりません'}"]
            if not data["private"]:
                lines.append("公開リポジトリなので、Discordでの企画書や議事録は、GitHubには送りません。")

        async def go(i):
            await i.response.edit_message(content="引き継いでいます…（1分ほどかかることがあります）", view=None)
            category_id, thread_id = await take(bot, i, name, data, docs)
            await say(i, f"引き継ぎました → <#{thread_id}>\n次に、このスレッドで今の状況をまとめてください。まとめ役は、いったんあなたにしてあります。",
                      **({"view": buttons(Act("skills_pr", category_id, label="手元用のスキルを入れるPRを作る", style=BLUE))} if data else {}))
        await say(i, cut(f"**{name}** を、途中から引き継ぎます。リポジトリの中身は変えません。\n" + "\n".join(lines), 1900), view=SafeView().button("引き継ぐ", go, GREEN))
    await i.response.send_modal(Modal("途中の企画を引き継ぐ", [
        field("企画の名前", limit=50), field("GitHubのリポジトリ（なければ空）", required=False, limit=200, hint="例: 持ち主/リポジトリ名、またはURL")], done))


async def take(bot, i, name: str, data, docs: dict) -> tuple[int, int]:
    from .bot import create_project
    category_id = await create_project(bot, i, name)
    # もう動いている企画なので、役割分担を待たずに開発用のチャンネルを開く。分担はあとから直せる
    bot.store.set_project(category_id, lead_id=i.user.id, confirmed=1)
    await roles.give_roles(bot, i.guild, category_id)
    await bot.open_channels(i.guild, category_id)
    ws = bot.space(category_id)
    await ws.write("docs/役割分担.md", roles.document(bot.store, bot.store.project(category_id)), "役割分担")
    await roles.refresh(bot, category_id)
    if data:
        await bot.connect_repo(category_id, data, push=bool(data["private"]))
    for path, text in docs.items():
        await ws.write(f"docs/引き継ぎ/{path.replace('/', '_')}", f"> GitHubの `{path}` の写し（{when.today()}）。最新のものはGitHubにあります。\n\n{text}", f"引き継ぎ: {path}")
    plan = ws.read("docs/企画書.md")
    await ws.write("docs/企画書.md", plan + "\n## 引き継ぎ\n\n途中から引き継いだ企画です。これまでの資料は docs/引き継ぎ にあります。\n", "引き継ぎの案内")
    extra = ("GitHubのIssue、PR、ブランチ、公開予定は取り込みました。#進捗 の「作業を選んで担当する」から、前からあるIssueの担当にもなれます。\n" if data else "") \
        + "**このスレッドに文書（.md / .txt）を貼ると取り込みます。** 「決まっていること」「残っていること」などの見出しの下にある箇条書きは、自動で分けて記録します。"
    row = await rooms.create(bot, category_id, "take", name, now(), i.user, extra=extra)
    await bot.sync_docs(category_id)
    return category_id, row["thread_id"]


# ---- 今の状況をまとめる ----
def add(store, row, kind: str, text: str, user) -> bool:
    """同じ文が2回入らないようにして、記録する。"""
    c, t = row["category_id"], row["thread_id"]
    if kind == "todo":
        new = rooms.read_todo(store, c, text)
        if store.one("SELECT 1 FROM notes WHERE thread_id=? AND kind='todo' AND text=?", t, new["text"]):
            return False
        return bool(store.insert("notes", category_id=c, thread_id=t, kind=kind, **new))
    text = cut(text, 300 if kind == "decision" else 1000)
    if store.one("SELECT 1 FROM notes WHERE thread_id=? AND kind=? AND text=?", t, kind, text):
        return False
    return bool(store.insert("notes", category_id=c, thread_id=t, kind=kind, text=text, user_id=user.id, name=user.display_name))


@on("take_say")
async def take_say(bot, i, category_id, thread_id):
    row = rooms.need(bot, i, thread_id)

    async def done(i, v):
        rooms.need(bot, i, thread_id)
        if not any(x.strip() for x in v):
            raise Refuse("どれか1つは書いてください。")
        for kind, text in zip(("state", "decision", "todo", "care"), v):
            for x in ([text.strip()] if kind == "state" else rooms.split_lines(text)):
                if x:
                    add(bot.store, row, kind, x, i.user)
        await i.response.defer(ephemeral=True)
        await rooms.refresh(bot, thread_id)
        await say(i, "載せました。ほかの人も書き足せます。")
    await i.response.send_modal(Modal("今の状況を書く（書けるところだけ）", [
        field("今どこまでできているか", long=True, required=False, limit=1000), field("決まっていること（1行に1つ）", long=True, required=False, limit=2000),
        field("残っていること（1行に1つ）", long=True, required=False, limit=2000, hint="内容 / 担当 / 期限（担当と期限はなくてよい）"),
        field("気をつけること", long=True, required=False, limit=1000, hint="例: 保存の処理は壊れやすいので、触る前に相談")], done))


def sections(text: str) -> list[tuple[str, str]]:
    """見出しを手がかりに、箇条書きを (種類, 文) に分ける。"""
    found, kind = [], None
    for line in text.splitlines():
        if head := re.match(r"\s*#{1,6}\s+(.+)", line):
            kind = next((k for pattern, k in HEADS if re.search(pattern, head[1], re.I)), None)
        elif kind and (item := re.match(r"\s*[-*・]\s+(?:\[([ xX])\]\s*)?(.+)", line)):
            if (item[1] or "").lower() != "x":   # 終わったものは、残っていることに入れない
                found.append((kind, item[2].strip()))
    return found


async def files(bot, message, row) -> bool:
    """引き継ぎのスレッドに貼られた文書を取り込む。"""
    ws, got = bot.space(row["category_id"]), False
    for a in message.attachments:
        if not a.filename.lower().endswith((".md", ".txt")) or a.size > 200 * 1024:
            continue
        text = (await a.read()).decode("utf-8-sig", errors="replace")
        name = re.sub(r"[^\w.-]+", "_", a.filename.rsplit(".", 1)[0]).strip("_.")[:60] or "資料"
        await ws.write(f"docs/引き継ぎ/{name}.md", text, f"引き継ぎ: {name}")
        count = {}
        for kind, x in sections(text)[:80]:
            if add(bot.store, row, kind, x, message.author):
                count[kind] = count.get(kind, 0) + 1
        await message.channel.send("📥 取り込みました。" + "、".join(f"{rooms.PARTS[k]} {n}件" for k, n in count.items()), silent=True)
        got = True
    if got:
        bot.spawn(bot.sync_docs(row["category_id"]))
    return got
