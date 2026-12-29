"""使うボタンを、いつも見えるところに1つだけ残す。終わったもののボタンは外す。

スレッド: 今の状態に合ったボタンを1つの投稿にまとめ、会話が進んだら一番下に出し直す。
#進捗: 同じIssueやPRのボタンは最新の投稿だけに残し、閉じたら外す。
"""
import hashlib
import logging

import discord

from . import rooms, topics, tracker
from .store import now
from .text import areas_of, cut
from .ui import BLUE, GREEN, QUIET, RED, Act, buttons

log = logging.getLogger(__name__)
SETTLED = 180    # 会話が止まってから、一番下に出し直すまで（秒）
BURST = 12       # 話が続いていても、これだけ投稿が重なったら出し直す
ISSUE_ACTS = {"claim", "area", "checker", "release", "rel_mark", "issue_open", "keep", "fixed", "not_fixed", "issue_reopen"}
PR_ACTS = {"pr_open", "explain", "pr_merge", "pr_close"}
TOPIC_ACTS = {"topic_issue", "ask_ai", "poll_new", "thread_meet", "asset_order", "asset_info", "asset_adopt", "asset_fix", "asset_done"}


# ---- スレッド ----
def content(bot, thread_id: int):
    """(文, ボタン)。もう押すものがなければ None。"""
    store = bot.store
    topic = store.one("SELECT * FROM topics WHERE thread_id=?", thread_id)
    found = store.all("SELECT * FROM issues WHERE thread_id=? ORDER BY number", thread_id)
    left = [r for r in found if r["status"] != tracker.DONE]
    kind, c = topic["kind"] if topic else "", (topic or (found[0] if found else {"category_id": 0}))["category_id"]
    asset = store.one("SELECT * FROM assets WHERE thread_id=?", thread_id) if kind == "asset" else None
    text, items = "", []
    if len(left) == 1:
        text, items = one_issue(bot, left[0])
    elif left:
        text = "**このスレッドのIssue**\n" + tracker.fit([f"・{tracker.link(r, 45)}　{r['status']}" + ("" if r["status"] == tracker.OPEN else f"　{tracker.owner(store, r)}") for r in left], 1300)
        for r in [r for r in left if r["status"] == tracker.CHECK][:2]:   # 確認を頼まれているものは、ここから答えられる
            items += [Act("fixed", c, r["number"], f"#{r['number']} できている", GREEN), Act("not_fixed", c, r["number"], f"#{r['number']} まだ", RED)]
        items += [Act("issue_pick", c, 0, "作業を選んで担当する", BLUE), Act("issues", c, 0, "Issueを見る・直す")]
    elif topic and not found and not (asset and asset["status"] == "取り込み済み"):
        text = "作ってほしいときは［依頼にする］、できたらファイルを投稿してください。" if asset else \
            "話がまとまったら［Issueにする］を押してください。" + (f"{bot.user.mention} と呼ぶと、Claudeも参加します。" if bot.cfg.ai else "")
        items = topics.actions(bot, c, thread_id, kind)
    if asset and asset["status"] != "取り込み済み":
        last = store.one("SELECT * FROM asset_versions WHERE thread_id=? ORDER BY no DESC", thread_id)
        if asset["status"] == "確認待ち" and last:
            text += f"\n🎨 第{last['no']}版の確認をお願いします。"
            items = [Act("asset_adopt", c, last["id"], "採用する", GREEN), Act("asset_fix", c, last["id"], "直してほしい"), *items]
        elif asset["status"] == "手で取り込み":
            text += "\n📦 開発の人が、手で取り込む素材です。"
            items = [Act("asset_done", c, thread_id, "取り込んだ", GREEN), *items]
        if left:
            items.append(Act("asset_info", c, thread_id, "素材の情報を書く"))
    if items and (polls := open_polls(bot, c, thread_id)):
        text += "\n" + "\n".join(polls)
    return (cut(text.strip(), 1900), items[:20]) if items else None


def one_issue(bot, r):
    c, n, store = r["category_id"], r["number"], bot.store
    text = f"**{tracker.link(r)}**\n{r['status']}・担当: {tracker.owner(store, r)}" + (f"・{tracker.plain(r['release'])}向け" if r["release"] else "")
    if areas := areas_of(r["areas"]):
        text += f"\n触る場所: {cut('、'.join(areas), 300)}"
    if r["status"] == tracker.CHECK:
        items = [Act("fixed", c, n, "直った・できている", GREEN), Act("not_fixed", c, n, "まだ", RED)]
        text += "\n**できているか、確認をお願いします。**"
    elif r["assignee_id"] or r["assignee_login"]:
        items = [Act("keep", c, n, "続ける", GREEN)] if r["nudged_at"] else []
        items += [Act("release", c, n, "手放す"), Act("checker", c, n, "確認役になる")]
    else:
        items = [Act("claim", c, n, "自分がやる", GREEN)]
    prs = store.all("SELECT * FROM prs WHERE category_id=? AND issue=? AND state IN ('open','draft') ORDER BY number LIMIT 3", c, n)
    return text, [*items, *(Act("pr_open", c, x["number"], f"PR #{x['number']} を見る", BLUE) for x in prs), Act("area", c, n, "触る場所を変える"), Act("issue_open", c, n, "見る・直す")]


def open_polls(bot, category_id, channel_id=None) -> list[str]:
    rows = bot.store.all("SELECT * FROM polls WHERE category_id=? AND done=0" + (" AND channel_id=?" if channel_id else "") + " ORDER BY closes_at LIMIT 5", category_id, *([channel_id] if channel_id else []))
    return [f"🗳️ 投票の受付中: [{cut(r['question'].replace('[', '［').replace(']', '］'), 50)}](https://discord.com/channels/{bot.guild_id}/{r['channel_id']}/{r['message_id']})" for r in rows if r["message_id"]]


async def refresh(bot, thread_id: int, move: bool = False) -> None:
    """スレッドのボタンを今の状態に合わせる。move なら一番下に出し直す。"""
    async with bot.locks[thread_id, "stick"]:
        room, store = rooms.get(bot.store, thread_id), bot.store
        thread = await tracker.open_channel(bot, thread_id) if move else bot.get_channel(thread_id)
        if not thread or getattr(thread, "archived", False):   # 閉じたスレッドを、こちらの都合で開かない
            return
        if room and room["status"] == "open":
            if move and thread.last_message_id != room["card_id"]:
                await rooms.move_card(bot, thread, room)
            bot.flow.pop(thread_id, None)
            return
        row, data = store.one("SELECT * FROM sticks WHERE thread_id=?", thread_id), content(bot, thread_id)
        old = thread.get_partial_message(row["message_id"]) if row else None
        if not data:
            if old:
                await remove(old)
                store.run("DELETE FROM sticks WHERE thread_id=?", thread_id)
            return
        text, items = data
        sig = hashlib.sha256("|".join([text, *(f"{x.act}:{x.a}:{x.b}:{x.item.label}" for x in items)]).encode()).hexdigest()
        kw = {"content": text, "view": buttons(*items), "allowed_mentions": QUIET}
        if old and (not move or thread.last_message_id == old.id):
            if row["sig"] == sig:
                return
            try:
                await old.edit(**kw)
                store.run("UPDATE sticks SET sig=? WHERE thread_id=?", sig, thread_id)
                return
            except discord.NotFound:
                old = None
        message = await thread.send(**kw, silent=True, suppress_embeds=True)
        found = store.one("SELECT category_id FROM topics WHERE thread_id=? UNION SELECT category_id FROM issues WHERE thread_id=?", thread_id, thread_id)
        store.run("REPLACE INTO sticks VALUES(?,?,?,?)", thread_id, found["category_id"], message.id, sig)
        bot.flow.pop(thread_id, None)
        if old:
            await remove(old)


async def remove(message) -> None:
    try:
        await message.delete()
    except discord.NotFound:
        pass


async def spoke(bot, category_id, channel, plan: bool = False) -> None:
    """投稿があったとき。話が続いて流れたら、待たずに出し直す。"""
    bot.flow[channel.id] = bot.flow.get(channel.id, 0) + 1
    if bot.flow[channel.id] >= BURST:
        bot.flow.pop(channel.id)
        if plan:
            from . import desk
            await desk.put(bot, category_id, "plan", move=True)
        else:
            await refresh(bot, channel.id, move=True)


# ---- #進捗 など、スレッドではない場所 ----
def acts_of(message) -> list[tuple[str, int, int]]:
    """投稿に付いている、このボットのボタン。(処理, 番号, 番号)"""
    found = []
    for row in getattr(message, "components", None) or []:
        for x in getattr(row, "children", [row]):
            part = (getattr(x, "custom_id", None) or "").split(":")
            if len(part) == 4 and part[0] == "kr" and part[2].isdigit() and part[3].isdigit():
                found.append((part[1], int(part[2]), int(part[3])))
    return found


async def strip(bot, row) -> None:
    bot.store.run("DELETE FROM cards WHERE message_id=?", row["message_id"])
    channel = bot.get_channel(row["channel_id"])
    if channel and not getattr(channel, "archived", False):
        try:
            await channel.get_partial_message(row["message_id"]).edit(view=None)
        except discord.HTTPException as e:
            log.info("ボタンを外せません: %s", e)


async def remember(bot, category_id, message, view) -> None:
    """ボタン付きのお知らせを覚える。同じIssueやPRの、前のボタンは外す。"""
    item = next((x for x in view.children if isinstance(x, Act) and x.act in ISSUE_ACTS | PR_ACTS), None)
    if item:
        kind = "issue" if item.act in ISSUE_ACTS else "pr"
        for old in bot.store.all("SELECT * FROM cards WHERE category_id=? AND kind=? AND number=?", category_id, kind, item.b):
            await strip(bot, old)
        bot.store.run("INSERT OR IGNORE INTO cards VALUES(?,?,?,?,?)", message.id, category_id, kind, item.b, message.channel.id)


async def tidy(bot, category_id) -> None:
    """終わったIssueとPRのボタンを外し、スレッドのボタンを今の状態に合わせる。"""
    store = bot.store
    for row in store.all("SELECT * FROM cards WHERE category_id=?", category_id):
        if row["kind"] == "issue":
            now_ = store.issue(category_id, row["number"])
            over = not now_ or now_["status"] == tracker.DONE
        elif row["kind"] == "pr":
            now_ = store.one("SELECT state FROM prs WHERE category_id=? AND number=?", category_id, row["number"])
            over = not now_ or now_["state"] not in ("open", "draft")
        else:   # 素材の「提出する」
            now_ = store.one("SELECT status FROM assets WHERE thread_id=?", row["number"])
            over = not now_ or now_["status"] in ("取り込み待ち", "取り込み済み", "手で取り込み")
        if over:
            await strip(bot, row)
    for row in store.all("SELECT thread_id FROM sticks WHERE category_id=?", category_id):
        await refresh(bot, row["thread_id"])


async def sweep(bot, category_id) -> None:
    """この仕組みができる前に出したボタンを片付ける。企画ごとに1回だけ。"""
    store, p = bot.store, bot.store.project(category_id)
    if store.meta(f"swept:{category_id}"):
        return
    store.meta(f"swept:{category_id}", now())
    keep = {r["message_id"] for r in store.all("SELECT message_id FROM sticks")} | {r["message_id"] for r in store.all("SELECT message_id FROM cards")}
    count = 0
    if progress := bot.get_channel(p["progress_ch"] or 0):
        seen = set()
        async for m in progress.history(limit=300, oldest_first=False):
            hit = next(((a, n) for a, _, n in acts_of(m) if a in ISSUE_ACTS | PR_ACTS), None)
            if not hit or m.author.id != bot.user.id or m.id in keep:
                continue
            kind = "issue" if hit[0] in ISSUE_ACTS else "pr"
            if (kind, hit[1]) in seen or store.one("SELECT 1 FROM cards WHERE category_id=? AND kind=? AND number=?", category_id, kind, hit[1]):
                await strip(bot, {"message_id": m.id, "channel_id": progress.id})
                count += 1
            else:   # いちばん新しいものだけ残す。閉じていれば、次の片付けで外れる
                store.run("INSERT OR IGNORE INTO cards VALUES(?,?,?,?,?)", m.id, category_id, kind, hit[1], progress.id)
            seen.add((kind, hit[1]))
    for t in store.all("SELECT thread_id FROM topics WHERE category_id=? UNION SELECT thread_id FROM rooms WHERE category_id=?", category_id, category_id):
        thread = bot.get_channel(t["thread_id"])
        if not thread or getattr(thread, "archived", False):
            continue
        async for m in thread.history(limit=200, oldest_first=False):
            if m.author.id == bot.user.id and m.id not in keep and any(a in ISSUE_ACTS | PR_ACTS | TOPIC_ACTS for a, _, _ in acts_of(m)) \
                    and not store.one("SELECT 1 FROM rooms WHERE card_id=?", m.id):
                await strip(bot, {"message_id": m.id, "channel_id": thread.id})
                count += 1
    log.info("古いボタンを%s件片付けました（%s）", count, p["name"])


async def tick(bot, category_id) -> None:
    store = bot.store
    await sweep(bot, category_id)
    await tidy(bot, category_id)
    ids = store.all("SELECT thread_id FROM topics WHERE category_id=? UNION SELECT thread_id FROM issues WHERE category_id=? AND thread_id IS NOT NULL AND status<>'完了' "
                    "UNION SELECT thread_id FROM rooms WHERE category_id=? AND status='open'", category_id, category_id, category_id)
    for t in ids:
        thread = bot.get_channel(t["thread_id"])
        last = thread.last_message_id if thread and not getattr(thread, "archived", False) else None
        if not last or discord.utils.snowflake_time(last).timestamp() > now() - SETTLED:
            continue
        row, room = store.one("SELECT message_id FROM sticks WHERE thread_id=?", thread.id), rooms.get(store, thread.id)
        if last != (room["card_id"] if room and room["status"] == "open" else row["message_id"] if row else None):
            await refresh(bot, thread.id, move=True)
