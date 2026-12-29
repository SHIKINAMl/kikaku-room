"""#資料 の「今の状況」。Issue、PR、バグ報告、宿題から自動で書く。AIは使わない。"""
import json

from . import rooms, tracker, when
from .text import cut

PATH = "docs/今の状況.md"


def person(store, category_id, row) -> str:
    return tracker.name(store, category_id, row["assignee_id"], row["assignee_login"]) if row["assignee_id"] or row["assignee_login"] else "担当なし"


def build(bot, category_id) -> str:
    store, c, p = bot.store, category_id, bot.store.project(category_id)

    def line(r, who=True):
        text = f"- #{r['number']} {cut(' '.join(tracker.plain(r['title']).split()), 100)}"
        return text + (f"（{r['status']}・{person(store, c, r)}）" if who else "") + (f"　{r['release']}向け" if r["release"] else "")
    issues = store.all("SELECT * FROM issues WHERE category_id=? AND status<>? ORDER BY number", c, tracker.DONE)
    bugs = {r["number"] for r in store.all("SELECT number FROM bugs WHERE category_id=?", c)}
    waiting = []
    for t in store.all("SELECT thread_id FROM topics WHERE category_id=? AND kind='bug' AND thread_id NOT IN "
                       "(SELECT thread_id FROM issues WHERE category_id=? AND thread_id IS NOT NULL) ORDER BY thread_id DESC LIMIT 20", c, c):
        thread = bot.get_channel(t["thread_id"])   # 閉じたものは、もう話が終わったとみなす
        if thread and not getattr(thread, "archived", False):
            waiting.append(f"- {cut(thread.name, 80)} → <#{thread.id}>")
    # 「あと何日」は毎日変わって履歴が増えるので、日付だけにする
    plans = [f"- {when.show_day(r['day']).split('　')[0] if r['day'] else '日付は未定'}　{tracker.plain(r['name'])}" for r in tracker.releases(store, c)]
    rest = [r for r in issues if r["number"] not in bugs]
    merged = store.all("SELECT * FROM prs WHERE category_id=? AND state='merged' ORDER BY number DESC LIMIT 10", c)
    paths = json.loads(store.meta(f"repo_docs:{c}") or "[]") if p["repo"] else []
    parts = [("公開予定", plans), ("直っていない不具合", [line(r) for r in issues if r["number"] in bugs]), ("まだIssueになっていないバグ報告", waiting),
             ("進めていること", [line(r) for r in rest if r["status"] != tracker.OPEN]), ("残っていること", [line(r, False) for r in rest if r["status"] == tracker.OPEN]),
             ("宿題", [f"- {rooms.todo_line(t).split('　')[0]}" for t in rooms.todos(store, c)]),
             ("最近取り込んだ変更", [f"- PR #{r['number']} {cut(tracker.plain(r['title']), 100)}" for r in merged]),
             ("GitHubにある文書", [f"- [{x}](<https://github.com/{p['repo']}/blob/{p['base']}/{x.replace(' ', '%20')}>)" for x in paths])]
    out = ["# 今の状況", "", "ボットが自動で書いています。Issue、PR、バグ報告が変わると更新されます。"]
    for title, lines in parts:
        if lines:
            out += ["", f"## {title}", "", *(lines[:40] + ([f"- ほか{len(lines) - 40}件"] if len(lines) > 40 else []))]
    return "\n".join(out) + "\n" if len(out) > 3 else "\n".join([*out, "", "今は、進めていることも残っていることもありません。"]) + "\n"


async def tick(bot, category_id) -> None:
    if bot.store.project(category_id)["confirmed"] and await bot.space(category_id).write(PATH, build(bot, category_id), "今の状況を更新"):
        await bot.sync_docs(category_id)
