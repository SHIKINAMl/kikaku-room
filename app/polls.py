"""投票と日程調整。票は途中で何度でも変えられる。"""
import json

import discord

from . import desk, tracker, when
from .store import now
from .text import cut
from .ui import BLUE, GREEN, QUIET, Act, Modal, Refuse, buttons, field, on, pick_one, say

DAY = 86400


def need(bot, i, poll_id, *, owner=False):
    row = bot.store.one("SELECT * FROM polls WHERE id=?", poll_id)
    if not row or row["done"]:
        raise Refuse("この投票は終わっています。")
    bot.need_member(i.user, row["category_id"])
    if owner and i.user.id != row["author_id"]:
        bot.need_lead(i.user, row["category_id"], "締め切れるのは、始めた人かまとめ役だけです。")
    return row


def label(row, option) -> str:
    return when.show(option) if row["kind"] == "dates" else option


def count(store, row) -> tuple[list[int], int]:
    """(選択肢ごとの票, 投票した人数)"""
    votes = [json.loads(v["picks"]) for v in store.all("SELECT picks FROM votes WHERE poll_id=?", row["id"])]
    return [sum(n in v for v in votes) for n in range(len(json.loads(row["options"])))], len(votes)


def embed(store, row, note: str = "") -> discord.Embed:
    options, (tally, people) = json.loads(row["options"]), count(store, row)
    top = max(tally, default=0)
    lines = [f"{'🏆' if row['done'] and top and n == top else '▫️'} **{discord.utils.escape_markdown(label(row, o))}**　{n}票　{'🟦' * min(n, 12)}" for o, n in zip(options, tally)]
    e = discord.Embed(title=("🗓️ " if row["kind"] == "dates" else "🗳️ ") + cut(row["question"], 200), description="\n".join(lines) + (f"\n\n{note}" if note else ""))
    e.set_footer(text=f"{people}人が投票" + ("・終了" if row["done"] else f"・{when.show(row['closes_at'])} に締め切り"))
    return e


async def start(bot, category_id, channel, author, kind: str, question: str, options: list, closes_at: int) -> None:
    poll_id = bot.store.insert("polls", category_id=category_id, channel_id=channel.id, kind=kind, question=question,
                               options=json.dumps(options, ensure_ascii=False), author_id=author.id, closes_at=closes_at)
    row = bot.store.one("SELECT * FROM polls WHERE id=?", poll_id)
    message = await channel.send(embed=embed(bot.store, row), view=buttons(
        Act("vote", poll_id, 0, "行ける日を選ぶ" if kind == "dates" else "投票する", GREEN), Act("poll_who", poll_id, 0, "だれが選んだか"),
        Act("poll_end", poll_id, 0, "締め切る")), allowed_mentions=QUIET)
    bot.store.update("polls", {"id": poll_id}, message_id=message.id)
    await desk.put(bot, category_id, "plan", move=channel.id == bot.store.project(category_id)["plan_ch"])


def days_of(text: str) -> int:
    if not text.strip().isdigit() or not 1 <= int(text) <= 30:
        raise Refuse("締め切りまでの日数は、1〜30の数字で書いてください。")
    return int(text)


def lines_of(text: str) -> list[str]:
    return list(dict.fromkeys(x.strip(" -・　") for x in text.splitlines() if x.strip(" -・　")))


@on("poll_new")
async def poll_new(bot, i, category_id, _):
    bot.need_member(i.user, category_id)

    async def done(i, v):
        options = [cut(x, 80) for x in lines_of(v[1])]
        if not 2 <= len(options) <= 10:
            raise Refuse("選択肢は、1行に1つずつ、2〜10個書いてください。")
        days = days_of(v[2])
        await i.response.defer(ephemeral=True)
        await start(bot, category_id, i.channel, i.user, "one", v[0].strip(), options, now() + days * DAY)
        await say(i, "投票を始めました。1位が決まると、決定事項に自動で残ります。")
    await i.response.send_modal(Modal("投票で決める", [field("決めたいこと", limit=200, hint="例: タイトル画面の色"),
                                                field("選択肢（1行に1つ）", long=True, limit=800, hint="青\n赤"), field("何日で締め切るか", "3", limit=2)], done))


@on("date_new")
async def date_new(bot, i, category_id, _):
    bot.need_member(i.user, category_id)

    async def done(i, v):
        options = sorted({when.parse(x) for x in lines_of(v[1])})
        if not 2 <= len(options) <= 15:
            raise Refuse("候補は、1行に1つずつ、2〜15個書いてください。")
        days = days_of(v[2])
        await i.response.defer(ephemeral=True)
        # 最初の候補より後に締め切っても意味がないので、その前に止める
        await start(bot, category_id, i.channel, i.user, "dates", v[0].strip(), options, max(min(now() + days * DAY, options[0] - 3600), now() + 60))
        await desk.put(bot, category_id, "meet", move=True)
        await say(i, "候補を出しました。全員が選んだら「締め切る」を押すと、会議を作れます。")
    await i.response.send_modal(Modal("日程を調整する", [field("何の集まりか", "定例会議", limit=80),
                                                field("候補の日時（1行に1つ）", long=True, limit=600, hint="1/10 21:00\n1/11 20:00"),
                                                field("何日で締め切るか", "3", limit=2)], done))


@on("vote")
async def vote(bot, i, poll_id, _):
    row = need(bot, i, poll_id)
    options, many = json.loads(row["options"]), row["kind"] == "dates"
    message_id = row["message_id"]

    async def save(i, picks):
        row = need(bot, i, poll_id)
        bot.store.run("REPLACE INTO votes VALUES(?,?,?)", poll_id, i.user.id, json.dumps(picks))
        await i.response.edit_message(content="受け付けました。締め切りまで、何度でも変えられます。", view=None)
        if channel := bot.get_channel(row["channel_id"]):
            await channel.get_partial_message(message_id).edit(embed=embed(bot.store, row))

    async def chosen(i, value):
        await save(i, [int(x) for x in (value if many else [value])])
    view = pick_one("行ける日時をすべて選ぶ" if many else "1つ選ぶ", {n: label(row, o) for n, o in enumerate(options)}, chosen, many)
    if many:
        view.button("どれも行けない", lambda i: save(i, []))
    await say(i, "選ぶと、その場で保存されます。", view=view)


@on("poll_who")
async def poll_who(bot, i, poll_id, _):
    row = bot.store.one("SELECT * FROM polls WHERE id=?", poll_id)
    if not row:
        raise Refuse("この投票の記録がありません。")
    bot.need_member(i.user, row["category_id"])
    votes = {v["user_id"]: json.loads(v["picks"]) for v in bot.store.all("SELECT * FROM votes WHERE poll_id=?", poll_id)}
    lines = [f"**{label(row, o)}**: " + ("、".join(f"<@{u}>" for u, p in votes.items() if n in p) or "—") for n, o in enumerate(json.loads(row["options"]))]
    waiting = [m["user_id"] for m in bot.store.all("SELECT user_id FROM members WHERE category_id=?", row["category_id"]) if m["user_id"] not in votes]
    await say(i, "\n".join(lines + (["まだの人: " + "、".join(f"<@{u}>" for u in waiting)] if waiting else [])), allowed_mentions=QUIET)


@on("poll_end")
async def poll_end(bot, i, poll_id, _):
    row = need(bot, i, poll_id, owner=True)
    await i.response.defer(ephemeral=True)
    await close(bot, row)
    await say(i, "締め切りました。")


async def close(bot, row) -> None:
    store, c = bot.store, row["category_id"]
    if not store.run("UPDATE polls SET done=1 WHERE id=? AND done=0", row["id"]).rowcount:
        return
    row = store.one("SELECT * FROM polls WHERE id=?", row["id"])
    channel = await tracker.open_channel(bot, row["channel_id"])
    if not channel:   # スレッドごと消された
        return
    options, (tally, people) = json.loads(row["options"]), count(store, row)
    top = max(tally, default=0)
    best = [n for n, t in enumerate(tally) if top and t == top]
    note, items = "", []
    if not best:
        note = "票が入りませんでした。"
    elif row["kind"] == "dates":
        order = [n for n in sorted(range(len(options)), key=lambda n: (-tally[n], options[n])) if tally[n] and options[n] > now()][:4]
        note = "いちばん多い日時を選ぶと、会議のスレッドができます。" if order else "候補の日時が、すべて過ぎています。"
        items = [Act("poll_pick", row["id"], n, f"{when.show(options[n])} で決める", GREEN if n == order[0] else discord.ButtonStyle.secondary) for n in order]
    elif len(best) == 1:
        note = "📌 決定事項に残しました。"
        await desk.record(bot, c, f"{row['question']}：{options[best[0]]}", f"投票 {top}/{people}票")
    else:
        note = "同じ票数です。まとめ役が選んでください。"
        items = [Act("poll_pick", row["id"], n, f"「{cut(options[n], 40)}」にする", BLUE) for n in best]
    await channel.get_partial_message(row["message_id"]).edit(embed=embed(store, row, note), view=buttons(*items) if items else None)
    await desk.put(bot, c, "plan")
    # 元の投稿が流れていても気づけるように知らせる
    await channel.send(f"🗳️ 「{cut(row['question'], 100)}」の投票を締め切りました。" + ("" if len(best) != 1 else f"　**{discord.utils.escape_markdown(label(row, options[best[0]]))}** が{top}票で1位です。"),
                       allowed_mentions=QUIET)


@on("poll_pick")
async def poll_pick(bot, i, poll_id, n):
    from . import rooms
    row = bot.store.one("SELECT * FROM polls WHERE id=?", poll_id)
    if not row:
        raise Refuse("この投票の記録がありません。")
    c, option = row["category_id"], json.loads(row["options"])[n]
    if row["kind"] == "dates":
        bot.need_member(i.user, c)
        if i.user.id != row["author_id"]:
            bot.need_lead(i.user, c, "決められるのは、始めた人かまとめ役だけです。")
        if option < now():
            raise Refuse("この日時は、もう過ぎています。")
    else:
        bot.need_lead(i.user, c)
    if not bot.store.once(c, f"picked:{poll_id}"):
        raise Refuse("もう決まっています。")
    await i.response.defer()
    if row["kind"] == "dates":
        room = await rooms.create(bot, c, "meet", row["question"], option, i.user)
        for v in bot.store.all("SELECT * FROM votes WHERE poll_id=?", poll_id):   # 投票した人は、出欠も答えたことにする
            bot.store.run("REPLACE INTO rsvps VALUES(?,?,?)", room["thread_id"], v["user_id"], "出る" if n in json.loads(v["picks"]) else "出られない")
        await rooms.refresh(bot, room["thread_id"])
        note = f"✅ {when.show(option)} に決まりました → <#{room['thread_id']}>"
    else:
        await desk.record(bot, c, f"{row['question']}：{option}", f"投票が同数だったため {i.user.display_name}")
        note = f"📌 「{option}」に決まりました（{i.user.display_name}）。決定事項に残しました。"
    await i.edit_original_response(embed=embed(bot.store, row, note), view=None)


async def tick(bot, category_id) -> None:
    for row in bot.store.all("SELECT * FROM polls WHERE category_id=? AND done=0 AND closes_at<?", category_id, now()):
        await close(bot, row)
