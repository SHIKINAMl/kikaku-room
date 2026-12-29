"""途中まで進んでいる企画の引き継ぎ。リポジトリのIssue・PR・公開予定・文書と、人が覚えていることをまとめて移す。"""
import logging
import re

from . import roles, rooms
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
    if data:
        await copy(ws, docs)
        bot.store.meta(f"docs_from:{category_id}", (await bot.github.branch(data["full_name"], data["default_branch"]))["commit"]["sha"])
    await ws.write("docs/企画書.md", ws.read("docs/企画書.md") + f"\n{BLANK}\n", "引き継ぎの案内")
    await fill_plan(bot, category_id)
    extra = ("GitHubのIssue、PR、ブランチ、公開予定は取り込みました。#進捗 の「作業を選んで担当する」から、前からあるIssueの担当にもなれます。\n" if data else "") \
        + "**このスレッドに文書（.md / .txt）を貼ると取り込みます。** 「決まっていること」「残っていること」などの見出しの下にある箇条書きは、自動で分けて記録します。"
    row = await rooms.create(bot, category_id, "take", name, now(), i.user, extra=extra)
    await bot.sync_docs(category_id)
    return category_id, row["thread_id"]


# ---- 資料を新しく保つ ----
COPY = "> GitHubの `"            # 写しの1行目。人が貼った文書と見分ける
BLANK = "（途中から引き継いだ企画です。引き継ぎを終えると、ここに内容が入ります）"
AUTO = "<!-- 引き継ぎから自動で作成 -->"


async def copy(ws, docs: dict) -> bool:
    """GitHubの文書の写しを置く。READMEは、そのまま概要にする。"""
    changed, keep = False, set()
    for path, text in docs.items():
        body = f"{COPY}{path}` の写しです。直すときはGitHubで直してください。\n\n{text}"
        if path.lower() == "readme.md":
            old = ws.read("README.md")
            if old and "まだ企画の段階です。" not in old and not old.startswith(COPY):
                continue   # こちらで書いた概要があれば、上書きしない
            changed |= await ws.write("README.md", body, "GitHubのREADMEを反映")
        else:
            name = f"docs/引き継ぎ/{path.replace('/', '_')}"
            keep.add(name)
            changed |= await ws.write(name, body, f"GitHubの文書を反映: {path}")
    for old in (ws.root / "docs/引き継ぎ").glob("*.md"):   # GitHubで消えたり、名前が変わったりしたもの
        name = str(old.relative_to(ws.root))
        if name not in keep and ws.read(name).startswith(COPY):
            old.unlink()
            changed |= await ws.commit(f"GitHubにない写しを消す: {old.name}")
    return changed


def taken(bot, category_id) -> bool:
    return bot.store.one("SELECT 1 FROM rooms WHERE category_id=? AND kind='take'", category_id) is not None


async def follow(bot, category_id, force: bool = False) -> bool:
    """引き継いだ企画の文書を、GitHubの今の内容に合わせる。変わったら True。"""
    p = bot.store.project(category_id)
    if not taken(bot, category_id):
        return False
    changed = False
    if p["repo"]:
        sha = (await bot.github.branch(p["repo"], p["base"]))["commit"]["sha"]
        if force or bot.store.meta(f"docs_from:{category_id}") != sha:
            changed = await copy(bot.space(category_id), await bot.github.texts(p["repo"], p["base"], wanted))
            bot.store.meta(f"docs_from:{category_id}", sha)
    return await fill_plan(bot, category_id) or changed


async def fill_plan(bot, category_id) -> bool:
    """企画書がひな形のままなら、引き継ぎで集まった内容で埋める。人やClaudeが書いたものは変えない。"""
    ws, store = bot.space(category_id), bot.store
    old, p = ws.read("docs/企画書.md"), store.project(category_id)
    if not (AUTO in old or BLANK in old or "途中から引き継いだ企画です。これまでの資料は" in old and "（未定）" in old):
        return False
    room = store.one("SELECT * FROM rooms WHERE category_id=? AND kind='take' ORDER BY thread_id DESC", category_id)
    got = {k: [n["text"] for n in rooms.notes(store, room["thread_id"], k)] if room else [] for k in ("state", "decision", "todo", "care")}
    about = next((x.strip() for x in ws.read("README.md").removeprefix(COPY).split("\n\n")[1:] if x.strip() and not re.match(r"\s*([#>`|!\[<]|まだ企画の段階)", x)), "")
    if not about and not any(got.values()):
        return False
    docs = [x.stem for x in sorted((ws.root / "docs/引き継ぎ").glob("*.md"))]
    parts = [("ひとことで言うと", [cut(about.replace("**", ""), 500) or "（未定）"]), ("今の状況", got["state"]), ("決まっていること", got["decision"]),
             ("残っていること", got["todo"]), ("気をつけること", got["care"]), ("くわしい資料", docs)]
    text = f"# 企画書: {p['name']}\n\n{AUTO}\n"
    for title, lines in parts:
        if lines:
            text += f"\n## {title}\n\n" + (lines[0] if title == "ひとことで言うと" else "\n".join(f"- {x}" for x in lines)) + "\n"
    return await ws.write("docs/企画書.md", text, "引き継ぎの内容を企画書に入れる")


@on("docs_new")
async def docs_new(bot, i, category_id, _):
    """#資料 を、今の内容で出し直す。"""
    bot.need_member(i.user, category_id)
    await i.response.defer(ephemeral=True, thinking=True)
    note = ""
    try:
        await follow(bot, category_id, force=True)
    except GitHubError as e:
        note = f"\n⚠️ GitHubの文書は取れませんでした。{e}"
    failed = await bot.sync_docs(category_id, force=True)
    if failed:
        note += "\n⚠️ 出せなかった文書: " + "、".join(failed) + "\n少し待って、もう一度押してください。続くときは `room logs` を確かめてください。"
    await say(i, cut(f"<#{bot.store.project(category_id)['docs_ch']}> を更新しました。{note}", 1900))


@on("take_plan")
async def take_plan(bot, i, category_id, _):
    bot.need_member(i.user, category_id)
    bot.budget(category_id)
    await i.response.send_message("🤖 資料を読んで、企画書をまとめています…", ephemeral=True)
    bot.spawn(bot.chat(category_id, i.channel, call=(
        f"[{i.user.display_name}] 途中から引き継いだ企画です。README.md、docs/引き継ぎ/、docs/決定事項.md を読み、docs/企画書.md を今の内容に合わせて書き直してください。"
        f"見出しは、ひとことで言うと、目的、主な内容、今の状況、残っていること、未決定のこと。資料にないことは「（未定）」とし、推測で埋めないでください。「{AUTO}」の行は消してください。"
        "終わったら、変えた点と、人に決めてほしいことを短く教えてください。")))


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
