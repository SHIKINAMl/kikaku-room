"""Discordの話し合いとGitHubの内容を、相談相手のClaudeが読める形で手元に写す。

写しは企画フォルダの .git/talk/ に置く。#資料 にもGitHubにも出ない。
"""
import logging

import discord

from . import topics, tracker
from .github import GitHubError
from .store import now
from .text import cut
from .workspace import JST

log = logging.getLogger(__name__)
LABEL = {"bug": "バグ報告", "talk": "議論", "asset": "素材", "meet": "会議", "retro": "ふりかえり", "test": "テストプレイ", "take": "引き継ぎ"}
MOST = 60   # 新しいほうから、いくつのスレッドを写すか


def forums(p) -> dict:
    return {p["bug_ch"]: "bug", p["talk_ch"]: "talk", p["asset_ch"]: "asset"}


def known(bot, category_id) -> dict[int, str]:
    """この企画のスレッド。{番号: 種類}、新しい順。"""
    store, p = bot.store, bot.store.project(category_id)
    found = {r["thread_id"]: r["kind"] for r in store.all("SELECT thread_id, kind FROM topics WHERE category_id=?", category_id)}
    found |= {r["thread_id"]: r["kind"] for r in store.all("SELECT thread_id, kind FROM rooms WHERE category_id=?", category_id)}
    for channel_id, kind in forums(p).items():
        for t in getattr(bot.get_channel(channel_id or 0), "threads", []):
            if getattr(t, "owner_id", None) == bot.user.id:   # 使い方の案内
                continue
            found.setdefault(t.id, kind)
    return dict(sorted(found.items(), reverse=True)[:MOST])


async def lines(channel, limit: int) -> list[str]:
    out = []
    async for m in channel.history(limit=limit, oldest_first=False):
        if m.author.bot or m.type not in (discord.MessageType.default, discord.MessageType.reply):
            continue
        files = "".join(f"（添付: {a.filename}）" for a in m.attachments)
        if m.clean_content or files:
            day = m.created_at.astimezone(JST).strftime("%m/%d %H:%M") if getattr(m, "created_at", None) else ""
            out.append(f"[{m.author.display_name} {day}] {m.clean_content}{files}")
    return out[::-1]


async def sync(bot, category_id) -> str:
    """変わったスレッドだけを写し直し、一覧の文を返す。"""
    store, p, home = bot.store, bot.store.project(category_id), bot.space(category_id).root / ".git" / "talk"
    home.mkdir(parents=True, exist_ok=True)
    index = []
    for thread_id, kind in known(bot, category_id).items():
        path = home / f"{thread_id}.md"
        thread = bot.get_channel(thread_id)
        try:
            if not thread and not path.exists():   # 閉じたスレッドは、最初の1回だけ取りにいく
                thread = await bot.fetch_channel(thread_id)
            if thread and store.meta(f"talk:{thread_id}") != str(thread.last_message_id):
                body = await lines(thread, 200)
                path.write_text(f"# {LABEL[kind]}: {thread.name}\n\n" + ("\n\n".join(body)[-60000:] or "（書き込みはありません）") + "\n", encoding="utf-8")
                store.meta(f"talk:{thread_id}", thread.last_message_id)
        except discord.NotFound:
            path.unlink(missing_ok=True)
            continue
        except discord.HTTPException as e:
            log.warning("スレッドを読めません（%s）: %s", thread_id, e)
        if path.exists():
            text = path.read_text(encoding="utf-8")
            issue = store.one("SELECT number, status FROM issues WHERE category_id=? AND thread_id=? ORDER BY number DESC", category_id, thread_id)
            first = " ".join(text.split("\n\n", 1)[-1].split())
            index.append(f"- {text.splitlines()[0][2:]}" + (f"（Issue #{issue['number']} {issue['status']}）" if issue else "") + f" → .git/talk/{thread_id}.md｜{cut(first, 90)}")
    if plan := bot.get_channel(p["plan_ch"] or 0):
        (home / "企画チャンネル.md").write_text("# #企画 の最近の会話\n\n" + "\n\n".join(await lines(plan, 100)) + "\n", encoding="utf-8")
        index.append("- #企画 の最近の会話 → .git/talk/企画チャンネル.md")
    if p["repo"]:
        try:
            index.append(await github(bot, p, home))
        except GitHubError as e:
            log.warning("GitHubの内容を写せません: %s", e)
    text = "\n".join(index)
    (home / "一覧.md").write_text(f"# スレッドとGitHubの一覧\n\n{text}\n", encoding="utf-8")
    return text


async def github(bot, p, home) -> str:
    c, out, titles = p["category_id"], ["# 開いているIssueとPR", ""], []
    for x in await bot.github.issues(p["repo"], None):
        if "pull_request" in x:
            continue
        row = bot.store.issue(c, x["number"])
        who = tracker.name(bot.store, c, row["assignee_id"], row["assignee_login"]) if row and (row["assignee_id"] or row["assignee_login"]) else "なし"
        out += [f"## Issue #{x['number']} {x['title']}", "", f"状態: {row['status'] if row else '募集中'} / 担当: {who} / 公開予定: {(row and row['release']) or 'なし'}", "", cut(x["body"] or "", 3000), ""]
        titles.append(f"#{x['number']} {cut(x['title'], 40)}")
    for x in await bot.github.pulls(p["repo"]):
        if x["state"] == "open":
            out += [f"## PR #{x['number']} {x['title']}", "", f"作った人: {x['user']['login']} / ブランチ: {x['head']['ref']}", "", cut(x["body"] or "", 3000), ""]
            titles.append(f"PR #{x['number']} {cut(x['title'], 40)}")
    (home / "GitHub.md").write_text("\n".join(out), encoding="utf-8")
    return "- 開いているIssueとPR → .git/talk/GitHub.md｜" + cut("、".join(titles) or "なし", 1200)


async def tick(bot, category_id) -> None:
    """ボットが止まっている間などに立った話題も、あとから受け付ける。"""
    p = bot.store.project(category_id)
    for channel_id, kind in forums(p).items():
        for t in list(getattr(bot.get_channel(channel_id or 0), "threads", [])):
            # 立ったばかりのものは、投稿の知らせを受けたときに処理する
            if getattr(t, "owner_id", None) == bot.user.id or discord.utils.snowflake_time(t.id).timestamp() > now() - 180 or bot.store.one("SELECT 1 FROM topics WHERE thread_id=?", t.id) \
                    or bot.store.one("SELECT 1 FROM rooms WHERE thread_id=?", t.id):
                continue
            async for m in t.history(limit=5, oldest_first=True):
                if not m.author.bot:
                    await bot.open_topic(t, m, category_id, kind)
                    break


@topics.on("ask_ai")
async def ask_ai(bot, i, category_id, thread_id):
    """呼びかけなくても、ボタンでClaudeに読んでもらう。"""
    bot.need_member(i.user, category_id)
    bot.budget(category_id)
    await i.response.send_message("🤖 読んでいます…", ephemeral=True)
    bot.spawn(bot.chat(category_id, i.channel, call=f"[{i.user.display_name}] この話し合いを読んで、出ている意見、抜けていること、次に決めることを短く整理してください。関係するほかの話し合いやIssueがあれば、それも教えてください。"))
