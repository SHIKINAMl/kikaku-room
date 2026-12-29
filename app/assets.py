"""素材（絵・音・3D）の依頼、提出、採用、GitHubへの取り込み。AIは使わない。"""
import re

import discord

from . import stick, topics, tracker
from .common import unzip
from .store import now
from .text import cut
from .ui import BLUE, GREEN, QUIET, Act, Modal, Refuse, SafeView, buttons, field, on, say

EXT = {"絵": "png jpg jpeg webp gif svg tga", "音": "wav mp3 ogg flac m4a aif aiff", "3D": "fbx obj mtl glb gltf bin vrm dae stl"}
EXT = {kind: set(v.split()) for kind, v in EXT.items()}
FOLDER = {"絵": "images", "音": "audio", "3D": "models"}
SOURCE = set("psd psb clip kra ai blend blend1 ma mb max c4d spp ztl aup3 flp als cpr logicx".split())   # 編集用の元データ
STORAGE = re.compile(r"https://(?:drive|docs)\.google\.com/\S+|https://(?:www\.)?dropbox\.com/\S+|https://\S*(?:1drv\.ms|onedrive\.live\.com|sharepoint\.com)/\S+")
BRANCH = tracker.ASSET_BRANCH
LIMIT = 50 * 1024 * 1024
MAKING, WAITING, ADOPTED, MANUAL, MERGED = "制作中", "確認待ち", "取り込み待ち", "手で取り込み", "取り込み済み"


def ext(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def kind_of(names: list[str]) -> str | None:
    for kind in ("3D", "音", "絵"):
        if any(ext(n) in EXT[kind] for n in names):
            return kind
    return None


def size(n: int) -> str:
    return f"{n / 1024 / 1024:.1f}MB" if n >= 1024 * 1024 else f"{max(n // 1024, 1)}KB"


def get(store, thread_id):
    return store.one("SELECT * FROM assets WHERE thread_id=?", thread_id)


def set_(store, thread_id, **values):
    store.update("assets", {"thread_id": thread_id}, **values)


async def opened(bot, thread, starter, category_id) -> None:
    bot.store.run("INSERT OR IGNORE INTO topics VALUES(?,?,?,?)", thread.id, category_id, "asset", starter.author.id)
    bot.store.run("INSERT OR IGNORE INTO assets(category_id, thread_id, title) VALUES(?,?,?)", category_id, thread.id, thread.name)
    await thread.send(
        "**素材のスレッドです。**\n- **作ってほしいとき:** 「依頼にする」で、大きさや期限を書いてIssueにします\n"
        "- **できたとき:** ここにファイルを投稿し、出てくる「提出する」を押します。直した版も同じように出してください\n"
        "- **元データや大きいファイル:** Google Driveなどに置き、リンクを貼ってください\n"
        "- **3D:** 見た目の分かる画像か動画を、別の投稿で添えると確認しやすくなります", allowed_mentions=QUIET)
    await stick.refresh(bot, thread.id, move=True)


async def posted(bot, message, category_id) -> None:
    """ファイルかリンクが投稿されたら、提出かどうかを聞く。参考画像などは押さなければよい。"""
    if message.attachments or STORAGE.search(message.content):
        ask = await message.channel.send("📎 これは提出ですか？ 参考用なら、そのままで大丈夫です。",
                                         view=buttons(Act("asset_submit", category_id, message.id, "提出する", GREEN)), allowed_mentions=QUIET)
        bot.store.run("INSERT OR IGNORE INTO cards VALUES(?,?,?,?,?)", ask.id, category_id, "ask", message.channel.id, message.channel.id)


# ---- 依頼 ----
@on("asset_order")
async def order(bot, i, category_id, thread_id):
    bot.need_member(i.user, category_id)
    bot.need_repo(category_id)

    async def done(i, v):
        await i.response.defer(ephemeral=True)
        body = "\n\n".join(f"## {t}\n\n{x.strip() or '（未定）'}" for t, x in zip(("ほしいもの・使う場面", "大きさ・形式", "期限", "参考"), v[1:]))
        await topics.preview(bot, i, category_id, thread_id, {
            "title": cut("素材: " + v[0].strip(), 100), "body": body + "\n\n## 完了の条件\n\n- [ ] 採用され、ゲームに取り込まれている",
            "kind": "asset", "areas": [], "role": "", "rest": [], "release": None})
    await i.response.send_modal(Modal("素材の依頼", [
        field("素材の名前", i.channel.name, limit=80), field("ほしいもの・使う場面", long=True, limit=1000, hint="例: 最初の面に出る敵。丸くてかわいい感じ"),
        field("大きさ・形式", required=False, limit=300, hint="絵: 512×512の透過PNG / 音: 10秒でループ / 3D: 5000ポリゴン以下のFBX"),
        field("期限", required=False, limit=100, hint="例: 1月末まで"),
        field("参考（リンクや説明）", long=True, required=False, limit=1000, hint="作品名そのままではなく、参考にしたい点を書く")], done))


# ---- 情報 ----
ORIGINS = {"自作": ("作った人（クレジットに載せる名前）", "使ってよい範囲", "例: このゲームと、その宣伝に使ってよい"),
           "外部": ("作者の名前", "ライセンス・利用条件", "例: CC BY 4.0（作者名を表示すれば商用もよい）"),
           "AI生成": ("使ったツール", "そのツールの利用条件", "例: 商用利用できるプランで作成")}


@on("asset_info")
async def info(bot, i, category_id, thread_id):
    bot.need_member(i.user, category_id)
    await ask_info(bot, i, category_id, thread_id)


async def ask_info(bot, i, category_id, thread_id, then=None) -> None:
    """出どころを選んでもらい、それに合った項目を聞く。"""
    row = get(bot.store, thread_id)
    if not row:
        raise Refuse("#素材 のスレッドの中で使ってください。")
    view = SafeView()

    def choice(origin):
        who, terms, hint = ORIGINS[origin]

        async def pressed(i):
            async def done(i, v):
                name = v[0].strip().lower().replace(" ", "_")
                if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,49}", name):
                    raise Refuse("ファイル名は、半角の英数字と _ - で書いてください（例: enemy_slime）。")
                if bot.store.one("SELECT 1 FROM assets WHERE category_id=? AND name=? AND thread_id<>?", category_id, name, thread_id):
                    raise Refuse(f"`{name}` は、ほかの素材で使われています。")
                url = v[3].strip() if len(v) > 3 else ""
                if origin == "外部" and not re.fullmatch(r"https?://\S+", url):
                    raise Refuse("配布元のページのURLを書いてください。")
                now_ = get(bot.store, thread_id)
                if now_["name"] and now_["name"] != name and now_["status"] in (ADOPTED, MERGED):
                    raise Refuse("もう取り込みを始めているため、ファイル名は変えられません。")
                await i.response.defer(ephemeral=True)
                set_(bot.store, thread_id, name=name, origin=origin, author=v[1].strip(), license=v[2].strip(), url=url)
                await write_list(bot, category_id)
                if then:
                    await then(i)
                else:
                    await say(i, "保存しました。#資料 の「素材一覧」に載ります。")
            fields = [field("ファイル名（半角英数字）", row["name"] or "", limit=50, hint="例: enemy_slime"), field(who, row["author"] or "", limit=100),
                      field(terms, row["license"] or "", limit=300, hint=hint)]
            if origin == "外部":
                fields.append(field("配布元のURL", row["url"] or "", limit=300, hint="https://"))
            await i.response.send_modal(Modal(f"素材の情報（{origin}）", fields, done))
        return pressed
    for origin in ORIGINS:
        view.button(origin, choice(origin), BLUE if origin == row["origin"] else discord.ButtonStyle.secondary)
    await say(i, "この素材の出どころはどれですか？ 公開のときに困らないように、利用条件を残しておきます。", view=view)


# ---- 提出と確認 ----
@on("asset_submit")
async def submit(bot, i, category_id, message_id):
    bot.need_member(i.user, category_id)
    thread, store = i.channel, bot.store
    if not get(store, thread.id):
        raise Refuse("#素材 のスレッドの中で使ってください。")
    if store.one("SELECT 1 FROM asset_versions WHERE message_id=?", message_id):
        raise Refuse("もう提出されています。")
    try:
        message = await thread.fetch_message(message_id)
    except discord.NotFound:
        raise Refuse("元の投稿が消されています。") from None
    names = [a.filename for a in message.attachments]
    link = STORAGE.search(message.content)
    source = [n for n in names if ext(n) in SOURCE]
    usable = [a for a in message.attachments if a.filename not in source]
    kind = kind_of([a.filename for a in usable]) or ("3D" if any(ext(a.filename) == "zip" for a in usable) else None)
    unknown = [a.filename for a in usable if ext(a.filename) != "zip" and not any(ext(a.filename) in e for e in EXT.values())]
    if unknown:
        raise Refuse(f"取り込めない種類のファイルです: {'、'.join(unknown)}\n元データは、Google Driveなどに置いてリンクを貼ってください。")
    if source and not usable:
        raise Refuse(f"{'、'.join(source)} は編集用の元データです。書き出したファイル（PNG、WAV、FBXなど）も一緒に投稿してください。")
    if not usable and not link:
        raise Refuse("ファイルかリンクが見つかりません。")
    await i.response.defer()
    no = store.one("SELECT COUNT(*) AS n FROM asset_versions WHERE thread_id=?", thread.id)["n"] + 1
    store.run("INSERT INTO asset_versions(category_id, thread_id, no, message_id, user_id, link) VALUES(?,?,?,?,?,?)",
                        category_id, thread.id, no, message_id, message.author.id, link.group() if link and not usable else None)
    set_(store, thread.id, status=WAITING, **({"kind": kind} if kind else {}))
    lines = [f"・`{a.filename}`　{f'{a.width}×{a.height}　' if a.width else ''}{size(a.size)}" for a in usable[:10]] or [f"・{link.group()}"]
    if source:
        lines.append(f"（元データの {'、'.join(source)} は、取り込みません）")
    text = f"🎨 **第{no}版が提出されました**（{message.author.display_name}）\n" + "\n".join(lines) + "\n採用すると、この投稿のファイルをすべて取り込みます。"
    issue = store.one("SELECT * FROM issues WHERE category_id=? AND thread_id=? AND state='open'", category_id, thread.id)
    if issue:
        store.set_issue(category_id, issue["number"], status=tracker.REVIEW, active_at=now(), nudged_at=None)
    await i.edit_original_response(content=text[:2000], view=None)
    store.run("DELETE FROM cards WHERE message_id=?", i.message.id)
    await stick.refresh(bot, thread.id, move=True)
    await write_list(bot, category_id)
    await tracker.board(bot, category_id)


def need_version(bot, i, category_id, version_id):
    p = bot.need_member(i.user, category_id)
    v = bot.store.one("SELECT * FROM asset_versions WHERE id=? AND category_id=?", version_id, category_id)
    last = bot.store.one("SELECT MAX(no) AS n FROM asset_versions WHERE thread_id=?", v["thread_id"] if v else 0)["n"]
    if not v:
        raise Refuse("この提出の記録がありません。")
    if v["no"] != last:
        raise Refuse(f"新しい版（第{last}版）があります。そちらで選んでください。")
    return p, v


@on("asset_fix")
async def fix(bot, i, category_id, version_id):
    _, v = need_version(bot, i, category_id, version_id)

    async def done(i, x):
        set_(bot.store, v["thread_id"], status=MAKING)
        bot.store.run("UPDATE issues SET status=? WHERE category_id=? AND thread_id=? AND status=?", tracker.WORKING, category_id, v["thread_id"], tracker.REVIEW)
        await i.response.send_message(f"✏️ <@{v['user_id']}> 第{v['no']}版への意見です（{i.user.display_name}）\n{x[0].strip()}", allowed_mentions=tracker.PING)
        await stick.refresh(bot, v["thread_id"], move=True)
        await write_list(bot, category_id)
    await i.response.send_modal(Modal(f"第{v['no']}版への意見", [
        field("良い点と、直してほしい点", long=True, limit=1500, hint="例: 色がきれい。輪郭をもう少し太くすると、遠くでも見やすそう")], done))


@on("asset_adopt")
async def adopt(bot, i, category_id, version_id):
    p, v = need_version(bot, i, category_id, version_id)
    if v["user_id"] == i.user.id and not bot.is_lead(i.user, p):
        raise Refuse("採用は、作った人とは別の人が押してください。")
    row = get(bot.store, v["thread_id"])
    if row["version_id"] == v["id"]:
        raise Refuse("この版は、もう採用されています。")
    if not row["origin"]:
        return await ask_info(bot, i, category_id, v["thread_id"], then=lambda i: take_in(bot, i, category_id, v))
    await i.response.defer(ephemeral=True, thinking=True)
    await take_in(bot, i, category_id, v)


def plan_files(name: str, kind: str, root: str, files: dict[str, bytes]) -> dict[str, bytes]:
    """置き場所と名前を決める。3Dの複数ファイルは、互いに名前で参照しているので変えない。"""
    base = f"{root}/{FOLDER[kind]}"
    if len(files) == 1:
        (old, data), = files.items()
        return {f"{base}/{name}.{ext(old)}": data}
    if kind == "3D":
        return {f"{base}/{name}/{old}": data for old, data in files.items()}
    return {f"{base}/{name}_{n}.{ext(old)}": data for n, (old, data) in enumerate(files.items(), 1)}


async def take_in(bot, i, category_id, v) -> None:
    p, store, thread_id = bot.need_repo(category_id), bot.store, v["thread_id"]
    async with bot.locks[category_id, "asset"]:
        row = get(store, thread_id)
        if row["version_id"] == v["id"]:
            raise Refuse("この版は、もう採用されています。")
        thread = i.channel
        if v["link"]:
            set_(store, thread_id, status=MANUAL, version_id=v["id"])
            await write_list(bot, category_id)
            await thread.send(f"✅ 第{v['no']}版を採用しました（{i.user.display_name}）。\nリンク先のファイルはボットが取れないので、開発の人が "
                              f"`{bot.settings.get(category_id, 'asset_root')}` に入れてください。名前は `{row['name']}` です。",
                              view=buttons(Act("asset_done", category_id, thread_id, "取り込んだ", GREEN)), allowed_mentions=QUIET)
            await tracker.feed(bot, category_id, f"📦 手で取り込む素材があります: <#{thread_id}>")
            return await say(i, "採用しました。")
        try:
            message = await thread.fetch_message(v["message_id"])
        except discord.NotFound:
            raise Refuse("元の投稿が消されています。もう一度提出してもらってください。") from None
        files = {}
        for a in message.attachments:
            if ext(a.filename) in SOURCE:
                continue
            if a.size > LIMIT:
                raise Refuse(f"{a.filename} は大きすぎます（{LIMIT // 1024 // 1024}MBまで）。")
            data = await a.read()
            if ext(a.filename) == "zip":
                paths = unzip(data, 300, LIMIT * 2)
                top = len({p_.parts[0] for p_ in paths}) == 1 and all(len(p_.parts) > 1 for p_ in paths)   # 全体を包むフォルダは外す
                inside = {"/".join(p_.parts[1:] if top else p_.parts): d for p_, d in paths.items()}
                files.update({n: d for n, d in inside.items() if any(ext(n) in e for e in EXT.values())})
            else:
                files[re.sub(r"[^\w.\- ]", "_", a.filename)] = data
        kind = kind_of(list(files))
        if not kind:
            raise Refuse("取り込めるファイルが入っていません。")
        files = plan_files(row["name"], kind, bot.settings.get(category_id, "asset_root"), files)
        issue = store.one("SELECT * FROM issues WHERE category_id=? AND thread_id=?", category_id, thread_id)
        closes = f"Closes #{issue['number']}" if issue else ""
        lines = [f"- `{path}`（{size(len(data))}）" for path, data in list(files.items())[:50]]
        body = (f"{closes}\n\n## 変わったこと\n\n素材「{row['title']}」の第{v['no']}版を追加します。\n\n" + "\n".join(lines)
                + f"\n\n## 素材の情報\n\n- 出どころ: {row['origin']}\n- 作者・ツール: {row['author']}\n- 利用条件: {row['license']}\n"
                + (f"- 配布元: {row['url']}\n" if row["url"] else "")
                + "\n## 確認方法\n\nゲームの中で、大きさ、向き、音量、色に問題がないか見てください。").strip()
        pr = await bot.github.propose_files(p["repo"], p["base"], BRANCH + row["name"], files, f"素材: {row['name']}（第{v['no']}版）", body)
        set_(store, thread_id, status=ADOPTED, version_id=v["id"], kind=kind, pr=pr["number"], paths="\n".join(list(files)[:50]))
        await write_list(bot, category_id)
        await thread.send(f"✅ 第{v['no']}版を採用しました（{i.user.display_name}）。取り込みのPRを出しました → <{pr['html_url']}>\n"
                          "開発の人がマージすると、ゲームに入ります。", allowed_mentions=QUIET)
    await say(i, "採用しました。")


@on("asset_done")
async def imported(bot, i, category_id, thread_id):
    bot.need_member(i.user, category_id)
    if get(bot.store, thread_id)["status"] != MANUAL:
        raise Refuse("もう終わっています。")
    set_(bot.store, thread_id, status=MERGED)
    await i.response.send_message(f"📦 {i.user.display_name} さんが取り込みました。", allowed_mentions=QUIET)
    await tracker.clear(bot, i)
    await stick.refresh(bot, thread_id)
    await write_list(bot, category_id)
    row = bot.store.one("SELECT * FROM issues WHERE category_id=? AND thread_id=? AND state='open'", category_id, thread_id)
    if row:
        await tracker.report_result(bot, row, {**row, "title": "取り込んだ素材"}, "ゲームの中で、大きさ、向き、音量、色に問題がないか見てください。")


async def merged(bot, category_id, branch: str) -> None:
    """取り込みのPRがマージされたとき。"""
    row = bot.store.one("SELECT * FROM assets WHERE category_id=? AND name=?", category_id, branch.removeprefix(BRANCH))
    if row and row["status"] == ADOPTED:
        set_(bot.store, row["thread_id"], status=MERGED)
        await write_list(bot, category_id)


# ---- 一覧 ----
def problems(store, category_id) -> list[str]:
    """公開の前に直しておきたいこと。"""
    found = []
    for r in store.all("SELECT * FROM assets WHERE category_id=? AND status<>? ORDER BY rowid", category_id, MAKING):
        where = f"<#{r['thread_id']}>"
        if not r["origin"]:
            found.append(f"{where}：出どころと利用条件が未記入です")
        elif r["status"] == WAITING:
            found.append(f"{where}：採用がまだ決まっていません")
        elif r["status"] in (ADOPTED, MANUAL):
            found.append(f"{where}：ゲームへの取り込みがまだです")
        if r["origin"] == "AI生成":
            found.append(f"{where}：AI生成です。提出先の決まり（展示会、ストアなど）を確認してください")
    return found


async def write_list(bot, category_id) -> None:
    rows = [r for r in bot.store.all("SELECT * FROM assets WHERE category_id=? ORDER BY rowid", category_id) if r["status"] != MAKING or r["origin"]]
    lines = ["# 素材一覧", "", "ボットが自動で書いています。直すときは、素材のスレッドの「素材の情報を書く」を使います。"]
    for kind in (*EXT, None):
        some = [r for r in rows if r["kind"] == kind]
        if some:
            lines += ["", f"## {kind or '種類が未定'}", ""]
        for r in some:
            lines.append(f"- **{r['title']}**（`{r['name'] or '名前なし'}`）{r['status']}")
            lines.append(f"  - {r['origin']} / {r['author']} / {r['license']}" + (f" / {r['url']}" if r["url"] else "") if r["origin"] else "  - ⚠️ 出どころと利用条件が未記入")
    credits_ = dict.fromkeys(f"- {r['author']}" + (f"（{r['license']}）{r['url']}" if r["origin"] == "外部" else "")
                             for r in rows if r["origin"] in ("自作", "外部") and r["status"] in (ADOPTED, MANUAL, MERGED))
    if credits_:
        lines += ["", "## クレジットに載せる候補", "", *credits_]
    if await bot.space(category_id).write("docs/素材一覧.md", "\n".join(lines) + "\n", "素材一覧を更新"):
        await bot.sync_docs(category_id)
