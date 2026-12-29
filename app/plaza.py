"""企画をまたぐ場所。アイデア箱、参考資料の棚、掲示板（募集・締め切り・休み・自分の予定）。"""
import re

import discord

from . import desk, rooms, tracker, when
from .store import now
from .text import cut
from .ui import BLUE, GREEN, PING, QUIET, Act, Modal, Refuse, SafeView, buttons, field, on, pick_one, react, say

GREY = discord.ButtonStyle.secondary


@desk.place("idea", "💡 アイデア箱", "思いつきを、1行でもそのまま書いてください。気に入ったものにはリアクションを付けましょう。\n反応が集まると、企画に進めるか声をかけます。")
def idea_panel(bot, _):
    return [("人気のアイデアを見る", "idea_top", BLUE)], ""


@desk.place("shelf", "📚 参考資料", "リンクや作品名を、ひとことと `#タグ` を付けて書くと、棚に入ります。\n例: `https://… 水の表現が参考になる #絵 #水`")
def shelf_panel(bot, _):
    tags = {}
    for row in bot.store.all("SELECT tags FROM shelf"):
        for t in row["tags"].split():
            tags[t] = tags.get(t, 0) + 1
    top = sorted(tags, key=lambda t: -tags[t])[:20]
    return [("探す", "shelf_find", BLUE)], "よく使うタグ: " + " ".join(f"`{t}`" for t in top) if top else ""


@desk.place("board", "📋 掲示板", "企画をまたいだ、募集や予定の場所です。")
def board_panel(bot, _):
    rows = bot.store.all("SELECT * FROM deadlines WHERE day>=? ORDER BY day LIMIT 10", when.today().isoformat())
    away = bot.store.all("SELECT * FROM away WHERE until>=? ORDER BY until", when.today().isoformat())
    lines = ["**⏳ 応募や展示会の締め切り**", *(f"・{when.show_day(r['day'])}　**{r['name']}**　{r['note']}" for r in rows)] if rows else []
    lines += ["**🌴 お休み中**", *(f"・{a['name']}（{when.show_day(a['until']).split('　')[0]}まで）" for a in away)] if away else []
    return ([("自分の予定", "mine", BLUE), ("手伝いを募集する", "ad_new", GREEN), ("締め切りを足す", "dl_new", GREY), ("締め切りを片付ける", "dl_end", GREY),
             ("休みを知らせる", "away", GREY), ("GitHubの名前を登録", "login", GREY), ("新しい企画を作る", "project_new", GREY),
             ("途中の企画を引き継ぐ", "take_new", GREY)], cut("\n".join(lines), 3000))


def need_common(bot, i) -> None:
    role = int(bot.store.meta("member_role") or 0)
    if role and not bot.has_role(i.user, role) and not bot.is_admin(i.user):
        raise Refuse("サーバーのメンバーだけが使えます。")


# ---- 投稿とリアクション ----
async def posted(bot, message) -> bool:
    """共通のチャンネルへの投稿なら処理して True。"""
    c, store = message.channel, bot.store
    if c.id == store.place(0, "idea"):
        text = message.clean_content.strip() or "（添付のアイデア）"
        thread = await message.create_thread(name=cut(re.sub(r"\s+", " ", text), 80), auto_archive_duration=10080)
        store.insert("ideas", message_id=message.id, thread_id=thread.id, user_id=message.author.id, text=cut(text, 1500))
        await react(message, "👍")
        await thread.send("話を広げたいときは、ここにどうぞ。", view=buttons(Act("idea_go", 0, message.id, "企画にする（管理者）")), silent=True)
        return True
    if c.id == store.place(0, "shelf"):
        text = message.clean_content.strip()
        if text:
            tags = [t for t in dict.fromkeys(re.findall(r"(?:^|\s)[#＃]([^\s#＃]{1,30})", text)) if not t.isdigit()][:8]
            store.insert("shelf", message_id=message.id, text=cut(text, 500), tags=" ".join(tags), user_id=message.author.id)
            await react(message, "📚")
            await desk.put(bot, 0, "shelf", move=True)
        return True
    return False


async def reacted(bot, payload, added: bool) -> bool:
    """アイデアへのリアクションなら数えて True。"""
    store = bot.store
    row = store.one("SELECT * FROM ideas WHERE message_id=?", payload.message_id)
    if not row:
        return False
    if payload.user_id == row["user_id"]:
        return True
    if not added:
        store.run("DELETE FROM likes WHERE message_id=? AND user_id=?", payload.message_id, payload.user_id)
        return True
    store.run("INSERT OR IGNORE INTO likes VALUES(?,?)", payload.message_id, payload.user_id)
    if not row["offered"] and likes(store, row["message_id"]) >= int(bot.settings.number(0, "idea_likes")):
        store.update("ideas", {"message_id": row["message_id"]}, offered=1)
        if thread := await tracker.open_channel(bot, row["thread_id"]):
            await thread.send(f"🎉 <@{row['user_id']}> **反応が集まっています。** 企画にしてみませんか？ 管理者が下のボタンを押すと、このアイデアをもとに企画の場所を作ります。",
                              view=buttons(Act("idea_go", 0, row["message_id"], "企画にする（管理者）", GREEN)), allowed_mentions=PING)
    return True


def likes(store, message_id) -> int:
    return store.one("SELECT COUNT(*) AS n FROM likes WHERE message_id=?", message_id)["n"]


def removed(bot, message_id) -> None:
    """投稿が消されたら、棚とアイデアからも外す。"""
    for table in ("shelf", "ideas", "likes"):
        bot.store.run(f"DELETE FROM {table} WHERE message_id=?", message_id)


def jump(bot, key: str, message_id) -> str:
    return f"https://discord.com/channels/{bot.guild_id}/{bot.store.place(0, key)}/{message_id}"


@on("idea_top")
async def idea_top(bot, i, _a, _b):
    need_common(bot, i)
    rows = bot.store.all("SELECT *, (SELECT COUNT(*) FROM likes WHERE likes.message_id=ideas.message_id) AS n FROM ideas WHERE category_id IS NULL ORDER BY n DESC, message_id DESC LIMIT 10")
    if not rows:
        raise Refuse("まだアイデアがありません。")
    await say(i, "\n".join(f"👍{r['n']}　[{cut(re.sub(r'\s+', ' ', r['text']).replace('[', '［').replace(']', '］'), 60)}](<{jump(bot, 'idea', r['message_id'])}>)" for r in rows))


@on("idea_go")
async def idea_go(bot, i, _, message_id):
    if not bot.is_admin(i.user):
        raise Refuse("企画を作れるのは管理者だけです。")
    row = bot.store.one("SELECT * FROM ideas WHERE message_id=?", message_id)
    if not row or row["category_id"]:
        raise Refuse("このアイデアは、もう企画になったか、消されています。")
    from .bot import ask_project

    async def made(category_id):
        bot.store.update("ideas", {"message_id": message_id}, category_id=category_id)
        ws = bot.space(category_id)
        await ws.write("docs/企画書.md", ws.read("docs/企画書.md") + f"\n## もとになったアイデア\n\n{row['text']}\n", "アイデアを企画書に入れる")
        await bot.sync_docs(category_id)
        await tracker.clear(bot, i)
        if thread := await tracker.open_channel(bot, row["thread_id"]):
            await thread.send("🚀 このアイデアから、企画ができました。参加したい人は、ここに書いてください。")
    await ask_project(bot, i, made, cut(re.sub(r"\s+", " ", row["text"]), 30))


@on("shelf_find")
async def shelf_find(bot, i, _a, _b):
    need_common(bot, i)

    async def done(i, v):
        words = [w.lstrip("#＃") for w in v[0].split()]
        rows = [r for r in bot.store.all("SELECT * FROM shelf ORDER BY message_id DESC") if all(w.lower() in f"{r['text']} {r['tags']}".lower() for w in words)]
        if not rows:
            raise Refuse("見つかりませんでした。言葉を短くすると、見つかりやすくなります。")
        lines = [f"・{cut(re.sub(r'https?://\S+|\s+', ' ', r['text']).strip() or 'リンク', 70)}　[開く](<{jump(bot, 'shelf', r['message_id'])}>)" for r in rows[:12]]
        await say(i, cut(f"**{len(rows)}件**\n" + "\n".join(lines), 1900))
    await i.response.send_modal(Modal("参考資料を探す", [field("言葉かタグ（空なら新しい順）", required=False, limit=100, hint="例: 水 絵")], done))


# ---- 掲示板 ----
@on("project_new")
async def project_new(bot, i, _a, _b):
    from .bot import ask_project
    if not bot.is_admin(i.user):
        raise Refuse("企画を作れるのは管理者だけです。やりたいことがあれば、#アイデア箱 に書いてください。")
    await ask_project(bot, i)


@on("login")
async def login(bot, i, _a, _b):
    need_common(bot, i)

    async def done(i, v):
        await say(i, bot.set_login(i.user, v[0]))
    await i.response.send_modal(Modal("GitHubの名前を登録", [field("GitHubのユーザー名", bot.store.login_of(i.user.id) or "", limit=80)], done))


@on("ad_new")
async def ad_new(bot, i, _a, _b):
    need_common(bot, i)

    async def done(i, v):
        until = when.parse_day(v[1])
        if until < when.today():
            raise Refuse("締め切りが、もう過ぎています。")
        await i.response.defer(ephemeral=True)
        channel = desk.channel_of(bot, 0, "board")
        message = await channel.send(f"🙋 **手伝いの募集**（{i.user.mention}）\n{v[0].strip()}\n締め切り: {when.show_day(until)}", allowed_mentions=QUIET)
        await message.edit(view=buttons(Act("ad_help", 0, message.id, "手伝う", GREEN), Act("ad_end", 0, message.id, "締め切る")))
        bot.store.insert("ads", message_id=message.id, user_id=i.user.id, text=cut(v[0].strip(), 1000), until=until.isoformat())
        await desk.put(bot, 0, "board", move=True)
        await say(i, "募集を出しました。")
    await i.response.send_modal(Modal("手伝いを募集する（メンバー全員に見えます）", [
        field("手伝ってほしいこと", long=True, limit=800, hint="例: 魔法陣のゲームの効果音を3つ。1つ1秒くらい"), field("いつまで募集するか", limit=20, hint="例: 1/20")], done))


@on("ad_help")
async def ad_help(bot, i, _, message_id):
    need_common(bot, i)
    row = bot.store.one("SELECT * FROM ads WHERE message_id=?", message_id)
    if not row or row["done"]:
        raise Refuse("この募集は終わっています。")
    if row["user_id"] == i.user.id:
        raise Refuse("自分の募集です。")
    if not bot.store.once(0, f"help:{message_id}:{i.user.id}"):
        raise Refuse("もう手を挙げています。スレッドで話してください。")
    await i.response.defer(ephemeral=True)
    if row["thread_id"]:
        thread = await tracker.open_channel(bot, row["thread_id"])
    else:
        thread = await i.message.create_thread(name=cut(row["text"].splitlines()[0], 80), auto_archive_duration=10080)
        bot.store.update("ads", {"message_id": message_id}, thread_id=thread.id)
    await thread.send(f"<@{row['user_id']}> {i.user.mention} さんが手伝えるそうです。くわしいことは、ここで話してください。", allowed_mentions=PING)
    await say(i, f"伝えました → <#{thread.id}>")


@on("ad_end")
async def ad_end(bot, i, _, message_id):
    row = bot.store.one("SELECT * FROM ads WHERE message_id=?", message_id)
    if not row or row["done"]:
        raise Refuse("この募集は終わっています。")
    if row["user_id"] != i.user.id and not bot.is_admin(i.user):
        raise Refuse("締め切れるのは、出した人か管理者だけです。")
    await i.response.defer()
    await close_ad(bot, row)


async def close_ad(bot, row) -> None:
    bot.store.update("ads", {"message_id": row["message_id"]}, done=1)
    if channel := desk.channel_of(bot, 0, "board"):
        try:
            await channel.get_partial_message(row["message_id"]).edit(content=cut(f"☑️ 募集は終わりました（<@{row['user_id']}>）\n~~{row['text']}~~", 1900), view=None, allowed_mentions=QUIET)
        except discord.NotFound:
            pass


@on("dl_new")
async def dl_new(bot, i, _a, _b):
    need_common(bot, i)

    async def done(i, v):
        day = when.parse_day(v[1])
        if day < when.today():
            raise Refuse("その日は、もう過ぎています。")
        await i.response.defer(ephemeral=True)
        bot.store.insert("deadlines", name=v[0].strip(), day=day.isoformat(), note=v[2].strip(), user_id=i.user.id)
        await desk.put(bot, 0, "board")
        await say(i, "足しました。7日前と前日に知らせます。")
    await i.response.send_modal(Modal("締め切りを足す", [field("名前", limit=80, hint="例: ゲームコンテストの応募"), field("日付", limit=20, hint="例: 2/28"),
                                                field("メモやリンク", required=False, limit=200)], done))


@on("dl_end")
async def dl_end(bot, i, _a, _b):
    need_common(bot, i)
    rows = bot.store.all("SELECT * FROM deadlines" + ("" if bot.is_admin(i.user) else " WHERE user_id=?") + " ORDER BY day", *([] if bot.is_admin(i.user) else [i.user.id]))
    if not rows:
        raise Refuse("片付けられる締め切りはありません（自分が足したものだけ片付けられます）。")

    async def done(i, value):
        await i.response.defer(ephemeral=True)
        bot.store.run("DELETE FROM deadlines WHERE id=?", int(value))
        await desk.put(bot, 0, "board")
        await say(i, "片付けました。")
    await say(i, "どれを片付けますか？", view=pick_one("締め切り", {r["id"]: f"{r['day']} {r['name']}" for r in rows}, done))


# ---- 休み ----
def projects_of(bot, user_id) -> list:
    return bot.store.all("SELECT p.* FROM projects p JOIN members m USING(category_id) WHERE m.user_id=? AND p.archived=0 ORDER BY p.name", user_id)


@on("away")
async def away(bot, i, _a, _b):
    need_common(bot, i)
    if tracker.is_away(bot.store, i.user.id):
        async def back(i):
            await i.response.edit_message(content="おかえりなさい。通知と催促を元に戻しました。", view=None)
            await end_away(bot, i.user.id)
            await desk.put(bot, 0, "board")
        return await say(i, "今は「お休み中」になっています。", view=SafeView().button("休みを終える", back, GREEN))

    async def done(i, v):
        until = when.parse_day(v[0])
        if until < when.today() or (until - when.today()).days > 180:
            raise Refuse("今日から180日以内の日付にしてください。")
        await i.response.defer(ephemeral=True)
        await start_away(bot, i.user, until.isoformat(), v[1].strip())
        mine = working(bot, i.user.id)
        text = "お休みにしました。その間は催促を止め、会議は「出られない」にします。"
        if not mine:
            return await say(i, text)

        async def let_go(i, values):
            await i.response.defer(ephemeral=True)
            for x in values:
                row = next(r for r in mine if str(r["rowid"]) == x)
                fresh = bot.store.issue(row["category_id"], row["number"])
                if fresh["assignee_id"] == i.user.id:
                    await tracker.release(bot, fresh, f"↩️ {i.user.display_name} さんがお休みのため、引き継ぐ人を募集します。")
            await say(i, "募集中に戻しました。")
        await say(i, text + "\nほかの人に任せたい作業があれば選んでください。選ばなければ、担当のままです。",
                  view=pick_one("任せたい作業", {r["rowid"]: f"#{r['number']} {r['title']}" for r in mine}, let_go, many=True))
    await i.response.send_modal(Modal("休みを知らせる", [field("いつまで", limit=20, hint="例: 1/5"), field("ひとこと（なくてもよい）", required=False, limit=100, hint="例: 返事は遅くなります")], done))


def working(bot, user_id) -> list:
    return bot.store.all("SELECT rowid, * FROM issues WHERE assignee_id=? AND state='open' AND status<>'確認待ち' AND category_id IN "
                         "(SELECT category_id FROM projects WHERE archived=0) ORDER BY number", user_id)


async def start_away(bot, user, until: str, note: str) -> None:
    store = bot.store
    store.run("REPLACE INTO away VALUES(?,?,?,?)", user.id, user.display_name, until, note)
    for p in projects_of(bot, user.id):
        text = f"🌴 {user.display_name} さんは {when.show_day(until).split('　')[0]} までお休みです。" + (f"「{discord.utils.escape_markdown(note)}」" if note else "")
        if p["lead_id"] == user.id and p["deputy_id"] and p["deputy_id"] != user.id:
            text += f"\nその間の判断は、代理の <@{p['deputy_id']}> さんにお願いします。"
        await tracker.feed(bot, p["category_id"], text, ping=True)
    for r in store.all("SELECT * FROM rooms WHERE kind='meet' AND status='open'"):
        if when.day_of(r["at"]).isoformat() <= until and store.one("SELECT 1 FROM members WHERE category_id=? AND user_id=?", r["category_id"], user.id):
            store.run("REPLACE INTO rsvps VALUES(?,?,?)", r["thread_id"], user.id, "出られない")
            await rooms.refresh(bot, r["thread_id"])
    await desk.put(bot, 0, "board")


async def end_away(bot, user_id) -> None:
    bot.store.run("DELETE FROM away WHERE user_id=?", user_id)
    # 戻ってすぐに催促しないよう、ここから数え直す
    bot.store.run("UPDATE issues SET active_at=?, nudged_at=NULL WHERE assignee_id=? AND state='open'", now(), user_id)


# ---- 自分の予定 ----
@on("mine")
async def mine(bot, i, _a, _b):
    store, u, embed = bot.store, i.user.id, discord.Embed(title="📅 自分の予定")
    projects = [p for p in projects_of(bot, u) if bot.is_member(i.user, p)]   # 抜けた企画のものは出さない
    days = {}

    def put(title, lines):
        if lines:
            embed.add_field(name=title, value=tracker.fit(lines, 900), inline=False)
    todos = []
    for p in projects:
        c = p["category_id"]
        for r in tracker.releases(store, c):
            days[c, r["name"]] = r["day"]
        issues = store.all("SELECT * FROM issues WHERE category_id=? AND assignee_id=? AND state='open' ORDER BY number", c, u)
        checks = store.all("SELECT * FROM issues WHERE category_id=? AND status='確認待ち' AND (reporter_id=? OR checker_id=?) AND COALESCE(assignee_id,0)<>? ORDER BY number", c, u, u, u)
        mine_ = rooms.todos(store, c, u)
        todos += mine_
        lines = [f"・{tracker.link(r, 40)}　{r['status']}" + (f"　🚩{when.show_day(days[c, r['release']])}" if days.get((c, r["release"])) else "") for r in issues]
        lines += [f"・👀 確認をお願いされています {tracker.link(r, 35)}" for r in checks]
        lines += [f"・📝 {rooms.todo_line(r)}" for r in mine_]
        for r in store.all("SELECT * FROM rooms WHERE category_id=? AND kind='meet' AND status='open' AND at>? ORDER BY at", c, now() - 3600):
            said = store.one("SELECT answer FROM rsvps WHERE thread_id=? AND user_id=?", r["thread_id"], u)
            lines.append(f"・📋 {when.show(r['at'])} <#{r['thread_id']}>　{said['answer'] if said else '出欠を答えていません'}")
        for r in store.all("SELECT * FROM polls WHERE category_id=? AND done=0 AND id NOT IN (SELECT poll_id FROM votes WHERE user_id=?)", c, u):
            lines.append(f"・🗳️ 投票していません: [{cut(r['question'].replace('[', '［').replace(']', '］'), 40)}](https://discord.com/channels/{bot.guild_id}/{r['channel_id']}/{r['message_id']})")
        if len(embed.fields) < 5:
            put(p["name"], lines)
    put("⏳ 応募や展示会の締め切り", [f"・{when.show_day(r['day'])}　{r['name']}" for r in store.all("SELECT * FROM deadlines WHERE day>=? ORDER BY day LIMIT 5", when.today().isoformat())])
    if not embed.fields:
        embed.description = "今のところ、予定はありません。"
    await i.response.send_message(embed=embed, ephemeral=True, **({"view": rooms.todo_menu(bot, todos)} if todos else {}))


# ---- 見回り ----
async def tick(bot) -> None:
    store, today = bot.store, when.today().isoformat()
    for a in store.all("SELECT * FROM away WHERE until<?", today):
        await end_away(bot, a["user_id"])
    for r in store.all("SELECT * FROM ads WHERE done=0 AND until<?", today):
        await close_ad(bot, r)
    board = desk.channel_of(bot, 0, "board")
    for r in store.all("SELECT * FROM deadlines WHERE day>=?", today):
        left = (when.date.fromisoformat(r["day"]) - when.today()).days
        step = 1 if left <= 1 else 7 if left <= 7 else 99
        if step < r["told"]:
            store.update("deadlines", {"id": r["id"]}, told=step)
            if board:
                await board.send(f"⏳ **{discord.utils.escape_markdown(r['name'])}** の締め切りは {when.show_day(r['day'])} です。{r['note']}", allowed_mentions=QUIET, silent=tracker.quiet(bot, 0))
    store.run("DELETE FROM deadlines WHERE day<?", today)
    if board and store.meta("board_day") != today:   # 「あと何日」を毎日直す
        store.meta("board_day", today)
        await desk.put(bot, 0, "board")
