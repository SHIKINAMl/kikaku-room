"""途中まで進んでいる企画の引き継ぎ。リポジトリのIssue・PR・公開予定・文書と、人が覚えていることをまとめて移す。"""
import json
import logging
import re

from . import ai, desk, roles, rooms, stick, tracker
from .github import GitHubError
from .store import now
from .text import cut
from .ui import BLUE, GREEN, PING, Act, Modal, Refuse, SafeView, buttons, field, on, say, text_file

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
        await copy(bot, category_id, docs)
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


async def copy(bot, category_id, docs: dict) -> bool:
    """GitHubの文書の写しを置く。READMEは、そのまま概要にする。まとめ終わったあとは、概要だけを合わせる。"""
    ws, changed, keep, over = bot.space(category_id), False, set(), finished(bot, category_id)
    bot.store.meta(f"repo_docs:{category_id}", json.dumps(list(docs), ensure_ascii=False))
    for path, text in docs.items():
        body = f"{COPY}{path}` の写しです。直すときはGitHubで直してください。\n\n{text}"
        if path.lower() == "readme.md":
            old = ws.read("README.md")
            if old and "まだ企画の段階です。" not in old and not old.startswith(COPY):
                continue   # こちらで書いた概要があれば、上書きしない
            changed |= await ws.write("README.md", body, "GitHubのREADMEを反映")
        elif not over:
            name = f"docs/引き継ぎ/{path.replace('/', '_')}"
            keep.add(name)
            changed |= await ws.write(name, body, f"GitHubの文書を反映: {path}")
    for old in (ws.root / "docs/引き継ぎ").glob("*.md"):   # GitHubで消えたり、名前が変わったりしたもの
        name = str(old.relative_to(ws.root))
        if name not in keep and ws.read(name).startswith(COPY):
            old.unlink()
            changed |= await ws.commit(f"GitHubにない写しを消す: {old.name}")
    return changed


def finished(bot, category_id) -> bool:
    return bot.store.meta(f"take_done:{category_id}") == "1"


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
            changed = await copy(bot, category_id, await bot.github.texts(p["repo"], p["base"], wanted))
            bot.store.meta(f"docs_from:{category_id}", sha)
    return await fill_plan(bot, category_id) or changed


async def fill_plan(bot, category_id) -> bool:
    """企画書がひな形のままなら、引き継ぎで集まった内容で埋める。人やClaudeが書いたものは変えない。"""
    ws, store = bot.space(category_id), bot.store
    old, p = ws.read("docs/企画書.md"), store.project(category_id)
    if not (AUTO in old or BLANK in old or "途中から引き継いだ企画です。これまでの資料は" in old and "（未定）" in old):
        return False
    room = store.one("SELECT * FROM rooms WHERE category_id=? AND kind='take' ORDER BY thread_id DESC", category_id)
    care = [n["text"] for n in rooms.notes(store, room["thread_id"], "care")] if room else []
    about = next((x.strip() for x in ws.read("README.md").removeprefix(COPY).split("\n\n")[1:] if x.strip() and not re.match(r"\s*([#>`|!\[<]|まだ企画の段階)", x)), "")
    if not about and not care:
        return False
    # 進み具合は「今の状況」に任せ、古くなるものはここに書かない
    parts = [("ひとことで言うと", [cut(about.replace("**", ""), 500) or "（未定）"]), ("気をつけること", care), ("関連する資料", ["決まったこと: 決定事項", "作業と不具合: 今の状況"])]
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


# ---- 引き継ぎを各資料に移す ----
LIMIT = 2.0          # 1回の上限（ドル）。長い文書を1度に読むので、ふだんより大きくする
MOST = 300_000       # 読ませる文字数の上限
MARKS = ("企画書", "決定事項", "ルール", "残っていること", "確かめたいこと")
MERGE = """途中から引き継いだ企画の資料をすべて読み、内容を理解したうえで、これから使う資料に整理し直します。日本語で書きます。
- 資料に書かれていることだけを使う。推測で埋めず、分からないことは「（未定）」とし、確かめたいことに入れる。資料どうしが食い違うときは、新しいほうを採り、確かめたいことに入れる。
- 引き継ぎの資料は、このあと片付ける。企画に必要な内容（目的、対象、遊び方や使い方、仕組み、数値、理由）は、落とさずに企画書へ移す。要約しすぎない。
- 企画書には、進み具合や残りの作業を書かない（別の資料で自動で管理する）。導入手順やコマンドなど、GitHubの文書を見れば足りるものは、場所だけを書く。
- 決定事項は、すでに記録済みのものを繰り返さない。1行に1つ。
- ルールは、作業するときに守ることや注意だけ。1行に1つ。なければ空にする。
- 残っていることは、すでにあるIssueと、もう終わったことを除く。1行に1つ、作業として書く。

次の5つの見出しを、この順番で必ず使い、ほかの前置きは書かない:
===企画書===
（Markdown。「# 企画書: 名前」から始め、ひとことで言うと、目的、対象、主な内容、作り方と構成、未決定のこと、の順。内容に合わせて見出しを足してよい）
===決定事項===
===ルール===
===残っていること===
===確かめたいこと==="""


def papers(ws) -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8", errors="replace") for p in sorted((ws.root / "docs/引き継ぎ").glob("*.md"))}


def draft_path(ws):
    return ws.root / ".git" / "takeover.json"


def cut_up(text: str) -> dict[str, str]:
    """見出しごとに分ける。そろっていなければ断る。"""
    parts = re.split(r"^===\s*(.+?)\s*===\s*$", text, flags=re.M)
    found = {k.strip(): v.strip() for k, v in zip(parts[1::2], parts[2::2])}
    if any(k not in found for k in MARKS) or len(found["企画書"]) < 50:
        raise ai.AIError("Claudeの返事が途中で切れたか、形が崩れていました。もう一度試してください。資料は変えていません。")
    return found


def items(text: str) -> list[str]:
    return [x for x in rooms.split_lines(re.sub(r"^\s*[-*・]\s*", "", text, flags=re.M)) if x not in ("なし", "（なし）", "特になし")]


@on("take_plan")
async def take_plan(bot, i, category_id, _):
    """引き継ぎの資料を読み、各資料に移す案を作る。"""
    bot.need_lead(i.user, category_id)
    ws = bot.space(category_id)
    found = papers(ws)
    if finished(bot, category_id) or not found:
        raise Refuse("まとめる引き継ぎの資料がありません。もう片付いています。")
    if not bot.cfg.ai:
        raise Refuse("ClaudeのAPIキーが設定されていないため、まとめられません。")
    bot.budget(category_id, LIMIT)
    size, model = sum(map(len, found.values())) + len(ws.read("README.md")), bot.settings.show(category_id, "model_plan").split("（")[0]

    async def go(i):
        await i.response.edit_message(content=f"🤖 {model}が読んでいます…（数分かかります）。終わると、このチャンネルに案を出します。", view=None)
        bot.spawn(read_all(bot, category_id, i.channel, i.user))
    await say(i, f"引き継ぎの{len(found)}つの資料（約{size:,}文字）を**{model}**が読み、企画書、決定事項、ルールに移す案を作ります。\n"
              f"案を確かめるまで、資料は変わりません。1回の費用は、多くても${LIMIT:.0f}ほどで止まります。", view=SafeView().button("読んでもらう", go, GREEN))


async def read_all(bot, category_id, channel, user) -> None:
    async with bot.locks[category_id, "take"]:
        ws, store, p = bot.space(category_id), bot.store, bot.store.project(category_id)
        try:
            room = store.one("SELECT * FROM rooms WHERE category_id=? AND kind='take' ORDER BY thread_id DESC", category_id)
            said = [f"{rooms.PARTS[n['kind']]}: {n['text']}" for n in rooms.notes(store, room["thread_id"], *rooms.PARTS)] if room else []
            parts = {"企画の名前": p["name"], "今の企画書": ws.read("docs/企画書.md"), "記録済みの決定事項": ws.read("docs/決定事項.md"), "今のルール": ws.rules(), "引き継ぎで集めたこと": "\n".join(said),
                     "Issue": "\n".join(f"#{r['number']} {r['title']}（{r['status']}）" for r in store.all("SELECT * FROM issues WHERE category_id=? ORDER BY number", category_id)),
                     "PR": "\n".join(f"#{r['number']} {r['title']}（{r['state']}）" for r in store.all("SELECT * FROM prs WHERE category_id=? ORDER BY number", category_id)),
                     "README.md": ws.read("README.md"), **{f"引き継ぎ/{k}": v for k, v in papers(ws).items()}}
            text = "\n\n".join(f"<<<{k}>>>\n{v.strip() or 'なし'}" for k, v in parts.items())
            if len(text) > MOST:
                raise Refuse(f"資料が長すぎて、一度に読めません（約{len(text):,}文字。{MOST:,}文字まで）。#資料 の引き継ぎから、いらないものを減らしてください。")
            draft = cut_up(await bot.ask(category_id, MERGE, text, model="model_plan", once=LIMIT))
        except (Refuse, ai.AIError) as e:
            await channel.send(f"⚠️ {e}")
            return
        draft_path(ws).write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
        lines = [f"📚 <@{user.id}> **引き継ぎの資料をまとめる案ができました。** 企画書の全文は、付けたファイルで読めます。"]
        for k, note in (("決定事項", "足すもの"), ("ルール", "足すもの"), ("残っていること", "まとめてIssueにできます"), ("確かめたいこと", "話し合って決めてください")):
            if got := items(draft[k]):
                lines.append(f"**{k}**（{note}）\n" + tracker.fit([f"・{cut(x, 120)}" for x in got], 380))
        lines.append("「この内容で資料にする」を押すと各資料に入り、引き継ぎの資料は #資料 から外れます。")
        if old := store.meta(f"take_msg:{category_id}"):   # 前の案のボタンを外す
            await stick.strip(bot, dict(zip(("channel_id", "message_id"), map(int, old.split(":")))))
        made = await channel.send(cut("\n".join(lines), 1950), file=text_file(draft["企画書"], "企画書の案.md"), allowed_mentions=PING, view=buttons(
            Act("take_ok", category_id, 0, "この内容で資料にする", GREEN), Act("take_plan", category_id, 0, "もう一度読んでもらう"), Act("take_no", category_id, 0, "やめる")))
        store.meta(f"take_msg:{category_id}", f"{channel.id}:{made.id}")


@on("take_ok")
async def take_ok(bot, i, category_id, _):
    bot.need_lead(i.user, category_id)
    ws, store = bot.space(category_id), bot.store
    if not draft_path(ws).exists():
        raise Refuse("この案は、もう使ったか取り消されています。")
    await i.response.defer()
    async with bot.locks[category_id, "take"]:
        if not draft_path(ws).exists():
            return
        draft = json.loads(draft_path(ws).read_text(encoding="utf-8"))
        await ws.write("docs/企画書.md", draft["企画書"].strip() + "\n", "引き継ぎの資料から企画書をまとめる")
        have = ws.read("docs/決定事項.md")
        for x in items(draft["決定事項"]):
            if x not in have:
                await ws.decide(x, "引き継ぎ")
        old = ws.rules()
        if new := [f"- {x}" for x in items(draft["ルール"]) if x not in old]:
            await ws.set_rules(f"{old.strip()}\n" + "\n".join(new))
        room = store.one("SELECT * FROM rooms WHERE category_id=? AND kind='take' ORDER BY thread_id DESC", category_id)
        left = items(draft["残っていること"])
        if room:   # 終わったものを除いた一覧に置き換える。ほかの会議の宿題は変えない
            store.run("DELETE FROM notes WHERE thread_id=? AND kind='todo' AND done=0", room["thread_id"])
            for x in left:
                add(store, room, "todo", x, i.user)
            store.update("rooms", {"thread_id": room["thread_id"]}, status="done")
        # 用済みの資料は #資料 から外す。あとで確かめられるように、中身は別のフォルダに残す
        home, away = ws.root / "docs/引き継ぎ", ws.root / "old/引き継ぎ"
        away.mkdir(parents=True, exist_ok=True)
        for f in list(home.glob("*.md")):
            f.replace(away / f.name)
        store.meta(f"take_done:{category_id}", 1)
        await ws.commit("引き継ぎの資料を片付ける")
        draft_path(ws).unlink()
    await i.edit_original_response(content=cut(f"✅ 各資料に入れ、引き継ぎの資料を片付けました（{i.user.display_name}）。\n企画書 → <#{store.project(category_id)['docs_ch']}>"
                                               + (f"\n残っていること{len(left)}件は、下のボタンでIssueにできます。" if left else ""), 1900), attachments=[],
                                   view=buttons(Act("todo_issues", category_id, room["thread_id"], "まとめてIssueにする", BLUE)) if room and left else None)
    if room:
        await rooms.refresh(bot, room["thread_id"])
    await desk.put(bot, category_id, "plan")
    await bot.sync_docs(category_id)


@on("take_no")
async def take_no(bot, i, category_id, _):
    bot.need_lead(i.user, category_id)
    draft_path(bot.space(category_id)).unlink(missing_ok=True)
    await i.response.edit_message(content="取りやめました。資料は変えていません。", view=None, attachments=[])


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
