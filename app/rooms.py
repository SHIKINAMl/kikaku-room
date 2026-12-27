"""集まりのスレッド。会議・ふりかえり・テストプレイを、同じ仕組みで扱う。

スレッドに書いたことがそのまま記録になる。「決定：…」「宿題：…」と書くか、投稿に 📌 📝 を付けると拾う。
"""
import io
import logging
import re

import discord

from . import ai, desk, topics, tracker, when
from .github import GitHubError
from .store import now
from .text import cut
from .ui import BLUE, GREEN, PING, QUIET, Act, Modal, Refuse, SafeView, buttons, field, on, pick_one, react, say

log = logging.getLogger(__name__)
DAY = 86400
GREY = discord.ButtonStyle.secondary
KINDS = {"meet": ("📋", "会議", "議事録"), "retro": ("🔍", "ふりかえり", "ふりかえり"), "test": ("🎮", "テストプレイ", "テストプレイ")}
PARTS = {"decision": "決まったこと", "todo": "宿題", "good": "良かったこと", "bad": "困ったこと", "try": "次に試すこと", "bug": "不具合"}
MARKS = {"📌": "decision", "📝": "todo"}

MINUTES = """会議のメモと文字起こしから、議事録の材料を日本語で作ります。
- 書かれていることだけを使う。決まったのか、案が出ただけなのかを区別し、はっきり決まったものだけを decisions に入れる。
- 文字起こしには聞き間違いがある。意味が通らないところは推測で埋めず、省く。
- 「すでに記録済み」にあるものは、繰り返さない。発言を評価したり、特定の人を責めたりする書き方をしない。
次の形のJSONだけを返す:
{"summary":"話した内容のまとめ（600字以内。箇条書き可）","decisions":["決まったこと"],"todos":["内容 / 担当の名前 / 期限（分からない部分は空）"],"open":["結論が出なかったこと"]}"""


@desk.place("meet", "📋 会議", "1. 日時を決めて会議を開く\n2. スレッドで出欠と進捗を集める（議題はボットがまとめます）\n3. 「会議を終える」で議事録を残す")
def meet_panel(bot, category_id):
    row = bot.store.one("SELECT * FROM regular WHERE category_id=?", category_id)
    return ([("会議を開く", "meet_new", GREEN), ("日程を調整する", "date_new", BLUE), ("定例を決める", "regular", GREY), ("ふりかえり", "retro_new", GREY),
             ("宿題の一覧", "todos", GREY), ("自分の予定", "mine", GREY)],
            f"🔁 定例: **{when.show(row['next_at'])}** から{'毎週' if row['weeks'] == 1 else str(row['weeks']) + '週ごと'}" if row else "")


@desk.place("test", "🎮 テストプレイ", "遊べる版を出すとスレッドができ、「感想を書く」で良かった点や不具合を集められます。\nGitHubでリリースを作ると、自動でここに出ます。")
def test_panel(bot, category_id):
    return [("遊べる版を出す", "test_new", GREEN)], ""


def get(store, thread_id):
    return store.one("SELECT * FROM rooms WHERE thread_id=?", thread_id)


def need(bot, i, thread_id, *, still_open=True):
    row = get(bot.store, thread_id)
    if not row:
        raise Refuse("この集まりの記録がありません。")
    if row["kind"] == "test":   # 「見るだけ」の人にも、遊んだ感想を書いてもらう
        p = bot._open(row["category_id"])
        if not bot.is_member(i.user, p) and not bot.has_role(i.user, p["viewer_role"]):
            raise Refuse("この企画の人だけが使えます。")
    else:
        bot.need_member(i.user, row["category_id"])
    if still_open and row["status"] != "open":
        raise Refuse("もう終わっています。")
    return row


def notes(store, thread_id, *kinds) -> list:
    return store.all(f"SELECT * FROM notes WHERE thread_id=? AND kind IN ({','.join('?' * len(kinds))}) ORDER BY id", thread_id, *kinds)


def todos(store, category_id, user_id=None) -> list:
    return store.all("SELECT * FROM notes WHERE category_id=? AND kind='todo' AND done=0" + (" AND user_id=?" if user_id else "") + " ORDER BY due IS NULL, due, id",
                     category_id, *([user_id] if user_id else []))


def member_named(store, category_id, name: str) -> tuple[int | None, str]:
    """書かれた名前からメンバーを探す。"""
    name = name.strip().lstrip("@").removesuffix("さん").strip()
    rows = store.all("SELECT * FROM members WHERE category_id=?", category_id)
    hit = [m for m in rows if name and m["name"] == name] or [m for m in rows if name and (name in m["name"] or m["name"] in name)]
    return (hit[0]["user_id"], hit[0]["name"]) if len(hit) == 1 else (None, name)


def read_todo(store, category_id, text: str) -> dict:
    """「内容 / 担当 / 期限」を読む。担当と期限は、なくてもよい。"""
    parts = [x.strip(" /／") for x in re.split(r"\s+[/／]\s*|\s*／\s*", text)]
    due, name = None, ""
    for x in parts[1:3]:
        try:
            due = when.parse_day(x).isoformat()
        except ValueError:
            name = name or x
    user_id, name = member_named(store, category_id, name)
    return {"text": cut(parts[0], 300), "user_id": user_id, "name": name, "due": due}


def todo_line(row) -> str:
    return cut(row["text"], 120) + "".join(f" / {x}" for x in (row["name"], when.show_day(row["due"]) if row["due"] else "") if x)


def add_todo(store, category_id, thread_id, text, message_id=None):
    return store.insert("notes", category_id=category_id, thread_id=thread_id, kind="todo", message_id=message_id, **read_todo(store, category_id, text))


# ---- 議題 ----
def agenda(bot, row) -> list[tuple[str, list[str]]]:
    """これまでの記録から議題を組み立てる。AIは使わない。"""
    store, c = bot.store, row["category_id"]
    last = store.one("SELECT MAX(made_at) AS at FROM rooms WHERE category_id=? AND kind='meet' AND status='done'", c)["at"] or now() - 7 * DAY
    stale = now() - int(bot.settings.number(c, "stale_days")) * DAY
    found = [("🗒️ 話したいこと", [f"{cut(n['text'], 150)}（{n['name']}）" for n in notes(store, row["thread_id"], "topic")]),
             ("📣 進捗", [f"**{n['name']}** {cut(n['text'], 250)}" for n in notes(store, row["thread_id"], "report")]),
             ("📝 残っている宿題", [todo_line(n) for n in todos(store, c)]),
             ("✅ 前回から終わったこと", [tracker.link(r, 40) for r in store.all("SELECT * FROM issues WHERE category_id=? AND status='完了' AND active_at>? ORDER BY number", c, last)]),
             ("⏰ 止まっていそうなこと", [f"{tracker.link(r, 40)}　{r['status']}" for r in store.all(
                 "SELECT * FROM issues WHERE category_id=? AND state='open' AND status IN ('対応中','レビュー待ち','確認待ち') AND active_at<? ORDER BY active_at", c, stale)]),
             ("🚩 近い公開予定", tracker.release_lines(store, c)[:3]),
             ("💭 まだIssueになっていない話", [f"<#{t['thread_id']}>" for t in store.all(
                 "SELECT thread_id FROM topics WHERE category_id=? AND kind='talk' AND thread_id NOT IN (SELECT thread_id FROM issues WHERE category_id=? AND thread_id IS NOT NULL)"
                 " ORDER BY thread_id DESC LIMIT 8", c, c)])]
    return [(title, lines) for title, lines in found if lines]


def card(bot, row) -> dict:
    store, t, c, kind = bot.store, row["thread_id"], row["category_id"], row["kind"]
    done, embed = row["status"] == "done", discord.Embed(title=f"{KINDS[kind][0]} {cut(row['title'], 200)}")
    if kind == "meet":
        embed.description = f"**{when.show(row['at'])}**" + ("　終了" if done else "")
        said = store.all("SELECT * FROM rsvps WHERE thread_id=?", t)
        for answer in ("出る", "遅れる", "出られない"):
            if people := [f"<@{r['user_id']}>" for r in said if r["answer"] == answer]:
                embed.add_field(name=f"{answer}（{len(people)}）", value=tracker.fit(["、".join(people)]))
        if not done:
            for title, lines in agenda(bot, row):
                embed.add_field(name=title, value=tracker.fit([f"・{x}" for x in lines], 700), inline=False)
    elif kind == "test":
        stars = [int(n["text"]) for n in notes(store, t, "star")]
        embed.description = (row["link"] or "") + (f"\n⭐ {sum(stars) / len(stars):.1f} / 5（{len(stars)}人）" if stars else "")
    else:
        embed.description = "気軽に書いてください。だれかを責めるのではなく、次を良くするための場です。"
    for part, title in PARTS.items():
        if rows := notes(store, t, part):
            embed.add_field(name=f"{title}（{len(rows)}）", value=tracker.fit([f"・{todo_line(r) if part == 'todo' else cut(r['text'], 150)}" for r in rows], 600), inline=False)
    while len(embed) > 5500:   # 全体で6000文字まで
        embed.remove_field(len(embed.fields) - 1)
    if done:
        items = [Act("todo_issue", c, t, "宿題をIssueにする", row=0)] if kind != "test" else [Act("note_issue", c, t, "Issueにする", row=0)]
    elif kind == "meet":
        items = [Act("rsvp_yes", c, t, "出る", GREEN, 0), Act("rsvp_late", c, t, "遅れる", row=0), Act("rsvp_no", c, t, "出られない", row=0),
                 Act("room_report", c, t, "進捗を書く", BLUE, 1), Act("room_topic", c, t, "話したいことを足す", row=1),
                 Act("room_note", c, t, "決定・宿題を書く", row=2), Act("poll_new", c, t, "投票で決める", row=2),
                 Act("room_end", c, t, "会議を終える", BLUE, 2)] + ([Act("rec_new", c, t, "録音する", row=1)] if bot.cfg.voice_dir else [])
    elif kind == "test":
        items = [Act("test_say", c, t, "感想を書く", GREEN, 0), Act("note_issue", c, t, "Issueにする", BLUE, 0), Act("room_end", c, t, "まとめて終える", row=0)]
    else:
        items = [Act("retro_say", c, t, "書く", GREEN, 0), Act("room_end", c, t, "まとめて終える", BLUE, 0)]
    return {"embed": embed, "view": buttons(*items)}


async def refresh(bot, thread_id) -> None:
    row = get(bot.store, thread_id)
    if row and (thread := await tracker.open_channel(bot, thread_id)):
        try:
            await thread.get_partial_message(row["card_id"]).edit(**card(bot, row), allowed_mentions=QUIET)
        except discord.NotFound:
            pass


def everyone(store, category_id, skip=()) -> list[int]:
    """お休み中の人を除いた、企画の全員。"""
    return [m["user_id"] for m in store.all("SELECT user_id FROM members WHERE category_id=?", category_id)
            if m["user_id"] not in skip and not tracker.is_away(store, m["user_id"])]


async def create(bot, category_id, kind: str, title: str, at: int, host=None, link: str = "", extra: str = "", files=()):
    store, (icon, _, _) = bot.store, KINDS[kind]
    channel = bot.get_channel(store.place(category_id, "test" if kind == "test" else "meet"))
    if not channel:
        raise Refuse("この企画には、まだ会議のチャンネルがありません。管理者が `/setup` を実行すると作られます。")
    head = await channel.send(f"{icon} **{cut(title, 80)}**" + (f"　{when.show(at)}" if kind == "meet" else ""), allowed_mentions=QUIET)
    day = f"{when.show(at).split('（')[0]} " if kind != "test" else ""
    thread = await head.create_thread(name=cut(f"{day}{title}", 90), auto_archive_duration=10080)
    store.insert("rooms", thread_id=thread.id, category_id=category_id, kind=kind, title=title, at=at, host_id=host.id if host else None,
                 head_id=head.id, link=link, made_at=now(), stage=1 if at - now() < DAY else 0)
    for a in store.all("SELECT user_id FROM away WHERE until>=?", when.day_of(at).isoformat()) if kind == "meet" else ():
        if store.one("SELECT 1 FROM members WHERE category_id=? AND user_id=?", category_id, a["user_id"]):
            store.run("REPLACE INTO rsvps VALUES(?,?,?)", thread.id, a["user_id"], "出られない")
    message = await thread.send(**card(bot, get(store, thread.id)), allowed_mentions=QUIET, **({"files": list(files)} if files else {}))
    store.update("rooms", {"thread_id": thread.id}, card_id=message.id)
    call = " ".join(f"<@{u}>" for u in everyone(store, category_id))
    text = {"meet": f"{call}\n出欠と、できれば進捗をお願いします。\n会議中は、ここに書いたことがメモになります。`決定：…` `宿題：内容 / 担当 / 期限` と書くか、投稿に 📌（決定）📝（宿題）を付けると記録します。",
            "retro": f"{call}\n「書く」から、良かったこと、困ったこと、次に試すことを書いてください。",
            "test": f"{extra}\n遊んだら「感想を書く」を押してください。良かった点だけでも、短くても大丈夫です。".strip()}[kind]
    await thread.send(cut(text, 1900), allowed_mentions=PING if kind != "test" else QUIET, silent=tracker.quiet(bot, category_id))
    await desk.put(bot, category_id, "test" if kind == "test" else "meet", move=True)
    return get(store, thread.id)


@on("meet_new")
async def meet_new(bot, i, category_id, _):
    bot.need_member(i.user, category_id)

    async def done(i, v):
        at = when.parse(v[1]) if v[1].strip() else now()
        await i.response.defer(ephemeral=True)
        row = await create(bot, category_id, "meet", v[0].strip(), at, i.user)
        for x in [x.strip(" -・　") for x in v[2].splitlines() if x.strip(" -・　")][:10]:
            bot.store.insert("notes", category_id=category_id, thread_id=row["thread_id"], kind="topic", text=cut(x, 300), user_id=i.user.id, name=i.user.display_name)
        await refresh(bot, row["thread_id"])
        await say(i, f"会議のスレッドを作りました → <#{row['thread_id']}>")
    await i.response.send_modal(Modal("会議を開く", [
        field("名前", "会議", limit=80), field("日時（空なら今から）", required=False, limit=30, hint="例: 1/10 21:00"),
        field("話したいこと（1行に1つ。なくてもよい）", long=True, required=False, limit=1000)], done))


@on("retro_new")
async def retro_new(bot, i, category_id, _):
    bot.need_member(i.user, category_id)

    async def done(i, v):
        await i.response.defer(ephemeral=True)
        row = await create(bot, category_id, "retro", v[0].strip(), now(), i.user)
        await say(i, f"ふりかえりを始めました → <#{row['thread_id']}>")
    await i.response.send_modal(Modal("ふりかえりを始める", [field("何のふりかえりか", limit=80, hint="例: 展示会、9月の開発")], done))


@on("test_new")
async def test_new(bot, i, category_id, _):
    bot.need_member(i.user, category_id)

    async def done(i, v):
        link = v[1].strip()
        if link and not link.startswith(("https://", "http://")):
            raise Refuse("リンクは https:// から書いてください。")
        await i.response.defer(ephemeral=True)
        row = await create(bot, category_id, "test", v[0].strip(), now(), i.user, link, f"**見てほしいところ**\n{v[2].strip()}" if v[2].strip() else "")
        await say(i, f"出しました → <#{row['thread_id']}>　ファイルを直接配るときは、スレッドに貼ってください。")
    await i.response.send_modal(Modal("遊べる版を出す", [
        field("版の名前", limit=80, hint="例: 0.3、展示会版"), field("遊べる場所のリンク", required=False, limit=300, hint="https://"),
        field("見てほしいところ", long=True, required=False, limit=800, hint="例: 2面の難しさ、音の大きさ")], done))


@on("regular")
async def regular(bot, i, category_id, _):
    bot.need_lead(i.user, category_id)
    old = bot.store.one("SELECT * FROM regular WHERE category_id=?", category_id)

    async def done(i, v):
        if not v[1].strip():
            bot.store.run("DELETE FROM regular WHERE category_id=?", category_id)
            text = "定例をやめました。"
        else:
            weeks = int(v[2]) if v[2].strip() in ("1", "2", "3", "4") else 0
            if not weeks:
                raise Refuse("何週ごとかは、1〜4の数字で書いてください。")
            at = when.next_weekly(v[1])
            bot.store.run("REPLACE INTO regular VALUES(?,?,?,?)", category_id, v[0].strip() or "定例会議", at, weeks)
            text = f"定例を決めました。次は {when.show(at)} です。前日になると、会議のスレッドを自動で作ります。"
        await i.response.defer(ephemeral=True)
        await desk.put(bot, category_id, "meet")
        await say(i, text)
    await i.response.send_modal(Modal("定例を決める", [
        field("名前", old["title"] if old else "定例会議", limit=80),
        field("曜日と時刻（空にすると定例をやめる）", weekly_text(old["next_at"]) if old else "", required=False, limit=20, hint="例: 日 21:00"),
        field("何週ごとか", str(old["weeks"]) if old else "1", limit=1)], done))


def weekly_text(at: int) -> str:
    day, time = when.show(at).split("（")[1].split("）")
    return f"{day}{time}"


# ---- 会議の前と最中 ----
async def answer(bot, i, thread_id, text: str) -> None:
    need(bot, i, thread_id)
    bot.store.run("REPLACE INTO rsvps VALUES(?,?,?)", thread_id, i.user.id, text)
    await i.response.defer(ephemeral=True)
    await refresh(bot, thread_id)
    await say(i, f"「{text}」にしました。" + ("進捗だけでも書いておくと、当日に伝わります。" if text == "出られない" else ""))


for _name, _text in (("rsvp_yes", "出る"), ("rsvp_late", "遅れる"), ("rsvp_no", "出られない")):
    on(_name)(lambda bot, i, _c, t, _text=_text: answer(bot, i, t, _text))


@on("room_report")
async def room_report(bot, i, category_id, thread_id):
    need(bot, i, thread_id)
    old = bot.store.one("SELECT * FROM notes WHERE thread_id=? AND kind='report' AND user_id=?", thread_id, i.user.id)

    async def done(i, v):
        need(bot, i, thread_id)
        text = "\n".join(f"{t}: {x.strip()}" for t, x in zip(("やった", "次", "困り"), v) if x.strip())
        if not text:
            raise Refuse("どれか1つは書いてください。")
        bot.store.run("DELETE FROM notes WHERE thread_id=? AND kind='report' AND user_id=?", thread_id, i.user.id)
        bot.store.insert("notes", category_id=category_id, thread_id=thread_id, kind="report", text=text, user_id=i.user.id, name=i.user.display_name)
        await i.response.defer(ephemeral=True)
        await refresh(bot, thread_id)
        await say(i, "議題に載せました。もう一度押すと直せます。")
    was = dict(x.split(": ", 1) for x in re.split(r"\n(?=(?:次|困り): )", old["text"])) if old else {}
    await i.response.send_modal(Modal("進捗を書く", [
        field("やったこと", was.get("やった", ""), long=True, required=False, limit=500), field("次にやること", was.get("次", ""), long=True, required=False, limit=500),
        field("困っていること・相談したいこと", was.get("困り", ""), long=True, required=False, limit=500)], done))


@on("room_topic")
async def room_topic(bot, i, category_id, thread_id):
    need(bot, i, thread_id)

    async def done(i, v):
        need(bot, i, thread_id)
        bot.store.insert("notes", category_id=category_id, thread_id=thread_id, kind="topic", text=v[0].strip(), user_id=i.user.id, name=i.user.display_name)
        await i.response.defer(ephemeral=True)
        await refresh(bot, thread_id)
        await say(i, "議題に足しました。")
    await i.response.send_modal(Modal("話したいこと", [field("話したいこと", limit=300)], done))


@on("room_note")
async def room_note(bot, i, category_id, thread_id):
    need(bot, i, thread_id)

    async def done(i, v):
        need(bot, i, thread_id)
        lines = []
        for x in v[0].splitlines():
            if x.strip():
                bot.store.insert("notes", category_id=category_id, thread_id=thread_id, kind="decision", text=cut(x.strip(), 300), user_id=i.user.id, name=i.user.display_name)
                lines.append(f"📌 {x.strip()}")
        for x in v[1].splitlines():
            if x.strip():
                add_todo(bot.store, category_id, thread_id, x)
                lines.append(f"📝 {x.strip()}")
        if not lines:
            raise Refuse("どちらかを書いてください。")
        await i.response.send_message(cut("\n".join(lines), 1900), allowed_mentions=QUIET)
        await refresh(bot, thread_id)
    await i.response.send_modal(Modal("決定・宿題を書く", [
        field("決まったこと（1行に1つ）", long=True, required=False, limit=1000),
        field("宿題（1行に1つ。内容 / 担当 / 期限）", long=True, required=False, limit=1000, hint="敵の絵を3枚 / 花子 / 1/17")], done))


async def posted(bot, message, row) -> None:
    """集まりのスレッドに書き込まれたとき。"""
    if row["kind"] == "test":
        return
    c, t, store, got = row["category_id"], row["thread_id"], bot.store, False
    for n, line in enumerate(message.clean_content.splitlines()):
        found = re.match(r"\s*(決定|宿題)\s*[:：]\s*(.+)", line)
        if not found:
            continue
        got, key = True, message.id * 100 + min(n, 99) if n else message.id   # 1つの投稿に何行書いても、それぞれ残す
        if found[1] == "決定":
            store.insert("notes", category_id=c, thread_id=t, kind="decision", text=cut(found[2].strip(), 300), user_id=message.author.id, name=message.author.display_name, message_id=key)
        else:
            add_todo(store, c, t, found[2], key)
    for a in message.attachments:   # ほかの道具で作った文字起こしも、議事録の材料にする
        if a.filename.lower().endswith((".txt", ".md", ".vtt", ".srt")) and a.size <= 1024 * 1024 and row["kind"] == "meet":
            await add_transcript(bot, row, (await a.read()).decode("utf-8", errors="replace"))
            got = True
    if got:
        await react(message, "✅")
        await refresh(bot, t)


async def reacted(bot, payload, row) -> None:
    """投稿に 📌 か 📝 が付いたとき。"""
    kind = MARKS.get(str(payload.emoji))
    if not kind or row["status"] != "open" or row["kind"] == "test":
        return
    thread = await tracker.open_channel(bot, row["thread_id"])
    message = await thread.fetch_message(payload.message_id)
    if message.author.bot or not message.clean_content.strip():
        return
    text = " ".join(message.clean_content.split())
    if kind == "todo":
        made = add_todo(bot.store, row["category_id"], row["thread_id"], text, message.id)
    else:
        made = bot.store.insert("notes", category_id=row["category_id"], thread_id=row["thread_id"], kind=kind, text=cut(text, 300), user_id=message.author.id,
                                name=message.author.display_name, message_id=message.id)
    if made:
        await react(message, "✅")
        await refresh(bot, row["thread_id"])


async def add_transcript(bot, row, text: str) -> None:
    old = get(bot.store, row["thread_id"])["transcript"]
    bot.store.update("rooms", {"thread_id": row["thread_id"]}, transcript=f"{old}\n{text}".strip()[-200000:])


# ---- 感想とふりかえり ----
@on("test_say")
async def test_say(bot, i, category_id, thread_id):
    need(bot, i, thread_id)

    async def done(i, v):
        need(bot, i, thread_id)
        if not any(x.strip() for x in v):
            raise Refuse("どれか1つは書いてください。")
        if v[3].strip() and v[3].strip() not in "12345":
            raise Refuse("おすすめ度は、1〜5の数字で書いてください。")
        for kind, x in zip(("good", "bad", "bug", "star"), v):
            if kind == "star":
                bot.store.run("DELETE FROM notes WHERE thread_id=? AND kind='star' AND user_id=?", thread_id, i.user.id) if x.strip() else None
            if x.strip():
                bot.store.insert("notes", category_id=category_id, thread_id=thread_id, kind=kind, text=x.strip(), user_id=i.user.id, name=i.user.display_name)
        await i.response.defer(ephemeral=True)
        await refresh(bot, thread_id)
        await say(i, "ありがとうございます。スクリーンショットや動画は、このスレッドに貼ってください。")
    await i.response.send_modal(Modal("遊んだ感想（書けるところだけで大丈夫）", [
        field("良かったところ", long=True, required=False, limit=500), field("困った・分かりにくかったところ", long=True, required=False, limit=500),
        field("不具合", long=True, required=False, limit=500, hint="何をしたら、どうなったか"), field("おすすめ度（1〜5）", required=False, limit=1)], done))


@on("retro_say")
async def retro_say(bot, i, category_id, thread_id):
    need(bot, i, thread_id)

    async def done(i, v):
        need(bot, i, thread_id)
        lines = [(kind, x.strip()) for kind, text in zip(("good", "bad", "try"), v) for x in text.splitlines() if x.strip()]
        if not lines:
            raise Refuse("どれか1つは書いてください。")
        for kind, x in lines:
            bot.store.insert("notes", category_id=category_id, thread_id=thread_id, kind=kind, text=cut(x, 300), user_id=i.user.id, name=i.user.display_name)
        await i.response.defer(ephemeral=True)
        await refresh(bot, thread_id)
        await say(i, "載せました。だれが書いたかは表示しません。")
    await i.response.send_modal(Modal("ふりかえりを書く（1行に1つ）", [
        field("良かったこと・続けたいこと", long=True, required=False, limit=800), field("困ったこと", long=True, required=False, limit=800),
        field("次に試すこと", long=True, required=False, limit=800)], done))


# ---- 終える ----
@on("room_end")
async def room_end(bot, i, category_id, thread_id):
    row = need(bot, i, thread_id, still_open=False)
    bot.need_member(i.user, category_id)
    if row["status"] != "open" and row["kind"] != "meet":
        raise Refuse("もう終わっています。")
    await i.response.defer(ephemeral=True, thinking=True)
    draft = {"summary": "", "open": [], "decision": [n["text"] for n in notes(bot.store, thread_id, "decision")],
             "todo": [todo_text(n) for n in notes(bot.store, thread_id, "todo")]}
    note = ""
    if row["kind"] == "retro":
        draft["todo"] = [n["text"] for n in notes(bot.store, thread_id, "try")]
    elif row["kind"] == "meet" and bot.cfg.ai:
        try:
            await enrich(bot, row, i.channel, draft)
            note = "🤖 Claudeがまとめました。聞き間違いや抜けがないか、確かめてください。"
        except (ai.AIError, Refuse) as e:
            note = f"⚠️ {e}\nメモだけで議事録を作ります。"
    await show_draft(bot, i, row, draft, note)


def todo_text(n) -> str:
    return n["text"] + (f" / {n['name']}" if n["name"] else "") + (f" / {n['due']}" if n["due"] else "")


async def enrich(bot, row, channel, draft: dict) -> None:
    known = "\n".join([*(f"決定: {x}" for x in draft["decision"]), *(f"宿題: {x}" for x in draft["todo"])])
    names = "、".join(m["name"] for m in bot.store.all("SELECT name FROM members WHERE category_id=?", row["category_id"]))
    talk, full = await topics.transcript(channel, 300), row["transcript"]
    if not talk and not full:
        return
    reports = "\n".join(f"{n['name']}: {n['text']}" for n in notes(bot.store, row["thread_id"], "report", "topic"))
    data = ai.parse_json(await bot.ask(row["category_id"], MINUTES, f"会議: {row['title']}\nメンバー: {names}\n\nすでに記録済み:\n{known or 'なし'}\n\n進捗と議題:\n{reports or 'なし'}\n\n"
                                       f"メモ:\n{talk or 'なし'}\n\n文字起こし:\n{full[-120000:] or 'なし'}"))

    def lines(key):
        return [cut(" ".join(str(x).split()), 300) for x in data.get(key) or [] if str(x).strip()][:15]
    draft["summary"] = cut(str(data.get("summary") or ""), 1500)
    draft["open"] = lines("open")
    draft["decision"] += [x for x in lines("decisions") if x not in draft["decision"]]
    draft["todo"] += [re.sub(r"(\s*/\s*)+$", "", x) for x in lines("todos")]


async def show_draft(bot, i, row, draft, note="", edit=False) -> None:
    kind = row["kind"]
    parts = [note, draft["summary"], *(f"**{t}**\n" + "\n".join(f"・{x}" for x in draft[k]) for k, t in (("decision", "📌 決まったこと"), ("todo", "📝 宿題"), ("open", "❔ 結論が出なかったこと")) if draft[k])]
    text = cut("\n\n".join(x for x in parts if x) or {"meet": "メモがありません。このまま終えると、出欠だけが残ります。", "test": "集まった感想を、#資料 にまとめます。",
                                                     "retro": "書かれたことを、#資料 にまとめます。"}[kind], 1900)
    view = SafeView(1800)

    async def save(i):
        await i.response.edit_message(content="残しています…", view=None)
        await finish(bot, row["thread_id"], draft, i.user)
        await say(i, "残しました。#資料 で読めます。")

    async def change(i):
        async def done(i, v):
            draft.update(summary=v[0].strip(), **{k: split_lines(t) for k, t in zip(("decision", "todo", "open"), v[1:])})
            await show_draft(bot, i, row, draft, edit=True)
        await i.response.send_modal(Modal("直す", [
            field("まとめ", draft["summary"], long=True, required=False, limit=2000), field("決まったこと（1行に1つ）", "\n".join(draft["decision"]), long=True, required=False),
            field("宿題（内容 / 担当 / 期限）", "\n".join(draft["todo"]), long=True, required=False),
            field("結論が出なかったこと", "\n".join(draft["open"]), long=True, required=False, limit=2000)], done))
    view.button("この内容で残す", save, GREEN)
    if kind != "test":
        view.button("直す", change)
    if edit:
        await i.response.edit_message(content=text, view=view)
    else:
        await say(i, text, view=view)


def split_lines(text: str) -> list[str]:
    return [cut(x.strip(" ・　"), 400) for x in text.splitlines() if x.strip(" ・　")]


async def finish(bot, thread_id, draft: dict, user) -> None:
    """決定事項・宿題・議事録を残す。やり直しても、同じものを二重に残さない。"""
    store = bot.store
    row = get(store, thread_id)
    c, kind = row["category_id"], row["kind"]
    async with bot.locks[c, "room"]:
        ws = bot.space(c)
        if kind != "test":
            old = {n["text"]: n for n in notes(store, thread_id, "decision")}
            for text in draft["decision"]:
                if text not in old:
                    store.insert("notes", category_id=c, thread_id=thread_id, kind="decision", text=text, user_id=user.id, name=user.display_name)
                if text not in old or not old[text]["done"]:
                    await ws.decide(text, row["title"])
            store.run("UPDATE notes SET done=1 WHERE thread_id=? AND kind='decision'", thread_id)
            for n in old.values():
                if n["text"] not in draft["decision"]:
                    store.run("DELETE FROM notes WHERE id=?", n["id"])
            kept = {todo_text(n): n for n in notes(store, thread_id, "todo")}
            for text in draft["todo"]:
                if text not in kept:
                    add_todo(store, c, thread_id, text)
            for text, n in kept.items():
                if text not in draft["todo"]:
                    store.run("DELETE FROM notes WHERE id=?", n["id"])
        store.update("rooms", {"thread_id": thread_id}, status="done", made_at=now())
        day = when.day_of(row["at"]).isoformat()
        name = re.sub(r"[^\w.-]+", "_", row["title"]).strip("_.")[:40] or "無題"
        await ws.write(f"docs/{KINDS[kind][2]}/{day}_{name}_{str(thread_id)[-4:]}.md", document(store, row, draft), f"{KINDS[kind][1]}: {row['title']}")
    await refresh(bot, thread_id)
    if thread := await tracker.open_channel(bot, thread_id):
        lines = [f"✅ **{KINDS[kind][1]}を終えました。** 記録は #資料 にあります。", *(f"📌 {x}" for x in draft["decision"]), *(f"📝 {x}" for x in draft["todo"])]
        await thread.send(cut("\n".join(lines), 1900), allowed_mentions=QUIET)
    await bot.sync_docs(c)


def document(store, row, draft) -> str:
    t = row["thread_id"]
    lines = [f"# {row['title']}", "", f"- 日付: {when.show(row['at'])}"]
    if row["kind"] == "meet":
        for a in ("出る", "遅れる", "出られない"):
            names = [who["name"] if (who := store.one("SELECT name FROM members WHERE category_id=? AND user_id=?", row["category_id"], r["user_id"])) else "?"
                     for r in store.all("SELECT * FROM rsvps WHERE thread_id=? AND answer=?", t, a)]
            lines += [f"- {a}: {'、'.join(names)}"] if names else []
        parts = [("まとめ", [draft["summary"]] if draft["summary"] else []), ("決まったこと", [f"- {x}" for x in draft["decision"]]), ("宿題", [f"- {x}" for x in draft["todo"]]),
                 ("結論が出なかったこと", [f"- {x}" for x in draft["open"]]), ("進捗", [f"### {n['name']}\n\n{n['text']}\n" for n in notes(store, t, "report")]),
                 ("話したいこと", [f"- {n['text']}（{n['name']}）" for n in notes(store, t, "topic")])]
    else:
        stars = [int(n["text"]) for n in notes(store, t, "star")]
        lines += [f"- おすすめ度: {sum(stars) / len(stars):.1f} / 5（{len(stars)}人）"] if stars else []
        parts = [("まとめ", [draft["summary"]] if draft["summary"] else []), *((PARTS[k], [f"- {n['text']}" for n in notes(store, t, k)]) for k in ("good", "bad", "bug", "try")),
                 ("決まったこと", [f"- {x}" for x in draft["decision"]]), ("宿題", [f"- {x}" for x in draft["todo"]] if row["kind"] == "retro" else [])]
    for title, body in parts:
        if body:
            lines += ["", f"## {title}", "", *body]
    return "\n".join(lines) + "\n"


# ---- 宿題 ----
@on("todos")
async def todo_list(bot, i, category_id, _):
    bot.need_member(i.user, category_id)
    rows = todos(bot.store, category_id)
    if not rows:
        raise Refuse("残っている宿題はありません。")
    await say(i, cut("**残っている宿題**\n" + "\n".join(f"・{todo_line(r)}" for r in rows), 1900), view=todo_menu(bot, rows))


def todo_menu(bot, rows) -> SafeView:
    async def done(i, values):
        await i.response.defer(ephemeral=True)
        for v in values:
            row = bot.store.one("SELECT * FROM notes WHERE id=?", int(v))
            bot.need_member(i.user, row["category_id"])
            if bot.store.run("UPDATE notes SET done=1 WHERE id=? AND done=0", int(v)).rowcount:
                await tracker.feed(bot, row["category_id"], f"☑️ {i.user.display_name} さんが宿題を終えました: {cut(row['text'], 200)}")
        await say(i, "終わりにしました。")
    return pick_one("終わった宿題を選ぶ", {r["id"]: todo_line(r) for r in rows}, done, many=True)


async def to_issue(bot, i, category_id, thread_id, rows, kind=None) -> None:
    bot.need_member(i.user, category_id)
    bot.need_repo(category_id)
    if not rows:
        raise Refuse("Issueにできるものがありません。")
    texts = {str(r["id"]): r for r in rows}

    async def done(i, value):
        row = texts[value]
        await i.response.defer(ephemeral=True)
        text = " ".join(row["text"].split())
        await topics.preview(bot, i, category_id, thread_id, {
            "title": cut(text, 60), "body": topics.body_of({"what": row["text"]}), "kind": kind or ("bug" if row["kind"] == "bug" else "task"),
            "areas": [], "role": "", "rest": [], "release": None, "note": "✍️ 「直す」で、完了の条件を書いておくと進めやすくなります。"})
    await say(i, "どれをIssueにしますか？", view=pick_one("1つ選ぶ", {k: cut(r["text"].replace("\n", " "), 90) for k, r in texts.items()}, done))


@on("todo_issue")
async def todo_issue(bot, i, category_id, thread_id):
    await to_issue(bot, i, category_id, thread_id, [n for n in notes(bot.store, thread_id, "todo") if not n["done"]])


@on("note_issue")
async def note_issue(bot, i, category_id, thread_id):
    await to_issue(bot, i, category_id, thread_id, list(reversed(notes(bot.store, thread_id, "bug", "bad"))))


# ---- 見回り ----
async def tick(bot, category_id) -> None:
    """定例の準備と、会議の前の知らせ。"""
    store = bot.store
    if (r := store.one("SELECT * FROM regular WHERE category_id=?", category_id)) and r["next_at"] - now() <= DAY:
        step = r["weeks"] * 7 * DAY
        at = r["next_at"]
        # 先に次の日時へ進めておき、作るのに失敗しても同じ会議を何度も作らない
        store.run("UPDATE regular SET next_at=? WHERE category_id=?", at + step * (1 + max(0, now() - at) // step), category_id)
        if at > now():
            await create(bot, category_id, "meet", r["title"], at)
    for row in store.all("SELECT * FROM rooms WHERE category_id=? AND kind='meet' AND status='open'", category_id):
        left, t = row["at"] - now(), row["thread_id"]
        said = {x["user_id"]: x["answer"] for x in store.all("SELECT * FROM rsvps WHERE thread_id=?", t)}
        if row["stage"] == 0 and 600 < left <= DAY:
            people, text = everyone(store, category_id, said), f"⏰ **{when.show(row['at'])}** に会議があります。出欠と進捗をお願いします。"
        elif row["stage"] <= 1 and -3600 < left <= 600:
            people, text = [u for u, a in said.items() if a != "出られない"], "🔔 **まもなく会議です。** 議題は、このスレッドの上にまとめてあります。"
        elif row["stage"] <= 2 and left < -DAY:
            people, text = [row["host_id"]] if row["host_id"] else [], "会議が終わっていたら、「会議を終える」を押してください。議事録が残ります。"
        else:
            continue
        store.update("rooms", {"thread_id": t}, stage=1 if left > 600 else 2 if left > -3600 else 3)
        await refresh(bot, t)
        if thread := await tracker.open_channel(bot, t):
            await thread.send(cut(" ".join(f"<@{u}>" for u in people) + "\n" + text, 1900), allowed_mentions=PING, silent=tracker.quiet(bot, category_id) and left > 600)


async def releases(bot, category_id) -> None:
    """GitHubのリリースを、遊べる版として出す。"""
    p, store = bot.store.project(category_id), bot.store
    found = await bot.github.releases(p["repo"])
    first = store.once(category_id, "releases")   # つないだ時点で、もうあったものは出さない
    for r in reversed(found):
        if r["draft"] or not store.once(category_id, f"release:{r['id']}") or first or not store.place(category_id, "test"):
            continue
        room = bot.get_channel(store.place(category_id, "test"))
        files, limit = [], min(getattr(room.guild, "filesize_limit", 10 ** 7), 50 * 1024 * 1024) if room else 0
        for a in r["assets"][:5]:   # GitHubを使わない人も遊べるように、送れる大きさなら直接配る
            if a["size"] > limit:
                continue
            try:
                files.append(discord.File(io.BytesIO(await bot.github.release_file(p["repo"], a["id"])), a["name"]))
                limit -= a["size"]
            except GitHubError as e:
                log.warning("リリースのファイルを受け取れません: %s", e)
        note = tracker.plain(cut((r["body"] or "").strip(), 1200))
        if len(files) < len(r["assets"]):
            note += "\n⚠️ 大きくて配れないファイルがあります。リンク先（GitHub）から受け取ってください。"
        row = await create(bot, category_id, "test", cut(r["name"] or r["tag_name"], 80), now(), link=r["html_url"], extra=note, files=files)
        if thread := bot.get_channel(row["thread_id"]):
            await thread.send("サーバー全体にも知らせますか？", view=buttons(Act("announce", category_id, thread.id, "#お知らせ に出す（まとめ役）")))


@on("announce")
async def announce(bot, i, category_id, thread_id):
    p, row = bot.need_lead(i.user, category_id), get(bot.store, thread_id)
    channel = bot.get_channel(int(bot.store.meta("news_ch") or 0))
    if not row or not channel:
        raise Refuse("#お知らせ が見つかりません。")

    async def done(i, v):
        await i.response.defer(ephemeral=True)
        await channel.send(cut(v[0].strip(), 1900), allowed_mentions=QUIET)
        await say(i, f"出しました → <#{channel.id}>")
    await i.response.send_modal(Modal("#お知らせ に出す（メンバー全員に見えます）", [field(
        "お知らせの文", f"🎮 **{p['name']}** の「{row['title']}」が遊べるようになりました。", long=True, limit=1800)], done))
