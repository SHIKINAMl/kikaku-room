"""Issueの担当、重なりの見張り、GitHubの状況の共有、結果の報告。判定にAIは使わない。"""
import hashlib
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone

import discord

from .github import GitHubError, branch_issue, epoch, linked_issue
from .roles import people
from .store import now
from .text import areas_of, cut, same_place
from .ui import GREEN, PING, QUIET, RED, Act, Modal, Refuse, buttons, field, on, say
from .workspace import DOCS_BRANCH, JST

log = logging.getLogger(__name__)
DAY = 86400
ASSET_BRANCH = "sozai/"
OPEN, WORKING, REVIEW, CHECK, DONE = "募集中", "対応中", "レビュー待ち", "確認待ち", "完了"
ACTIVE = (WORKING, REVIEW)
AREA_MARK = "触る場所:"
# 誰が作業しても一緒に変わるファイル。重なりの知らせからは外す
NOISE = re.compile(r"(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|uv\.lock|packages-lock\.json|.*\.meta)$", re.I)


def plain(text: str) -> str:
    """GitHubから来た文章で、Discordの誰かに通知が飛ばないようにする。"""
    return text.replace("<@", "<\u200b@")


def link(row, limit=60) -> str:
    title = cut(discord.utils.escape_markdown(plain(row["title"])).replace("[", "［").replace("]", "］"), limit)
    return f"[#{row['number']} {title}](<{row['url']}>)"


def owner(store, row) -> str:
    if row["assignee_id"]:
        return f"<@{row['assignee_id']}>"
    return f"{row['assignee_login']}（GitHub）" if row["assignee_login"] else "募集中"


def who(store, login) -> str:
    user = store.user_of(login)
    return f"<@{user}>" if user else (login or "不明")


def quiet(bot, category_id) -> bool:
    """今が静かな時間か。"""
    start, end = (int(bot.settings.number(category_id, k)) for k in ("quiet_from", "quiet_to"))
    hour = datetime.now(JST).hour
    return start <= hour < end if start <= end else hour >= start or hour < end


def is_away(store, user_id) -> bool:
    return bool(user_id) and store.one("SELECT 1 FROM away WHERE user_id=? AND until>=?", user_id, str(datetime.now(JST).date())) is not None


async def post(bot, category_id, channel, text: str, view, ping: bool):
    """静かな時間は、音を鳴らさずに出す。本人への連絡は、朝にもう一度まとめて知らせる。"""
    night = quiet(bot, category_id)
    message = await channel.send(text[:2000], allowed_mentions=PING if ping else QUIET, suppress_embeds=True, silent=night, **({"view": view} if view else {}))
    if night and ping:
        line = cut(re.sub(r"<@!?\d+>|\*\*|\s+", " ", text.split("\n")[0]).strip(), 100)
        for user in dict.fromkeys(re.findall(r"<@(\d+)>", text[:2000])):
            bot.store.insert("night", category_id=category_id, user_id=int(user), url=message.jump_url, text=line)
    return message


async def feed(bot, category_id, text: str, view=None, ping=False) -> None:
    channel = bot.get_channel(bot.store.project(category_id)["progress_ch"] or 0)
    if channel:
        message = await post(bot, category_id, channel, text, view, ping)
        if view:
            from . import stick   # 互いに使うため、ここで読み込む
            await stick.remember(bot, category_id, message, view)


async def thread_of(bot, row):
    return await open_channel(bot, row["thread_id"]) if row and row["thread_id"] else None


async def open_channel(bot, channel_id):
    """閉じたスレッドは開き直して返す。消されていれば None。"""
    try:
        thread = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        if getattr(thread, "archived", False):
            await thread.edit(archived=False)
        return thread
    except discord.NotFound:
        return None


async def tell(bot, row, text: str, view=None, ping=False) -> None:
    """元の話し合いのスレッドへ。なければ #進捗 へ。スレッドでは、ボタンは一番下の1つにまとめる。"""
    if thread := await thread_of(bot, row):
        from . import stick   # 互いに使うため、ここで読み込む
        await post(bot, row["category_id"], thread, text, None, ping)
        await stick.refresh(bot, thread.id, move=True)
    else:
        await feed(bot, row["category_id"], f"{link(row)}\n{text}", view, ping)


# ---- Issueの登録と担当 ----
def add_issue(store, category_id, data: dict, **values) -> None:
    logins = [a["login"] for a in data.get("assignees") or []]
    mark_bug(store, category_id, data)
    values = {"category_id": category_id, "number": data["number"], "title": data["title"], "url": data["html_url"],
              "state": data["state"], "active_at": now(), "release": (data.get("milestone") or {}).get("title"),
              "assignee_login": logins[0] if logins else None, "assignee_id": store.user_of(logins[0]) if logins else None,
              "status": DONE if data["state"] == "closed" else WORKING if logins else OPEN, **values}
    store.run(f"INSERT OR IGNORE INTO issues({', '.join(values)}) VALUES({', '.join('?' * len(values))})", *values.values())


def mark_bug(store, category_id, data: dict) -> None:
    """GitHubの bug ラベルを覚えておく。"""
    names = [x["name"] if isinstance(x, dict) else x for x in data.get("labels") or []]
    store.run("INSERT OR IGNORE INTO bugs VALUES(?,?)" if "bug" in names else "DELETE FROM bugs WHERE category_id=? AND number=?", category_id, data["number"])


async def card(bot, row, role: str = "") -> None:
    c, n = row["category_id"], row["number"]
    p = bot.store.project(c)
    names = next((v for k, v in people(p["sheet"]).items() if role and (k in role or role in k)), [])
    text = f"📌 **Issueになりました** {link(row)}"
    if names:
        text += f"\n担当の候補: {'、'.join(names)}（{role}）"
    view = buttons(Act("claim", c, n, "自分がやる", GREEN), Act("area", c, n, "触る場所を変える"),
                   Act("checker", c, n, "確認役になる"), Act("release", c, n, "手放す"), Act("issue_open", c, n, "見る・直す"))
    await tell(bot, row, text, view)
    if row["thread_id"]:
        await feed(bot, c, f"📌 新しいIssue {link(row)}　<#{row['thread_id']}>")


def need_issue(bot, i, category_id, number, *, open_only=True):
    bot.need_member(i.user, category_id)
    row = bot.store.issue(category_id, number)
    if not row:
        raise Refuse("このIssueの記録がありません。")
    if open_only and row["state"] != "open":
        raise Refuse("このIssueはもう閉じています。")
    return row


def can_claim(bot, row, user) -> None:
    if row["assignee_id"] == user.id:
        raise Refuse("もう担当になっています。")
    if row["assignee_id"] or row["assignee_login"]:
        raise Refuse(f"対応中です：{owner(bot.store, row)}　手伝いたいときは、スレッドで声をかけてください。")
    limit = int(bot.settings.number(row["category_id"], "wip"))
    mine = bot.store.all(f"SELECT * FROM issues WHERE category_id=? AND assignee_id=? AND status IN {ACTIVE}", row["category_id"], user.id)
    if len(mine) >= limit:
        raise Refuse(f"同時に担当できるのは{limit}件までです。今の担当: {'、'.join(link(r, 30) for r in mine)}")


def overlaps(store, row) -> list[tuple[str, str]]:
    """この作業と場所が重なる、ほかの人の作業。(相手, 場所) の一覧。"""
    c, mine, found = row["category_id"], areas_of(row["areas"]), []
    for other in store.all(f"SELECT * FROM issues WHERE category_id=? AND number<>? AND status IN {ACTIVE}", c, row["number"]):
        if other["assignee_id"] and other["assignee_id"] == row["assignee_id"]:
            continue
        hit = [a for a in mine if any(same_place(a, b) for b in areas_of(other["areas"]))]
        if hit:
            found.append((f"{owner(store, other)} {link(other, 40)}", "、".join(hit[:5])))
    for b in store.all("SELECT * FROM branches WHERE category_id=? AND ahead>0", c):
        if branch_issue(b["name"]) == row["number"] or b["author"] and store.user_of(b["author"]) == row["assignee_id"]:
            continue
        hit = [a for a in mine if any(same_place(a, f) for f in json.loads(b["files"]))]
        if hit:
            found.append((f"{who(store, b['author'])} のブランチ `{b['name']}`", "、".join(hit[:5])))
    for u in store.all("SELECT * FROM uses WHERE category_id=? AND user_id<>?", c, row["assignee_id"] or 0):
        if any(same_place(a, u["path"]) for a in mine):
            found.append((f"<@{u['user_id']}> が使用中", u["path"]))
    return found


async def warn_overlaps(bot, row) -> None:
    found = [x for x in overlaps(bot.store, row) if bot.store.once(row["category_id"], f"area:{row['number']}:{row['assignee_id']}:{x[0]}:{x[1]}")]
    if found:
        await tell(bot, row, f"⚠️ {owner(bot.store, row)} **ほかの作業と場所が重なっています。** 始める前に相談してください。\n"
                   + "\n".join(f"- {a}：{b}" for a, b in found[:8]), ping=True)


async def set_owner(bot, row, user_id, login, areas=None) -> None:
    status = row["status"] if row["status"] in (REVIEW, CHECK) else WORKING
    bot.store.set_issue(row["category_id"], row["number"], assignee_id=user_id, assignee_login=login, status=status,
                        active_at=now(), nudged_at=None, **({"areas": areas} if areas is not None else {}))


@on("claim")
async def claim(bot, i, category_id, number):
    row = need_issue(bot, i, category_id, number)
    can_claim(bot, row, i.user)

    async def done(i, v):
        await i.response.defer(ephemeral=True)
        p = bot.need_repo(category_id)
        async with bot.locks[category_id, "issue"]:
            row = bot.store.issue(category_id, number)
            can_claim(bot, row, i.user)
            # 直前にGitHub側で担当が付いていないかも確かめる
            fresh = await bot.github.issue(p["repo"], number)
            if fresh["state"] != "open":
                raise Refuse("このIssueはもう閉じています。")
            login = bot.store.login_of(i.user.id)
            others = [a["login"] for a in fresh["assignees"] if a["login"].lower() != (login or "").lower()]
            if others:
                raise Refuse(f"GitHubで {others[0]} さんが担当になっています。")
            areas = areas_of(v[0])
            await bot.github.comment(p["repo"], number, f"Discordで担当が決まりました{f'（@{login}）' if login else ''}。\n"
                                     f"{AREA_MARK} {', '.join(areas) or '未記入'}")
            note = ""
            if login:
                try:
                    await bot.github.edit_issue(p["repo"], number, assignees=[login])
                except GitHubError as e:
                    if e.status not in (403, 404, 422):
                        raise
                    note = "\nGitHubの担当者には設定できませんでした。リポジトリに招待されているか確認してください。"
            await set_owner(bot, row, i.user.id, login if not note else None, "\n".join(areas))
        row = bot.store.issue(category_id, number)
        await tell(bot, row, f"🙋 {i.user.display_name} さんが担当します。触る場所: {'、'.join(areas) or '未記入'}")
        await warn_overlaps(bot, row)
        await board(bot, category_id)
        hint = "" if login else "\n#掲示板 の「GitHubの名前を登録」で登録すると、GitHubの担当者にも自動で入ります。"
        await say(i, f"担当になりました。手元では `/start-task {number}` で始められます。{note}{hint}")
    await i.response.send_modal(Modal("担当になる", [field(
        "触る場所（、で区切る）", "、".join(areas_of(row["areas"])), required=False, limit=500, hint="例: Assets/Scripts/Player、タイトル画面")], done))


@on("release")
async def release_button(bot, i, category_id, number):
    row = need_issue(bot, i, category_id, number)
    if row["assignee_id"] != i.user.id:
        bot.need_lead(i.user, category_id, "手放せるのは、担当の人かまとめ役だけです。")
    if row["status"] == OPEN:
        raise Refuse("まだ誰も担当していません。")
    await i.response.defer(ephemeral=True)
    await release(bot, row, f"↩️ {i.user.display_name} さんが担当を外しました。引き継ぐ人を募集中です。")
    await say(i, "募集中に戻しました。途中のブランチがあれば、名前をスレッドに書いておいてください。")


async def release(bot, row, note: str) -> None:
    c, n = row["category_id"], row["number"]
    if row["assignee_login"]:
        await bot.github.edit_issue(bot.need_repo(c)["repo"], n, assignees=[])
    bot.store.set_issue(c, n, assignee_id=None, assignee_login=None, status=OPEN, nudged_at=None, active_at=now())
    await tell(bot, bot.store.issue(c, n), note, buttons(Act("claim", c, n, "自分がやる", GREEN)))
    await board(bot, c)


@on("keep")
async def keep(bot, i, category_id, number):
    row = need_issue(bot, i, category_id, number)
    if row["assignee_id"] != i.user.id:
        raise Refuse("担当の人だけが押せます。")
    await i.response.defer(ephemeral=True)
    bot.store.set_issue(category_id, number, active_at=now(), nudged_at=None)
    await tell(bot, bot.store.issue(category_id, number), f"▶️ {i.user.display_name} さんが続けます。")
    await clear(bot, i)
    await say(i, "分かりました。続けてください。")


@on("area")
async def area(bot, i, category_id, number):
    row = need_issue(bot, i, category_id, number)

    async def done(i, v):
        await i.response.defer(ephemeral=True)
        areas = areas_of(v[0])
        await bot.github.comment(bot.need_repo(category_id)["repo"], number, f"{AREA_MARK} {', '.join(areas) or '未記入'}")
        bot.store.set_issue(category_id, number, areas="\n".join(areas))
        row = bot.store.issue(category_id, number)
        if row["status"] in ACTIVE:
            await warn_overlaps(bot, row)
        await status_file(bot, category_id)
        await say(i, "変更しました。")
    await i.response.send_modal(Modal("触る場所", [field("触る場所（、で区切る）", "、".join(areas_of(row["areas"])), required=False, limit=500)], done))


@on("checker")
async def checker(bot, i, category_id, number):
    row = need_issue(bot, i, category_id, number)
    if row["assignee_id"] == i.user.id:
        raise Refuse("作った本人は見落としやすいので、確認は別の人にお願いします。")
    bot.store.set_issue(category_id, number, checker_id=i.user.id)
    await i.response.send_message(f"👀 {i.user.display_name} さんが確認役です。", allowed_mentions=QUIET)


# ---- 結果の確認 ----
@on("fixed")
async def fixed(bot, i, category_id, number):
    row = need_issue(bot, i, category_id, number, open_only=False)
    if row["status"] != CHECK:
        raise Refuse("もう確認済みです。")
    await i.response.defer(ephemeral=True)
    if row["state"] == "open":
        await bot.github.edit_issue(bot.need_repo(category_id)["repo"], number, state="closed", state_reason="completed")
    bot.store.set_issue(category_id, number, state="closed", status=DONE)
    await tell(bot, bot.store.issue(category_id, number), f"🎉 {i.user.display_name} さんが確認しました。{link(row, 40)} は完了です。")
    await clear(bot, i)
    await board(bot, category_id)
    await say(i, "完了にしました。")


@on("not_fixed")
async def not_fixed(bot, i, category_id, number):
    row = need_issue(bot, i, category_id, number, open_only=False)
    if row["status"] != CHECK:
        raise Refuse("もう確認済みです。")

    async def done(i, v):
        await i.response.defer(ephemeral=True)
        repo = bot.need_repo(category_id)["repo"]
        await bot.github.comment(repo, number, f"Discordでの確認: まだ解決していません。\n\n{v[0].strip()}")
        if row["state"] != "open":
            await bot.github.edit_issue(repo, number, state="open")
        bot.store.set_issue(category_id, number, state="open", active_at=now(), nudged_at=None,
                            status=WORKING if row["assignee_id"] or row["assignee_login"] else OPEN)
        await clear(bot, i)
        await tell(bot, bot.store.issue(category_id, number), f"🔁 {owner(bot.store, row)} **まだ直っていないようです**（{i.user.display_name}）\n{plain(v[0].strip())}", ping=True)
        await board(bot, category_id)
    await i.response.send_modal(Modal("まだ直っていない", [field("どうなりましたか？", long=True, limit=1000, hint="例: 2回目のジャンプでまだすり抜ける")], done))


async def clear(bot, i) -> None:
    """押し終わったボタンを外す。スレッドの一番下のものは、状態に合わせて書き直すので触らない。"""
    if i.message and not bot.store.one("SELECT 1 FROM sticks WHERE message_id=?", i.message.id):
        try:
            await i.message.edit(view=None)
        except discord.HTTPException:
            pass


@on("explain")
async def explain(bot, i, category_id, number):
    bot.need_member(i.user, category_id)
    p = bot.need_repo(category_id)
    await i.response.defer(thinking=True)
    pr = await bot.github.pull(p["repo"], number)
    diff = await bot.github.diff(p["repo"], number)
    text = await bot.ask(category_id, (
        "PRの内容を、プログラムに詳しくないメンバーにも分かる日本語で説明します。順番は、何が変わるか、見た目や動きへの影響、"
        "確認のしかた、気になる点。全体で400字以内。差分から読み取れないことは書かない。"),
        f"題名: {pr['title']}\n本文: {cut(pr.get('body') or '', 4000)}\n差分:\n{cut(diff, 60000)}", deep=True)
    await i.followup.send(cut(text, 1900), allowed_mentions=QUIET)


# ---- GitHubの見回り ----
async def poll(bot, category_id) -> None:
    p = bot.store.project(category_id)
    repo, started, first = p["repo"], now(), p["polled_at"] is None
    since = None if first else datetime.fromtimestamp(p["polled_at"] - 120, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # ボタンの操作と行き違わないように、取得から反映までまとめて行う
    async with bot.locks[category_id, "issue"]:
        issues = await bot.github.issues(repo, since)
        pulls = await bot.github.pulls(repo)
        comments = [] if first else await bot.github.comments(repo, since)
        merged = {linked_issue(d) for d in pulls if d["merged_at"]}
        for data in issues:
            if "pull_request" not in data:
                await on_issue(bot, category_id, data, quiet=first, by_pr=data["number"] in merged)
        for data in reversed(pulls):
            await on_pull(bot, p, data, quiet=first)
        for data in comments:
            await on_comment(bot, category_id, data)
    bot.store.set_project(category_id, polled_at=started)


async def on_issue(bot, c, data, quiet, by_pr=False) -> None:
    store, n = bot.store, data["number"]
    row = store.issue(c, n)
    if not row:
        add_issue(store, c, data)
        if not quiet and data["state"] == "open":
            row = store.issue(c, n)
            await feed(bot, c, f"📌 新しいIssue {link(row)}", buttons(Act("claim", c, n, "自分がやる", GREEN), Act("issue_open", c, n, "見る・直す")))
        return
    mark_bug(store, c, data)
    store.set_issue(c, n, title=data["title"], release=(data.get("milestone") or {}).get("title"))
    logins = [a["login"] for a in data["assignees"]]
    if row["assignee_login"] and not logins:
        store.set_issue(c, n, assignee_id=None, assignee_login=None, status=OPEN if row["status"] == WORKING else row["status"])
        await tell(bot, store.issue(c, n), "↩️ GitHubで担当が外れました。募集中です。", buttons(Act("claim", c, n, "自分がやる", GREEN)))
    elif logins and (row["assignee_login"] or "").lower() not in [x.lower() for x in logins]:
        user = store.user_of(logins[0])
        if row["assignee_id"] and row["assignee_id"] != user:
            await tell(bot, row, f"⚠️ {owner(store, row)} と {who(store, logins[0])} **の2人が担当になっています。** どちらが進めるか決めてください。"
                       "GitHubの担当者に合わせておきます。", ping=True)
        await set_owner(bot, row, user, logins[0])
        row = store.issue(c, n)
        await tell(bot, row, f"🙋 {owner(store, row)} さんが担当します。")
        await warn_overlaps(bot, row)
    row = store.issue(c, n)
    if data["state"] != row["state"]:
        if data["state"] == "closed":
            # PRのマージで閉じた場合は、on_pull が結果の確認を出す
            store.set_issue(c, n, state="closed", status=row["status"] if by_pr else DONE)
            if not by_pr:
                await tell(bot, row, "✅ GitHubでIssueが閉じられました。")
        else:
            store.set_issue(c, n, state="open", status=WORKING if row["assignee_id"] or row["assignee_login"] else OPEN, active_at=now())
            await tell(bot, row, "🔁 Issueがもう一度開かれました。")


async def on_comment(bot, c, data) -> None:
    """手元のスキルが書いた「触る場所: …」を取り込む。"""
    match = re.search(rf"^{AREA_MARK[:-1]}[:：](.*)$", data.get("body") or "", re.M)
    number = int(data["issue_url"].rsplit("/", 1)[-1])
    row = bot.store.issue(c, number)
    if not row or not match or not bot.store.once(c, f"comment:{data['id']}:{data['updated_at']}"):
        return
    areas = "\n".join(a for a in areas_of(match.group(1)) if a != "未記入")
    if areas and areas != row["areas"]:
        bot.store.set_issue(c, number, areas=areas, active_at=now())
        row = bot.store.issue(c, number)
        if row["status"] in ACTIVE:
            await warn_overlaps(bot, row)


async def on_pull(bot, p, data, quiet) -> None:
    from . import assets   # 互いに使うため、ここで読み込む
    store, c, n = bot.store, p["category_id"], data["number"]
    if data["head"]["ref"].startswith(DOCS_BRANCH):
        return
    state = "merged" if data["merged_at"] else data["state"] if data["state"] == "closed" else "draft" if data["draft"] else "open"
    old = store.one("SELECT * FROM prs WHERE category_id=? AND number=?", c, n)
    number, author = linked_issue(data), data["user"]["login"]
    ours = data["head"]["ref"].startswith(ASSET_BRANCH)   # ボットが出した素材の取り込み
    pr = {"category_id": c, "number": n, "title": data["title"], "url": data["html_url"], "state": state, "issue": number,
          "author": author, "branch": data["head"]["ref"], "head": data["head"]["sha"],
          "ci": old["ci"] if old and old["head"] == data["head"]["sha"] else None}
    store.run(f"REPLACE INTO prs({', '.join(pr)}) VALUES({', '.join('?' * len(pr))})", *pr.values())
    row = store.issue(c, number) if number else None
    if old and old["state"] == state or quiet and state not in ("open", "draft"):
        return
    if state == "merged" and ours:
        await assets.merged(bot, c, data["head"]["ref"])
    if state in ("open", "draft") and row and row["state"] == "open" and not ours:
        if row["assignee_login"] and row["assignee_login"].lower() != author.lower() or not row["assignee_login"] and row["assignee_id"] \
                and row["assignee_id"] != store.user_of(author):
            if not quiet and store.once(c, f"double:{n}"):
                await tell(bot, row, f"⚠️ {owner(store, row)} さんの担当に、{who(store, author)} さんが別のPRを出しています: {link(pr)}\n"
                           "同じ作業になっていないか確認してください。", ping=True)
        elif not row["assignee_id"] and not row["assignee_login"]:
            await set_owner(bot, row, store.user_of(author), author)
        store.set_issue(c, number, status=REVIEW if state == "open" else WORKING, active_at=now(), nudged_at=None)
    if quiet:
        return
    view = buttons(Act("pr_open", c, n, "見る・マージする", GREEN), Act("explain", c, n, "やさしく説明"))
    if state == "merged":
        await feed(bot, c, f"🟣 マージされました {link(pr)}（{who(store, author)}）", None)
        if row and row["status"] != DONE:
            await report_result(bot, row, pr, data.get("body") or "")
    elif state == "closed":
        await feed(bot, c, f"🔴 マージせずに閉じられました {link(pr)}")
        if row and row["state"] == "open":
            store.set_issue(c, number, status=WORKING if row["assignee_id"] or row["assignee_login"] else OPEN)
    else:
        label = {"open": "🟢 レビューをお願いします", "draft": "📝 作業中のPR"}[state]
        await feed(bot, c, f"{label} {link(pr)}（{who(store, author)}）" + (f"　{link(row, 30)}" if row else ""), view)
        if row:
            await tell(bot, row, f"{label} {link(pr)}", view)


async def report_result(bot, row, pr, body: str) -> None:
    c, n = row["category_id"], row["number"]
    bot.store.set_issue(c, n, status=CHECK, active_at=now(), nudged_at=None)
    body = plain(re.sub(r"<!--.*?-->", "", body, flags=re.S).strip())
    ask = " ".join(dict.fromkeys(f"<@{u}>" for u in (row["reporter_id"], row["checker_id"]) if u and u != row["assignee_id"]))
    await tell(bot, row, f"✨ {ask} **対応が入りました。確認をお願いします。** {link(pr)}\n\n{cut(body, 1200)}",
               buttons(Act("fixed", c, n, "直った・できている", GREEN), Act("not_fixed", c, n, "まだ", RED)), ping=True)


async def poll_ci(bot, category_id) -> None:
    p = bot.store.project(category_id)
    for pr in bot.store.all("SELECT * FROM prs WHERE category_id=? AND state IN ('open','draft')", category_id):
        if pr["ci"] in ("success", "failure"):
            continue
        ci = await bot.github.ci(p["repo"], pr["head"])
        bot.store.run("UPDATE prs SET ci=? WHERE category_id=? AND number=? AND head=?", ci, category_id, pr["number"], pr["head"])
        if ci == "failure":
            await feed(bot, category_id, f"❌ テストに失敗しています {link(pr)}（{who(bot.store, pr['author'])}）", ping=True)


async def poll_branches(bot, category_id) -> None:
    store, p = bot.store, bot.store.project(category_id)
    listed = {b["name"]: b["commit"]["sha"] for b in await bot.github.branches(p["repo"])}
    base_sha = listed.pop(p["base"], None)
    if not base_sha:
        return
    work = {n: s for n, s in listed.items() if not n.startswith(DOCS_BRANCH) and not n.startswith(("dependabot/", "gh-pages", ASSET_BRANCH))}
    for row in store.all("SELECT name FROM branches WHERE category_id=?", category_id):
        if row["name"] not in work:
            store.run("DELETE FROM branches WHERE category_id=? AND name=?", category_id, row["name"])
    for name, sha in list(work.items())[:40]:
        old = store.one("SELECT * FROM branches WHERE category_id=? AND name=?", category_id, name)
        if old and old["sha"] == sha and old["base_sha"] == base_sha:
            continue
        try:
            diff = await bot.github.compare(p["repo"], p["base"], name)
        except GitHubError as e:
            if e.status == 404:   # 見ている間に消えた
                continue
            raise
        commits = diff["commits"]
        author = ((commits[-1].get("author") or {}).get("login") or commits[-1]["commit"]["author"]["name"]) if commits else None
        at = epoch(commits[-1]["commit"]["committer"]["date"]) if commits else 0
        files = [f["filename"] for f in diff.get("files") or [] if not NOISE.search(f["filename"])]
        store.run("REPLACE INTO branches VALUES(?,?,?,?,?,?,?,?,?)", category_id, name, sha, base_sha, author,
                  diff["ahead_by"], diff["behind_by"], json.dumps(files, ensure_ascii=False), at)
        remember(store, category_id, commits)
        number = branch_issue(name)
        if number and (not old or old["sha"] != sha):
            store.run("UPDATE issues SET active_at=MAX(active_at, ?), nudged_at=NULL WHERE category_id=? AND number=?", at, category_id, number)
        if diff["ahead_by"] and diff["behind_by"] >= 20 and store.once(category_id, f"behind:{name}:{diff['behind_by'] // 20}"):
            await feed(bot, category_id, f"🌊 {who(store, author)} `{name}` が `{p['base']}` から{diff['behind_by']}件遅れています。早めに取り込むと競合が小さく済みます。", ping=True)
    await watch_files(bot, category_id)


async def watch_files(bot, category_id) -> None:
    """作業中のブランチ同士が、同じファイルを変えていないか。"""
    store = bot.store
    rows = store.all("SELECT * FROM branches WHERE category_id=? AND ahead>0 AND commit_at>? ORDER BY name", category_id, now() - 30 * DAY)
    for k, a in enumerate(rows):
        for use in store.all("SELECT * FROM uses WHERE category_id=?", category_id):
            if store.user_of(a["author"]) != use["user_id"] and any(same_place(use["path"], f) for f in json.loads(a["files"])) \
                    and store.once(category_id, f"use:{use['path']}:{use['user_id']}:{a['name']}"):
                await feed(bot, category_id, f"⚠️ <@{use['user_id']}> が使用中の `{use['path']}` を、{who(store, a['author'])} の `{a['name']}` も変えています。", ping=True)
        for b in rows[k + 1:]:
            if a["author"] == b["author"]:
                continue
            both = sorted(set(json.loads(a["files"])) & set(json.loads(b["files"])))
            new = [f for f in both if store.once(category_id, f"file:{a['name']}:{b['name']}:{f}")]
            if new:
                await feed(bot, category_id, f"⚠️ **同じファイルを変えています。** {who(store, a['author'])} `{a['name']}` と {who(store, b['author'])} `{b['name']}`\n"
                           + "\n".join(f"- `{f}`" for f in new[:8]) + (f"\nほか{len(new) - 8}個" if len(new) > 8 else "")
                           + "\n必ず競合するとは限りません。どちらを先に入れるか、声をかけ合ってください。", ping=True)


def remember(store, category_id, commits) -> None:
    for m in commits:
        store.run("INSERT OR IGNORE INTO commits VALUES(?,?,?,?,?)", category_id, m["sha"],
                  (m.get("author") or {}).get("login") or m["commit"]["author"]["name"],
                  cut(m["commit"]["message"].splitlines()[0] if m["commit"]["message"] else "", 100), epoch(m["commit"]["committer"]["date"]))


async def nudge(bot, category_id) -> None:
    """動きのない担当を確かめ、返事がなければ募集中に戻す。"""
    limit = int(bot.settings.number(category_id, "stale_days"))
    for row in bot.store.all("SELECT * FROM issues WHERE category_id=? AND state='open' AND status=?", category_id, WORKING):
        if is_away(bot.store, row["assignee_id"]):
            continue   # 休みの間は催促しない。戻ったときに日数を数え直す
        if row["nudged_at"] and row["nudged_at"] < now() - 2 * DAY:
            await release(bot, row, f"↩️ {owner(bot.store, row)} さんから返事がなかったので、募集中に戻しました。続ける場合はもう一度押してください。")
        elif not row["nudged_at"] and row["active_at"] < now() - limit * DAY:
            bot.store.set_issue(category_id, row["number"], nudged_at=now())
            await tell(bot, row, f"⏰ {owner(bot.store, row)} さん、{limit}日動きがありません。**続けますか？**\n困っていることがあれば、ここに書いてください。"
                       "2日返事がなければ、募集中に戻します。", buttons(Act("keep", category_id, row["number"], "続ける", GREEN),
                                                      Act("release", category_id, row["number"], "手放す")), ping=True)


async def digest(bot, category_id) -> None:
    p, local = bot.store.project(category_id), datetime.now(JST)
    if local.hour < int(bot.settings.number(category_id, "digest_hour")) or p["digest_day"] == str(local.date()):
        return
    bot.store.set_project(category_id, digest_day=str(local.date()))
    since = datetime.now(timezone.utc) - timedelta(days=1)
    remember(bot.store, category_id, await bot.github.commits(p["repo"], since.strftime("%Y-%m-%dT%H:%M:%SZ")))
    rows = bot.store.all("SELECT * FROM commits WHERE category_id=? AND at>=? ORDER BY at", category_id, int(since.timestamp()))
    if not rows:
        return
    by = {}
    for r in rows:
        by.setdefault(r["author"], []).append(r["title"])
    lines = [f"**{who(bot.store, a)}**（{len(t)}件）\n" + "\n".join(f"- {discord.utils.escape_markdown(x)}" for x in t[-5:]) for a, t in by.items()]
    await feed(bot, category_id, cut("🌙 **今日のコミット**\n" + "\n".join(lines), 1900))


async def renamed(bot, category_id, new: str) -> None:
    old = bot.store.project(category_id)["repo"]
    bot.store.set_project(category_id, repo=new, board_hash=None)
    await feed(bot, category_id, f"✏️ リポジトリの名前が `{old}` から `{new}` に変わりました。続けて使えます。\n"
               f"手元のフォルダでは、次を実行して新しい名前に合わせてください。\n```\ngit remote set-url origin https://github.com/{new}.git\n```")


async def follow_rename(bot, category_id) -> None:
    """GitHubの画面で名前や公開範囲が変わったら、合わせる。"""
    p = bot.store.project(category_id)
    data = await bot.github.repo(p["repo"])
    if data["full_name"] != p["repo"]:
        await renamed(bot, category_id, data["full_name"])
    if p["public"] != int(not data["private"]):
        bot.store.set_project(category_id, public=int(not data["private"]), **({} if data["private"] else {"push_docs": 0}))
        await feed(bot, category_id, "🔒 リポジトリが非公開になりました。" if data["private"] else
                   "🌐 **リポジトリが公開されました。** これからのIssueは誰でも見られます。文書を新しく送るのは止めましたが、"
                   f"`{DOCS_BRANCH}` ブランチに送ってある企画書や役割分担は残っています。見せたくなければ、GitHubで消してください。")


async def round_trip(bot, category_id, count: int) -> None:
    """1回分の見回り。重い確認は間を空ける。"""
    from . import rooms, takeover   # 互いに使うため、ここで読み込む
    await poll(bot, category_id)
    if count % 5 == 0:
        await follow_rename(bot, category_id)
        await poll_branches(bot, category_id)
        await poll_releases(bot, category_id)
        await rooms.releases(bot, category_id)
        if await takeover.follow(bot, category_id):
            await bot.sync_docs(category_id)
        try:
            await poll_ci(bot, category_id)
        except GitHubError as e:
            if e.status not in (403, 404):   # Actionsの権限がない場合は、テスト結果だけ省く
                raise
    if count % 20 == 0:
        await nudge(bot, category_id)
    await digest(bot, category_id)
    await board(bot, category_id)


# ---- 状況の一覧 ----
def releases(store, category_id) -> list:
    """これからの公開予定。近い順。"""
    return store.all("SELECT * FROM releases WHERE category_id=? AND done=0 ORDER BY day IS NULL, day, name", category_id)


def release_lines(store, category_id) -> list[str]:
    lines = []
    for r in releases(store, category_id):
        rows = store.all("SELECT status FROM issues WHERE category_id=? AND release=?", category_id, r["name"])
        left = sum(x["status"] != DONE for x in rows)
        when = "日付は未定"
        if r["day"]:
            days = (date.fromisoformat(r["day"]) - datetime.now(JST).date()).days
            when = f"{r['day']}（" + (f"あと{days}日" if days > 0 else "今日" if days == 0 else f"{-days}日過ぎています") + "）"
        lines.append(f"**{discord.utils.escape_markdown(plain(r['name']))}**　{when}　" + (f"残り{left}件 / 全{len(rows)}件" if rows else "Issueはまだありません"))
    return lines


def board_embed(store, p, view: str = "all") -> discord.Embed:
    c = p["category_id"]
    embed = discord.Embed(title=f"📊 {p['name']} の状況", url=f"https://github.com/{p['repo']}")
    if lines := release_lines(store, c):
        embed.add_field(name="🚩 次の公開予定" if view == "next" else "🚩 公開予定", value=fit(lines[:1] if view == "next" else lines), inline=False)
    order = [r["name"] for r in releases(store, c)]
    for status in (WORKING, REVIEW, CHECK, OPEN):
        rows = store.all("SELECT * FROM issues WHERE category_id=? AND status=? ORDER BY number", c, status)
        # 近い公開予定のものから並べる
        rows.sort(key=lambda r: order.index(r["release"]) if r["release"] in order else len(order))
        if rows:
            lines = [f"{'🚩' if order and r['release'] == order[0] else '・'}{link(r, 35)}" + ("" if status == OPEN else f" {owner(store, r)}") for r in rows]
            embed.add_field(name=f"{status}（{len(rows)}）", value=fit(lines), inline=False)
    marks = {"success": " ✅", "failure": " ❌", "running": " ⏳"}
    if prs := store.all("SELECT * FROM prs WHERE category_id=? AND state IN ('open','draft') ORDER BY number", c):
        embed.add_field(name=f"PR（{len(prs)}）", value=fit([
            f"・{link(r, 35)}{'（下書き）' if r['state'] == 'draft' else ''}{marks.get(r['ci'], '')}" for r in prs]), inline=False)
    if rows := store.all("SELECT * FROM branches WHERE category_id=? AND ahead>0 ORDER BY commit_at DESC", c):
        embed.add_field(name=f"作業中のブランチ（{len(rows)}）", value=fit([
            f"・`{r['name']}` {who(store, r['author'])}　+{r['ahead']}" + (f" / 遅れ{r['behind']}" if r["behind"] else "")
            + (" 💤" if r["commit_at"] < now() - 7 * DAY else "") for r in rows]), inline=False)
    if rows := store.all("SELECT * FROM uses WHERE category_id=?", c):
        embed.add_field(name="🔒 使用中のファイル", value=fit([f"・`{r['path']}` <@{r['user_id']}>" for r in rows]), inline=False)
    if rows := store.all("SELECT * FROM assets WHERE category_id=? AND status IN ('確認待ち','取り込み待ち','手で取り込み') ORDER BY rowid", c):
        embed.add_field(name=f"🎨 素材（{len(rows)}）", value=fit([f"・<#{r['thread_id']}> {r['status']}" + ("" if r["origin"] else "　⚠️情報なし") for r in rows]), inline=False)
    if not embed.fields:
        embed.description = "まだIssueもPRもありません。"
    return embed


def fit(lines: list[str], limit: int = 900) -> str:
    text = ""
    for k, line in enumerate(lines):
        if len(text) + len(line) > limit:
            return f"{text}ほか{len(lines) - k}件"
        text += line + "\n"
    return text


async def board(bot, category_id) -> None:
    from . import stick   # 互いに使うため、ここで読み込む
    p = bot.store.project(category_id)
    channel = bot.get_channel(p["progress_ch"] or 0)
    if not channel or not p["repo"]:
        return
    await stick.tidy(bot, category_id)
    await status_file(bot, category_id)
    embed = board_embed(bot.store, p, bot.settings.get(category_id, "release_view"))
    digest_ = hashlib.sha256(json.dumps(embed.to_dict(), ensure_ascii=False).encode()).hexdigest()
    if p["board_msg"] and p["board_hash"] == digest_:
        return
    try:
        if not p["board_msg"]:
            raise LookupError
        await channel.get_partial_message(p["board_msg"]).edit(embed=embed)
    except (LookupError, discord.NotFound):
        message = await channel.send(embed=embed)
        bot.store.set_project(category_id, board_msg=message.id)
        try:
            await message.pin()
        except discord.HTTPException:
            pass
    bot.store.set_project(category_id, board_hash=digest_)


def name(store, category_id, user_id, login) -> str:
    row = store.one("SELECT name FROM members WHERE category_id=? AND user_id=?", category_id, user_id or 0)
    return login or (row["name"] if row else "誰か")


async def status_file(bot, category_id) -> None:
    """手元のスキルが、始める前に読むための一覧。"""
    store, lines = bot.store, ["# 作業の状況", "", "ボットが自動で書いています。", "", "## 担当が決まっているIssue", ""]
    for r in store.all(f"SELECT * FROM issues WHERE category_id=? AND status IN {ACTIVE} ORDER BY number", category_id):
        lines.append(f"- #{r['number']} {r['title']} / 担当: {name(store, category_id, r['assignee_id'], r['assignee_login'])} / 触る場所: {'、'.join(areas_of(r['areas'])) or '未記入'}")
    lines += ["", "## 使用中のファイル（ほかの人は編集しない）", ""]
    lines += [f"- {u['path']} / {name(store, category_id, u['user_id'], store.login_of(u['user_id']))}" for u in store.all("SELECT * FROM uses WHERE category_id=? ORDER BY path", category_id)]
    if await bot.space(category_id).write("status/作業状況.md", "\n".join(lines) + "\n", "作業の状況を更新"):
        await bot.push_docs(category_id)


async def report(bot, category_id) -> str:
    store, since = bot.store, now() - 7 * DAY
    lines = [f"Issue #{r['number']} {r['title']} [{r['status']}]{' ' + r['release'] + '向け' if r['release'] else ''}" for r in
             store.all("SELECT * FROM issues WHERE category_id=? AND (state='open' OR active_at>?) ORDER BY number LIMIT 100", category_id, since)]
    lines += [f"PR #{r['number']} {r['title']} [{r['state']}]" for r in store.all("SELECT * FROM prs WHERE category_id=? ORDER BY number DESC LIMIT 30", category_id)]
    lines += [f"コミット {r['title']}" for r in store.all("SELECT * FROM commits WHERE category_id=? AND at>? ORDER BY at LIMIT 150", category_id, since)]
    return await bot.ask(category_id, (
        "チームの1週間の進み具合を日本語でまとめます。順番は、進んだこと、今やっていること、止まっていそうなこと、次に決めるとよいこと。"
        "箇条書きで全体400字以内。資料にないことは書かない。個人の評価はしない。"), f"公開予定:\n{chr(10).join(release_lines(store, category_id)) or 'なし'}\n" + "\n".join(lines))


# ---- コマンドから使うもの ----
async def save_release(bot, category_id, name: str, day: str) -> None:
    try:
        date.fromisoformat(day)
    except ValueError:
        raise Refuse("日付は 2027-02-10 の形で書いてください。") from None
    p, name = bot.need_repo(category_id), " ".join(name.split())
    old = bot.store.one("SELECT * FROM releases WHERE category_id=? AND name=?", category_id, name)
    if not old and len(releases(bot.store, category_id)) >= 20:
        raise Refuse("公開予定は20件までです。終わったものを、#進捗 の「公開を終える」で片付けてください。")
    made = await bot.github.save_milestone(p["repo"], name, day, old["number"] if old else None)
    bot.store.run("REPLACE INTO releases VALUES(?,?,?,?,0)", category_id, name, day, made["number"])
    await board(bot, category_id)


def need_release(store, category_id, name: str):
    row = store.one("SELECT * FROM releases WHERE category_id=? AND name=? AND done=0", category_id, name)
    if not row:
        raise Refuse("その公開予定はありません。#進捗 の「公開予定を足す・直す」で登録できます。")
    return row


async def finish_release(bot, category_id, name: str) -> list:
    """公開が終わったら片付ける。残っているIssueを返す。"""
    p, row = bot.need_repo(category_id), need_release(bot.store, category_id, name)
    await bot.github.close_milestone(p["repo"], row["number"])
    bot.store.run("UPDATE releases SET done=1 WHERE category_id=? AND name=?", category_id, name)
    await board(bot, category_id)
    return bot.store.all("SELECT * FROM issues WHERE category_id=? AND release=? AND status<>? ORDER BY number", category_id, name, DONE)


async def mark_release(bot, category_id, number: int, name: str | None) -> None:
    p, row = bot.need_repo(category_id), bot.store.issue(category_id, number)
    if not row:
        raise Refuse("そのIssueはありません。")
    target = need_release(bot.store, category_id, name) if name else None
    await bot.github.edit_issue(p["repo"], number, milestone=target["number"] if target else None)
    bot.store.set_issue(category_id, number, release=name)
    await board(bot, category_id)


async def poll_releases(bot, category_id) -> None:
    """GitHubの画面で作ったり直したりした予定（マイルストーン）も取り込む。"""
    store = bot.store
    found = {m["number"]: m for m in await bot.github.milestones(store.project(category_id)["repo"])}
    for r in releases(store, category_id):
        m = found.get(r["number"])
        if m and m["title"] != r["name"]:
            store.run("DELETE FROM releases WHERE category_id=? AND name=?", category_id, r["name"])
            store.run("UPDATE issues SET release=? WHERE category_id=? AND release=?", m["title"], category_id, r["name"])
        elif not m:
            store.run("UPDATE releases SET done=1 WHERE category_id=? AND name=?", category_id, r["name"])
    for n, m in found.items():
        store.run("REPLACE INTO releases VALUES(?,?,?,?,0)", category_id, m["title"], (m["due_on"] or "")[:10] or None, n)


async def use_file(bot, category_id, user, path: str) -> list[str]:
    path = (areas_of(path) or [""])[0]
    if not path:
        raise Refuse("ファイルかフォルダの名前を書いてください。")
    for u in bot.store.all("SELECT * FROM uses WHERE category_id=? AND user_id<>?", category_id, user.id):
        if same_place(u["path"], path):
            raise Refuse(f"`{u['path']}` は {u['name']} さんが使用中です。終わるまで待つか、声をかけてください。")
    bot.store.run("REPLACE INTO uses VALUES(?,?,?,?,?)", category_id, path, user.id, user.display_name, now())
    changed = [f"`{b['name']}`（{who(bot.store, b['author'])}）" for b in bot.store.all("SELECT * FROM branches WHERE category_id=? AND ahead>0", category_id)
               if bot.store.user_of(b["author"]) != user.id and any(same_place(path, f) for f in json.loads(b["files"]))]
    await board(bot, category_id)
    return changed


async def free_file(bot, category_id, user, path: str) -> None:
    path = (areas_of(path) or [""])[0]
    row = bot.store.one("SELECT * FROM uses WHERE category_id=? AND path=?", category_id, path)
    if not row:
        raise Refuse("その名前は使用中になっていません。")
    if row["user_id"] != user.id:
        bot.need_lead(user, category_id, f"外せるのは、{row['name']} さんかまとめ役だけです。")
    bot.store.run("DELETE FROM uses WHERE category_id=? AND path=?", category_id, path)
    bot.store.run("DELETE FROM notices WHERE category_id=? AND key LIKE ?", category_id, f"use:{path}:%")
    await board(bot, category_id)
