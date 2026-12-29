"""チャンネルに固定する案内とボタン。コマンドを覚えなくても、その場所でできることが分かるようにする。"""
import discord

from . import tracker, when
from .store import now
from .text import cut
from .ui import BLUE, GREEN, QUIET, Act, Modal, Refuse, SafeView, buttons, field, on, pick_one, say

PLACES = {}   # 種類 → (案内の文, ボタンを作る処理)


def place(key: str, title: str, text: str):
    """案内を登録する。ボタンは (表示名, 処理の名前, 色) の一覧。"""
    def add(make):
        PLACES[key] = (title, text, make)
        return make
    return add


def channel_of(bot, category_id, key: str):
    if key in ("plan", "progress"):
        return bot.get_channel(bot.store.project(category_id)[f"{key}_ch"] or 0)
    return bot.get_channel(bot.store.place(category_id, key))


async def put(bot, category_id, key: str, move: bool = False) -> None:
    """案内を出すか、書き直す。move なら、いちばん下に出し直す。"""
    channel = channel_of(bot, category_id, key)
    if not channel:
        return
    title, text, make = PLACES[key]
    items, extra = make(bot, category_id)
    embed = discord.Embed(title=title, description=text + (f"\n\n{extra}" if extra else ""))
    view = buttons(*(Act(act, category_id, 0, label, style, row=n // 4) for n, (label, act, style) in enumerate(items)))
    where = {"category_id": category_id, "key": key}
    row = bot.store.one("SELECT * FROM places WHERE category_id=? AND key=?", category_id, key)
    old = channel.get_partial_message(row["panel_msg"]) if row and row["panel_msg"] else None
    if old and (not move or channel.last_message_id == old.id):
        try:
            return await old.edit(embed=embed, view=view)
        except discord.NotFound:
            old = None
    message = await channel.send(embed=embed, view=view, silent=True)
    if not row:
        bot.store.set_place(category_id, key, channel.id)
    bot.store.update("places", where, panel_msg=message.id)
    if old:
        try:
            await old.delete()
        except discord.NotFound:
            pass


async def sink(bot, category_id) -> None:
    """流れて埋もれた案内を、会話が落ち着いてから一番下に出し直す。ピン留めの一覧ではボタンが押せないため。"""
    for row in bot.store.all("SELECT * FROM places WHERE category_id=? AND panel_msg IS NOT NULL", category_id):
        channel = channel_of(bot, category_id, row["key"]) if row["key"] in PLACES else None
        last = channel.last_message_id if channel else None
        if last and last != row["panel_msg"] and discord.utils.snowflake_time(last).timestamp() < now() - 180:
            await put(bot, category_id, row["key"], move=True)


def coming(bot, category_id) -> list[str]:
    """流れて見えなくなりやすい、受付中の投票と次の会議。"""
    from . import stick
    meet = bot.store.one("SELECT * FROM rooms WHERE category_id=? AND kind='meet' AND status='open' AND at>? ORDER BY at", category_id, now() - 3600)
    return stick.open_polls(bot, category_id) + ([f"📋 次の会議: {when.show(meet['at'])} <#{meet['thread_id']}>"] if meet else [])


@place("plan", "💬 企画の相談", "ふだんの相談は、ここにそのまま書いてください。")
def plan_panel(bot, category_id):
    return ([("決まったことを残す", "decide", GREEN), ("投票で決める", "poll_new", BLUE), ("人を追加", "invite", discord.ButtonStyle.secondary),
             ("資料を更新", "docs_new", discord.ButtonStyle.secondary),
             ("この企画の設定", "settings", discord.ButtonStyle.secondary),
             *([("引き継ぎを資料にまとめる", "take_plan", GREEN)] if bot.cfg.ai and any((bot.space(category_id).root / "docs/引き継ぎ").glob("*.md")) else [])],
            "\n".join([*([f"{bot.user.mention} と呼びかけると、Claudeも参加します。"] if bot.cfg.ai else []), *coming(bot, category_id)]))


@place("progress", "📊 進み具合", "作業の状況が自動で流れます。")
def progress_panel(bot, category_id):
    grey = discord.ButtonStyle.secondary
    items = [("Issueを見る・直す", "issues", GREEN), ("PRを見る・マージする", "pulls", GREEN), ("自分の予定", "mine", BLUE), ("作業を選んで担当する", "issue_pick", grey), ("公開予定を足す・直す", "rel_add", grey), ("公開を終える", "rel_end", grey),
             ("素材を確かめる", "asset_check", grey), ("ファイルを使う", "use", grey), ("ファイルを返す", "free", grey)]
    return items + ([("1週間のまとめ", "report", grey)] if bot.cfg.ai else []), "絵やシーンなど、同時に直せないファイルは「ファイルを使う」で知らせてください。"


# ---- #企画 ----
async def record(bot, category_id, text: str, name: str) -> None:
    await bot.space(category_id).decide(text, name)
    await bot.sync_docs(category_id)


@on("decide")
async def decide(bot, i, category_id, _):
    bot.need_member(i.user, category_id)

    async def done(i, v):
        await i.response.defer()
        await i.followup.send(f"📌 決定：{v[0].strip()}（{i.user.display_name}）", allowed_mentions=QUIET)
        await record(bot, category_id, v[0], i.user.display_name)
    await i.response.send_modal(Modal("決まったことを残す", [field("決まったこと", long=True, limit=500, hint="例: 主人公は最初から剣を持っている")], done))


@on("invite")
async def invite(bot, i, category_id, _):
    bot.need_member(i.user, category_id)
    view = SafeView()
    for text, view_only in (("メンバーとして追加", False), ("見るだけで追加", True)):
        menu = discord.ui.UserSelect(placeholder=text)

        async def chosen(i, menu=menu, view_only=view_only):
            await bot.add_member(i, category_id, menu.values[0], view_only)
        menu.callback = chosen
        view.add_item(menu)
    await say(i, "追加する人を選んでください。", view=view)


@on("settings")
async def settings(bot, i, category_id, _):
    from . import admin
    if not admin.allowed(bot, i.user, category_id):
        raise Refuse("まとめ役か管理者だけが使えます。")
    await i.response.send_message(embed=admin.panel_embed(bot, category_id), view=admin.PanelView(bot, category_id), ephemeral=True)


# ---- #進捗 ----
@on("issue_pick")
async def issue_pick(bot, i, category_id, _):
    """まだ担当のいないIssueから選ぶ。GitHubで前から開いていたものも、ここから担当になれる。"""
    bot.need_member(i.user, category_id)
    bot.need_repo(category_id)
    rows = bot.store.all("SELECT * FROM issues WHERE category_id=? AND state='open' AND status='募集中' ORDER BY release IS NULL, number LIMIT 25", category_id)
    if not rows:
        raise Refuse("募集中のIssueはありません。")

    async def done(i, value):
        await tracker.claim(bot, i, category_id, int(value))
    await say(i, "担当するものを選んでください。", view=pick_one("募集中のIssue", {r["number"]: f"#{r['number']} {r['title']}" for r in rows}, done))


@on("report")
async def report(bot, i, category_id, _):
    bot.need_member(i.user, category_id)
    bot.need_repo(category_id)
    await i.response.defer(thinking=True)
    await i.followup.send(cut(await tracker.report(bot, category_id), 1900))


@on("asset_check")
async def asset_check(bot, i, category_id, _):
    bot.need_member(i.user, category_id)
    from . import assets   # 互いに使うため、ここで読み込む
    found = assets.problems(bot.store, category_id)
    await say(i, cut("🎨 **確かめてほしい素材**\n" + "\n".join(f"- {x}" for x in found), 1900) if found else "🎨 漏れは見つかりませんでした。")


@on("use")
async def use(bot, i, category_id, _):
    bot.need_member(i.user, category_id)

    async def done(i, v):
        await i.response.defer()
        await i.followup.send(await used(bot, i, category_id, v[0]), allowed_mentions=QUIET)
    await i.response.send_modal(Modal("ファイルを使う", [field("ファイルかフォルダ", limit=200, hint="例: Assets/Scenes/Title.unity")], done))


async def used(bot, i, category_id, path: str) -> str:
    changed = await tracker.use_file(bot, category_id, i.user, path)
    return (f"🔒 {i.user.display_name} さんが `{path.strip()}` を使用中にしました。終わったら「ファイルを返す」を押してください。"
            + (f"\n⚠️ 作業中のブランチでも変わっています: {'、'.join(changed)}" if changed else ""))


@on("free")
async def free(bot, i, category_id, _):
    bot.need_member(i.user, category_id)
    rows = bot.store.all("SELECT rowid AS id, * FROM uses WHERE category_id=? ORDER BY user_id<>?, path", category_id, i.user.id)
    if not rows:
        raise Refuse("使用中のファイルはありません。")
    paths = {str(r["id"]): r["path"] for r in rows}

    async def done(i, value):
        await i.response.defer(ephemeral=True)
        await tracker.free_file(bot, category_id, i.user, paths[value])
        await tracker.feed(bot, category_id, f"🔓 `{paths[value]}` が空きました。")
        await say(i, "返しました。")
    await say(i, "返すファイルを選んでください。", view=pick_one("使い終わったファイル", {r["id"]: f"{r['path'][-70:]}（{r['name']}）" for r in rows}, done))


@on("rel_add")
async def rel_add(bot, i, category_id, _):
    bot.need_lead(i.user, category_id)
    bot.need_repo(category_id)

    async def done(i, v):
        day = when.parse_day(v[1]).isoformat()
        await i.response.defer()
        await tracker.save_release(bot, category_id, v[0].strip(), day)
        await i.followup.send(f"🚩 **{v[0].strip()}** を **{when.show_day(day)}** に設定しました。Issueは、スレッドの「公開予定」でひも付けられます。", allowed_mentions=QUIET)
    await i.response.send_modal(Modal("公開予定（同じ名前なら日付を変える）", [
        field("名前", limit=50, hint="例: 仮公開、展示会、マスターアップ"), field("日付", limit=20, hint="例: 2/10")], done))


@on("rel_end")
async def rel_end(bot, i, category_id, _):
    bot.need_lead(i.user, category_id)
    names = {str(n): r["name"] for n, r in enumerate(tracker.releases(bot.store, category_id))}
    if not names:
        raise Refuse("公開予定はありません。")

    async def done(i, value):
        await i.response.defer()
        await i.followup.send(await ended(bot, category_id, names[value]), view=buttons(Act("retro_new", category_id, 0, "ふりかえりを始める", BLUE)))
    await say(i, "どの公開が終わりましたか？", view=pick_one("終わった公開", names, done))


async def ended(bot, category_id, name: str) -> str:
    left = await tracker.finish_release(bot, category_id, name)
    text = f"🎉 **{name}** を終わりにしました。おつかれさまでした！"
    if left:
        text += f"\n残っているIssueが{len(left)}件あります。必要なら、次の予定に移してください。\n" + "\n".join(f"- {tracker.link(r, 50)}" for r in left[:10])
    return cut(text, 1900)


@on("rel_mark")
async def rel_mark(bot, i, category_id, number):
    tracker.need_issue(bot, i, category_id, number)
    names = {str(n): r["name"] for n, r in enumerate(tracker.releases(bot.store, category_id)[:24])}
    if not names:
        raise Refuse("まだ公開予定がありません。まとめ役が #進捗 の「公開予定を足す・直す」で登録できます。")

    async def done(i, value):
        await i.response.defer(ephemeral=True)
        await tracker.mark_release(bot, category_id, number, names.get(value))
        await say(i, f"🚩 #{number} を **{names[value]}** に向けたものにしました。" if value in names else f"🚩 #{number} を公開予定から外しました。")
    await say(i, "どの公開に向けたものですか？", view=pick_one("公開予定", {**names, "-": "公開予定から外す"}, done))
