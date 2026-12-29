"""DiscordからIssueとPRを見て、直して、片付ける。GitHubの画面を開かなくても済むようにする。"""
import asyncio

import discord

from . import tracker
from .github import GitHubError
from .roles import name_of
from .store import now
from .text import cut
from .ui import BLUE, GREEN, RED, Act, Modal, Refuse, SafeView, buttons, field, on, pick_one, say

CI = {"success": "✅ 合格", "failure": "❌ 失敗", "running": "⏳ 実行中", None: "なし"}


def safe(text: str) -> str:
    return tracker.plain(text or "").replace("\r", "")


# ---- Issue ----
@on("issues")
async def issues(bot, i, category_id, _):
    bot.need_member(i.user, category_id)
    bot.need_repo(category_id)
    rows = bot.store.all("SELECT * FROM issues WHERE category_id=? AND state='open' ORDER BY COALESCE(assignee_id,0)<>?, number DESC", category_id, i.user.id)

    async def chosen(i, value):
        await open_issue(bot, i, category_id, int(value))

    async def search(i):
        async def done(i, v):
            word = v[0].strip().lstrip("#＃")
            if word.isdigit():
                return await open_issue(bot, i, category_id, int(word))
            found = bot.store.all("SELECT * FROM issues WHERE category_id=? ORDER BY state DESC, number DESC", category_id)
            found = [r for r in found if all(w.lower() in r["title"].lower() for w in word.split())]
            if not found:
                raise Refuse("見つかりませんでした。")
            await say(i, f"{len(found)}件見つかりました。", view=pick_one("開くIssue", options(bot, category_id, found), chosen))
        await i.response.send_modal(Modal("Issueを探す", [field("番号か、題名の言葉", limit=100)], done))
    view = pick_one("開くIssueを選ぶ", options(bot, category_id, rows), chosen) if rows else SafeView()
    view.button("探す", search).button("新しく作る", lambda i: new_issue(bot, i, category_id), GREEN)
    await say(i, f"開いているIssueは{len(rows)}件です。" + ("自分の担当から順に、25件まで選べます。" if len(rows) > 25 else ""), view=view)


def options(bot, category_id, rows) -> dict:
    def person(r):
        return name_of(bot.store, category_id, r["assignee_id"]) if r["assignee_id"] else r["assignee_login"] or ""
    return {r["number"]: f"#{r['number']} {cut(r['title'], 60)}（{'・'.join(x for x in (r['status'], person(r)) if x)}）" for r in rows}


async def new_issue(bot, i, category_id) -> None:
    from . import topics
    bot.need_member(i.user, category_id)

    async def done(i, v):
        await i.response.defer(ephemeral=True)
        await topics.preview(bot, i, category_id, None, {"title": cut(v[0].strip(), 100), "kind": "task", "areas": [], "role": "", "rest": [], "release": None, "note": "",
                             "body": topics.body_of({"what": v[1].strip(), "done": [x.strip(" -・") for x in v[2].splitlines() if x.strip(" -・")]})})
    await i.response.send_modal(Modal("Issueを作る", [
        field("題名", limit=100), field("内容", long=True, required=False, limit=2500), field("完了の条件（1行に1つ）", long=True, required=False, limit=800)], done))


@on("issue_open")
async def issue_open(bot, i, category_id, number):
    await open_issue(bot, i, category_id, number)


async def open_issue(bot, i, category_id, number: int) -> None:
    bot.need_member(i.user, category_id)
    p = bot.need_repo(category_id)
    if not i.response.is_done():
        await i.response.defer(ephemeral=True, thinking=True)
    data = await bot.github.issue(p["repo"], number)
    if "pull_request" in data:
        return await open_pull(bot, i, category_id, number)
    if not bot.store.issue(category_id, number):   # 閉じていたものなど、まだ記録がない
        tracker.add_issue(bot.store, category_id, data)
    row = bot.store.issue(category_id, number)
    embed = discord.Embed(title=cut(f"#{number} {safe(data['title'])}", 250), url=data["html_url"], description=cut(safe(data["body"]) or "（本文はありません）", 3000))
    embed.add_field(name="状態", value="終わり" if data["state"] == "closed" else row["status"])
    embed.add_field(name="担当", value=tracker.owner(bot.store, row))
    embed.add_field(name="公開予定", value=safe(row["release"]) or "なし")
    if row["areas"]:
        embed.add_field(name="触る場所", value=cut("、".join(row["areas"].splitlines()), 1000), inline=False)
    if row["thread_id"]:
        embed.add_field(name="話し合い", value=f"<#{row['thread_id']}>")
    if prs := bot.store.all("SELECT * FROM prs WHERE category_id=? AND issue=? AND state IN ('open','draft')", category_id, number):
        embed.add_field(name="PR", value=tracker.fit([tracker.link(x, 40) for x in prs]))
    talk = (await bot.github.issue_comments(p["repo"], number))[-5:] if data.get("comments") else []
    if talk:
        embed.add_field(name="最近のコメント", value=tracker.fit([f"**{x['user']['login']}** {cut(' '.join(safe(x['body']).split()), 200)}" for x in talk]), inline=False)
    opened, c, n = data["state"] == "open", category_id, number
    items = [Act("issue_edit", c, n, "題名・本文を直す", BLUE, 0), Act("issue_say", c, n, "コメントする", row=0)]
    if opened:
        items += [Act("claim", c, n, "自分がやる", GREEN, 0), Act("release", c, n, "手放す", row=0),
                  Act("area", c, n, "触る場所", row=1), Act("rel_mark", c, n, "公開予定", row=1), Act("issue_close", c, n, "閉じる", RED, 1)]
    else:
        items.append(Act("issue_reopen", c, n, "開き直す", row=0))
    await i.followup.send(embed=embed, view=buttons(*items), ephemeral=True)


@on("issue_edit")
async def issue_edit(bot, i, category_id, number):
    tracker.need_issue(bot, i, category_id, number, open_only=False)
    p = bot.need_repo(category_id)
    data = await bot.github.issue(p["repo"], number)
    body = (data["body"] or "").replace("\r", "")
    long = len(body) > 4000   # Discordの入力欄に入りきらないものは、切り落とさないように題名だけ直す

    async def done(i, v):
        await i.response.defer(ephemeral=True)
        title = v[0].strip()
        fresh = await bot.github.issue(p["repo"], number)
        if not long and (fresh["body"] or "").replace("\r", "") != body:
            raise Refuse("書いている間に、GitHubで本文が変わりました。開き直してから、もう一度直してください。")
        await bot.github.edit_issue(p["repo"], number, title=title, **({} if long else {"body": v[1]}))
        bot.store.set_issue(category_id, number, title=title)
        await tracker.tell(bot, bot.store.issue(category_id, number), f"✏️ {i.user.display_name} さんが {tracker.link(bot.store.issue(category_id, number))} の内容を直しました。")
        await tracker.board(bot, category_id)
        await say(i, "直しました。")
    fields = [field("題名", data["title"], limit=200)] + ([] if long else [field("本文", body, long=True, required=False)])
    await i.response.send_modal(Modal(f"#{number} を直す" + ("（本文は長いので題名だけ）" if long else ""), fields, done))


@on("issue_say")
async def issue_say(bot, i, category_id, number):
    bot.need_member(i.user, category_id)
    p = bot.need_repo(category_id)

    async def done(i, v):
        await i.response.defer(ephemeral=True)
        await bot.github.comment(p["repo"], number, f"{v[0].strip()}\n\n（Discordの {i.user.display_name} さんから）")
        await say(i, "コメントしました。")
    await i.response.send_modal(Modal(f"#{number} にコメント" + ("（公開されます）" if p["public"] else ""), [field("コメント", long=True, limit=3000)], done))


@on("issue_close")
async def issue_close(bot, i, category_id, number):
    tracker.need_issue(bot, i, category_id, number)

    async def close(i, reason, text):
        tracker.need_issue(bot, i, category_id, number)
        await i.response.edit_message(content="閉じています…", view=None)
        async with bot.locks[category_id, "issue"]:
            await bot.github.edit_issue(bot.need_repo(category_id)["repo"], number, state="closed", state_reason=reason)
            bot.store.set_issue(category_id, number, state="closed", status=tracker.DONE, active_at=now())
        await tracker.tell(bot, bot.store.issue(category_id, number), f"{text}（{i.user.display_name}）", buttons(Act("issue_reopen", category_id, number, "開き直す")))
        await tracker.board(bot, category_id)
        await i.edit_original_response(content="閉じました。")
    view = SafeView().button("終わったので閉じる", lambda i: close(i, "completed", "✅ 終わったので閉じました"), GREEN)
    await say(i, f"#{number} をどう閉じますか？", view=view.button("やらないことにする", lambda i: close(i, "not_planned", "🚫 やらないことにして閉じました")))


@on("issue_reopen")
async def issue_reopen(bot, i, category_id, number):
    row = tracker.need_issue(bot, i, category_id, number, open_only=False)
    if row["state"] == "open":
        raise Refuse("もう開いています。")
    await i.response.defer(ephemeral=True)
    async with bot.locks[category_id, "issue"]:
        await bot.github.edit_issue(bot.need_repo(category_id)["repo"], number, state="open")
        bot.store.set_issue(category_id, number, state="open", active_at=now(), nudged_at=None,
                            status=tracker.WORKING if row["assignee_id"] or row["assignee_login"] else tracker.OPEN)
    await tracker.tell(bot, bot.store.issue(category_id, number), f"🔁 {i.user.display_name} さんが開き直しました。")
    await tracker.board(bot, category_id)
    await say(i, "開き直しました。")


# ---- PR ----
@on("pulls")
async def pulls(bot, i, category_id, _):
    bot.need_member(i.user, category_id)
    bot.need_repo(category_id)
    rows = bot.store.all("SELECT * FROM prs WHERE category_id=? AND state IN ('open','draft') ORDER BY number", category_id)
    if not rows:
        raise Refuse("開いているPRはありません。")

    async def chosen(i, value):
        await open_pull(bot, i, category_id, int(value))
    await say(i, "PRは、手元で作った変更を取り込むための申請です。", view=pick_one("開くPRを選ぶ", {
        r["number"]: f"#{r['number']} {cut(r['title'], 60)}（{'下書き・' if r['state'] == 'draft' else ''}{r['author']}）" for r in rows}, chosen))


@on("pr_open")
async def pr_open(bot, i, category_id, number):
    await open_pull(bot, i, category_id, number)


async def look(bot, repo, number) -> tuple[dict, str | None, str]:
    """(PR, テストの結果, マージできない理由)"""
    pr = await bot.github.pull(repo, number)
    if pr["state"] == "open" and pr.get("mergeable") is None:   # GitHubが調べている途中
        await asyncio.sleep(2)
        pr = await bot.github.pull(repo, number)
    try:
        ci = await bot.github.ci(repo, pr["head"]["sha"])
    except GitHubError as e:
        if e.status not in (403, 404):
            raise
        ci = None
    if pr.get("merged_at") or pr["state"] != "open":
        why = "もう閉じています。"
    elif pr["draft"]:
        why = "まだ下書きです。作った人が、GitHubで「Ready for review」を押すとマージできます。"
    elif pr.get("mergeable") is False:
        why = f"ほかの変更と競合しています。作った人の手元で `{pr['base']['ref']}` を取り込み（`/share-progress`）、競合を直してください。"
    elif ci == "failure":
        why = "自動テストに失敗しています。直してからマージしてください。"
    elif ci == "running":
        why = "自動テストの途中です。終わってから、もう一度開いてください。"
    else:
        why = ""
    return pr, ci, why


async def open_pull(bot, i, category_id, number: int) -> None:
    bot.need_member(i.user, category_id)
    p = bot.need_repo(category_id)
    if not i.response.is_done():
        await i.response.defer(ephemeral=True, thinking=True)
    pr, ci, why = await look(bot, p["repo"], number)
    embed = discord.Embed(title=cut(f"PR #{number} {safe(pr['title'])}", 250), url=pr["html_url"], description=cut(safe(pr["body"]) or "（説明はありません）", 3000))
    embed.add_field(name="作った人", value=tracker.who(bot.store, pr["user"]["login"]))
    embed.add_field(name="変更", value=f"{pr.get('changed_files', '?')}ファイル（+{pr.get('additions', '?')} / -{pr.get('deletions', '?')}）")
    embed.add_field(name="自動テスト", value=CI[ci])
    embed.add_field(name="取り込み先", value=f"`{pr['head']['ref']}` → `{pr['base']['ref']}`", inline=False)
    embed.add_field(name="マージ", value=f"⚠️ {why}" if why else "できます（まとめ役か管理者）", inline=False)
    c, n = category_id, number
    items = [Act("explain", c, n, "やさしく説明", row=0)] if bot.cfg.ai else []
    items.append(Act("issue_say", c, n, "コメントする", row=0))
    if pr["state"] == "open":
        items += [Act("pr_merge", c, n, "マージする", GREEN, 1)] if not why else []
        items.append(Act("pr_close", c, n, "取り込まずに閉じる", RED, 1))
    await i.followup.send(embed=embed, view=buttons(*items), ephemeral=True)


@on("pr_merge")
async def pr_merge(bot, i, category_id, number):
    bot.need_lead(i.user, category_id, "マージできるのは、まとめ役か管理者だけです。")
    repo = bot.need_repo(category_id)["repo"]
    await i.response.defer(ephemeral=True, thinking=True)
    pr, _, why = await look(bot, repo, number)
    if why:
        raise Refuse(why)
    issue = tracker.linked_issue(pr)

    async def go(i):
        bot.need_lead(i.user, category_id)
        await i.response.edit_message(content="マージしています…", view=None)
        info = await bot.github.repo(repo)
        method = next((m for m, key in (("merge", "allow_merge_commit"), ("squash", "allow_squash_merge"), ("rebase", "allow_rebase_merge")) if info.get(key, True)), "merge")
        # 確かめたあとに変更が足されていたら、GitHubが断る
        await bot.github.merge_pull(repo, number, pr["head"]["sha"], method)
        await i.edit_original_response(content=f"🟣 PR #{number} をマージしました。")
        await bot.visit(category_id, 1)   # 次の見回りを待たずに、結果を知らせる
    await say(i, f"PR #{number} **{cut(safe(pr['title']), 100)}** を `{pr['base']['ref']}` に取り込みます。\n{pr.get('changed_files', '?')}ファイルが変わります。"
              + (f"\nIssue #{issue} の結果の確認も始まります。" if issue else ""), view=SafeView().button("マージする", go, GREEN))


@on("pr_close")
async def pr_close(bot, i, category_id, number):
    p = bot.need_repo(category_id)
    pr = bot.store.one("SELECT * FROM prs WHERE category_id=? AND number=?", category_id, number)
    bot.need_member(i.user, category_id)
    if not pr or bot.store.user_of(pr["author"]) != i.user.id:
        bot.need_lead(i.user, category_id, "閉じられるのは、作った人かまとめ役だけです。")

    async def go(i):
        await i.response.edit_message(content="閉じています…", view=None)
        await bot.github.edit_issue(p["repo"], number, state="closed")
        await i.edit_original_response(content=f"PR #{number} を閉じました。変更は消えていないので、GitHubで開き直せます。")
        await bot.visit(category_id, 1)
    await say(i, f"PR #{number} を、取り込まずに閉じますか？", view=SafeView().button("閉じる", go, RED))


