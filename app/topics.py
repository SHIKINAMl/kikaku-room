"""#バグ報告 と #議論 の話し合いから、Issueを作る。"""
import logging

import discord

from . import ai, tracker
from .text import areas_of, cut, similarity
from .ui import BLUE, GREEN, QUIET, Act, Modal, Refuse, SafeView, buttons, field, on

log = logging.getLogger(__name__)
KINDS = {"bug": "バグ", "feature": "新機能", "change": "仕様変更", "task": "作業", "asset": "素材"}
TAGS = ["新機能", "仕様変更", "公開準備", "相談"]

CHECK = """バグ報告を読み、直す人が再現するのに足りない情報だけを、報告した人への短い質問にします。
見る点: 何をしたら起きたか、どうなるはずだったか、実際どうなったか、毎回起きるか、環境（端末や版）。
書いてあることは聞かない。十分なら空にする。質問は3つまで。次の形のJSONだけを返す: {"questions":["…"]}"""

DRAFT = """チームの話し合いから、GitHubのIssueの下書きを日本語で作ります。
- 話し合いで決まったことだけを書く。決まっていないことは「未決定」と書く。人名は書かない。
- 1件が1〜2日で終わる大きさにする。大きすぎる場合は、最初の1件にしぼり、残りを rest に書く。
- areas は、変わりそうなファイル、フォルダ、機能の名前。話に出たものや明らかなものだけ。
次の形のJSONだけを返す:
{"title":"40文字以内","kind":"bug|feature|change|task","what":"内容","why":"理由","done":["完了の条件"],"areas":["触る場所"],"role":"役割分担の分野名（合うものがあれば）","release":"公開予定の名前（話し合いで向け先が決まっている場合だけ）","rest":["別のIssueにするとよいもの"]}"""


async def opened(bot, thread, starter, category_id, kind: str) -> None:
    """新しい話題が立ったとき。"""
    bot.store.run("INSERT OR IGNORE INTO topics VALUES(?,?,?,?)", thread.id, category_id, kind, starter.author.id)
    call = f"{bot.user.mention} と呼ぶと、Claudeも話し合いに参加します。" if bot.cfg.ai else ""
    await thread.send(f"話がまとまったら、下の［Issueにする］ボタンを押してください。流れて見えなくなったら「ボタン」と書くと、もう一度出ます。{call}",
                      view=buttons(*actions(bot, category_id, thread.id, kind)), allowed_mentions=QUIET)
    if kind == "bug" and bot.cfg.ai:
        try:
            data = ai.parse_json(await bot.ask(category_id, CHECK, f"題名: {thread.name}\n本文: {starter.clean_content}\n添付: {len(starter.attachments)}個"))
        except (ai.AIError, Refuse) as e:
            return log.info("バグ報告の確認を省略: %s", e)
        questions = [cut(str(q), 200) for q in (data.get("questions") or [])[:3]]
        if questions:
            await thread.send("🔎 直しやすくするために、分かる範囲で教えてください。\n" + "\n".join(f"- {q}" for q in questions), allowed_mentions=QUIET)


def actions(bot, category_id, thread_id, kind: str) -> list:
    if kind == "asset":
        return [Act("asset_order", category_id, thread_id, "依頼にする", BLUE), Act("asset_info", category_id, thread_id, "素材の情報を書く")]
    return [Act("topic_issue", category_id, thread_id, "Issueにする", BLUE), *([Act("ask_ai", category_id, thread_id, "Claudeに整理してもらう")] if bot.cfg.ai else []),
            *([Act("poll_new", category_id, thread_id, "投票で決める"), Act("thread_meet", category_id, thread_id, "会議で話す")] if kind == "talk" else [])]


async def typed(bot, message, thread, category_id) -> None:
    """ボタンの名前を文字で打った人に、押せるボタンを出す。流れてしまったボタンを呼び出すのにも使える。"""
    word = message.clean_content.strip(" 　。「」[]［］").lower()
    if word not in ("issueにする", "issue", "イシューにする", "投票で決める", "会議で話す", "依頼にする", "ボタン"):
        return
    topic = bot.store.one("SELECT kind FROM topics WHERE thread_id=?", thread.id)
    if topic:
        await thread.send("👇 こちらのボタンを押してください。", view=buttons(*actions(bot, category_id, thread.id, topic["kind"])))


async def transcript(thread, limit=100) -> str:
    lines = []
    async for m in thread.history(limit=limit, oldest_first=False):
        if not m.author.bot and m.type in (discord.MessageType.default, discord.MessageType.reply) and m.clean_content:
            lines.append(f"[{m.author.display_name}] {m.clean_content}")
    return "\n".join(reversed(lines))[-30000:]


async def first_post(thread) -> str:
    async for m in thread.history(limit=20, oldest_first=True):
        if not m.author.bot and m.clean_content:
            return m.clean_content[:3000]
    return ""


def body_of(data: dict) -> str:
    def lines(key, mark):
        return "\n".join(f"{mark}{x}" for x in data.get(key) or [] if str(x).strip())
    parts = [("内容", data.get("what")), ("理由", data.get("why")), ("完了の条件", lines("done", "- [ ] ")), ("触る場所", lines("areas", "- "))]
    return "\n\n".join(f"## {title}\n\n{str(text).strip() or '（未記入）'}" for title, text in parts)


def similar(store, category_id, title: str) -> list:
    rows = [(similarity(title, r["title"]), r) for r in store.all("SELECT * FROM issues WHERE category_id=? AND state='open'", category_id)]
    return [r for score, r in sorted(rows, key=lambda x: -x[0]) if score >= 0.45][:3]


@on("topic_issue")
async def topic_issue(bot, i, category_id, thread_id):
    bot.need_member(i.user, category_id)
    p = bot.need_repo(category_id)
    await i.response.defer(ephemeral=True, thinking=True)
    ws = bot.space(category_id)
    names = [r["name"] for r in tracker.releases(bot.store, category_id)]
    material = (f"役割分担:\n{p['sheet']}\n\n公開予定: {'、'.join(names) or 'なし'}\n\n決定事項:\n{ws.read('docs/決定事項.md')[-4000:]}\n\n"
                f"話し合いの題名: {i.channel.name}\n話し合い:\n{await transcript(i.channel)}")
    note = ""
    try:
        data = ai.parse_json(await bot.ask(category_id, DRAFT, material))
    except (ai.AIError, Refuse) as e:
        # Claudeが使えなくても、手で書いて登録できるようにする
        first = await first_post(i.channel)
        data = {"what": first, "kind": "bug" if bot.store.one("SELECT 1 FROM topics WHERE thread_id=? AND kind='bug'", thread_id) else "task"}
        note = f"✍️ {e}\n最初の投稿から用意しました。「直す」で、理由と完了の条件を書いてください。"
    draft = {"title": cut(str(data.get("title") or i.channel.name), 100), "body": body_of(data), "release": data["release"] if data.get("release") in names else None,
             "kind": data["kind"] if data.get("kind") in KINDS else "task", "areas": [str(a) for a in data.get("areas") or []][:10],
             "role": str(data.get("role") or ""), "rest": [cut(str(r), 100) for r in data.get("rest") or []][:3], "note": note}
    await preview(bot, i, category_id, thread_id, draft)


async def preview(bot, i, category_id, thread_id, draft, edit=False) -> None:
    p = bot.store.project(category_id)
    text = [f"**【{KINDS[draft['kind']]}】{draft['title']}**", cut(draft["body"], 1200)]
    if draft.get("note"):
        text.insert(0, draft["note"])
    if near := similar(bot.store, category_id, draft["title"]):
        text.append("⚠️ **似たIssueがあります:** " + "、".join(f"[#{r['number']} {cut(r['title'], 40)}](<{r['url']}>)" for r in near))
    if draft["rest"]:
        text.append("💡 分けるとよさそう: " + "、".join(draft["rest"]))
    if p["public"]:
        text.append("🌐 公開リポジトリなので、登録すると誰でも見られます。")
    view = SafeView()

    async def create(i):
        await i.response.edit_message(content="登録しています…", view=None)
        row = await register(bot, category_id, thread_id, draft, i.user)
        await i.edit_original_response(content=f"登録しました → <{row['url']}>")

    async def change(i):
        async def done(i, v):
            draft.update(title=v[0].strip(), body=v[1].strip(), areas=areas_of(v[2]), note="")
            await preview(bot, i, category_id, thread_id, draft, edit=True)
        await i.response.send_modal(Modal("下書きを直す", [field("題名", draft["title"], limit=100), field("本文", draft["body"], long=True),
                                                    field("触る場所（、で区切る）", "、".join(draft["areas"]), required=False, limit=500)], done))

    async def cancel(i):
        await i.response.edit_message(content="登録しませんでした。", view=None)
    view.button("登録する", create, GREEN).button("直す", change)
    view.button("やめる", cancel)
    if names := [r["name"] for r in tracker.releases(bot.store, category_id)]:
        menu = discord.ui.Select(placeholder="どの公開に向けたものですか？", row=1, options=[
            discord.SelectOption(label="公開予定は決めない", value="-", default=not draft["release"]),
            *(discord.SelectOption(label=f"{n[:80]}に向けて", value=n[:100], default=n == draft["release"]) for n in names[:24])])

        async def chosen(i):
            draft["release"] = next((n for n in names if n[:100] == menu.values[0]), None)
            await preview(bot, i, category_id, thread_id, draft, edit=True)
        menu.callback = chosen
        view.add_item(menu)
    content = "\n\n".join(text)[:2000]
    if edit:
        await i.response.edit_message(content=content, view=view)
    else:
        await i.followup.send(content, view=view, ephemeral=True)


async def register(bot, category_id, thread_id, draft, user):
    p = bot.need_repo(category_id)
    async with bot.locks[category_id, "issue"]:
        labels = [{"bug": "bug", "feature": "enhancement"}.get(draft["kind"], KINDS[draft["kind"]])]
        target = tracker.need_release(bot.store, category_id, draft["release"]) if draft["release"] else None
        body = draft["body"] + (f"\n\n---\nDiscordの話し合いから作成: https://discord.com/channels/{bot.guild_id}/{thread_id}" if thread_id else "")
        made = await bot.github.create_issue(p["repo"], draft["title"], body, labels, target["number"] if target else None)
        topic = bot.store.one("SELECT author_id FROM topics WHERE thread_id=?", thread_id)
        tracker.add_issue(bot.store, category_id, made, thread_id=thread_id, reporter_id=topic["author_id"] if topic else user.id,
                          areas="\n".join(draft["areas"]), release=draft["release"])
    row = bot.store.issue(category_id, made["number"])
    await tracker.card(bot, row, draft["role"])
    await tracker.board(bot, category_id)
    return row
