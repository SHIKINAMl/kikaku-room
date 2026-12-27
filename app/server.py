"""サーバーに入ったときの準備。共通のチャンネル、ロール、権限、案内を作る。

新しく入った人は、管理者が承認するまで「はじめに」しか見えない。
もとからあるチャンネルは変えない。@everyone の権限は、作ったばかりで持ち主しかいないサーバーでだけ自動で絞り、
すでに人がいるサーバーでは、管理者がボタンを押したときだけ絞る（使っている人を急に締め出さないため）。
"""
import logging
from datetime import timedelta

import discord
from discord import app_commands

from . import desk
from .store import now
from .text import cut
from .ui import GREEN, QUIET, RED, Act, Modal, Refuse, SafeView, buttons, field, on, say

log = logging.getLogger(__name__)
# 承認されていない人（@everyone）から外す権限
STRICT = ("view_channel", "send_messages", "send_messages_in_threads", "create_public_threads", "create_private_threads",
          "embed_links", "attach_files", "create_instant_invite", "mention_everyone")
WAIT, OK, NO, GONE = "承認待ち", "承認", "保留", "退出"
TEXT = """# {server}へようこそ
ここは、企画の相談から開発、素材づくりまでを進める場所です。

**はじめに**
1. 参加したい企画の人に「追加して」と伝える
2. #役割分担 で「自己申告」を書く
3. GitHubを使う人は、#掲示板 の「GitHubの名前を登録」を押す

コマンドを覚える必要はありません。各チャンネルのボタンから使えます。

**困ったとき、思いついたとき**
- 不具合を見つけた → #バグ報告
- 提案や仕様の相談 → #議論
- 絵・音・3Dの依頼と提出 → #素材
- 今の状況や自分の予定を知りたい → #進捗、#掲示板
- 会議の日時と議事録 → #会議
- 企画にする前の思いつき → #アイデア箱

**お願い**
- 作業を始める前に「自分がやる」を押す
- 途中でも、1日1回は状況を共有する
- 会話は {bot} を通じてAIに送られることがあります。個人情報やパスワードは書かない"""


async def prepare(bot, guild, owner=None, again: bool = False) -> None:
    """足りないものだけを作る。again でなければ、一度終わったあとは何もしない（消されたものを勝手に作り直さない）。"""
    from . import admin
    store, O = bot.store, discord.PermissionOverwrite
    async with bot.locks[0, "server"]:
        if store.meta("prepared") and not again:
            return
        # ロール
        given = {}
        for key, name in (("member_role", "メンバー"), ("admin_role", "企画ルーム管理者")):
            role = guild.get_role(int(store.meta(key) or 0))
            if not role:
                # 招待リンクを作れるのは管理者だけにする
                invite = key == "admin_role" and guild.me.guild_permissions.create_instant_invite
                role = await guild.create_role(name=name, permissions=discord.Permissions(create_instant_invite=invite))
                store.meta(key, role.id)
                if owner:
                    await owner.add_roles(role)
            given[key] = role
        member, manager = given["member_role"], given["admin_role"]

        # 権限の型
        see = dict(view_channel=True, read_message_history=True, send_messages=False, send_messages_in_threads=False,
                   create_public_threads=False, create_private_threads=False)
        talk = {**see, "send_messages": True, "send_messages_in_threads": True, "create_public_threads": True, "attach_files": True, "embed_links": True}
        me = O(view_channel=True, send_messages=True, send_messages_in_threads=True, create_public_threads=True,
               manage_threads=True, embed_links=True, attach_files=True, read_message_history=True)
        hidden = {guild.default_role: O(view_channel=False), guild.me: me}
        rules = {
            "public": {guild.default_role: O(**see), guild.me: me},                         # 全員が読める
            "read": {**hidden, member: O(**see), manager: O(**see)},                        # メンバーが読める
            "news": {**hidden, member: O(**see), manager: O(**talk)},                       # 管理者が書き、メンバーが読む
            "talk": {**hidden, member: O(**talk), manager: O(**talk)},                      # メンバーが書ける
            "panel": {**hidden, member: O(**{**talk, "send_messages": False, "create_public_threads": False}), manager: O(**talk)},   # ボタンとスレッドだけ使う
            "voice": {guild.default_role: O(view_channel=False), guild.me: O(view_channel=True), member: O(view_channel=True), manager: O(view_channel=True)},
            "admin": {**hidden, manager: O(**see)},                                         # 管理者だけが見える
        }

        async def have(key, make):
            channel = bot.get_channel(int(store.meta(key) or 0))
            if not channel:
                channel = await make()
                store.meta(key, channel.id)
            return channel

        # チャンネル
        await have("welcome_ch", lambda: guild.create_text_channel("はじめに", topic="このサーバーの使い方（閲覧専用）", position=0, overwrites=rules["public"]))
        common = await have("common_category", lambda: guild.create_category("共通", overwrites=rules["talk"]))
        for key, name, topic, kind in (("news_ch", "お知らせ", "全員に伝えたいこと（管理者が書き込みます）", "news"),
                                       ("lounge_ch", "雑談", "企画に関係なく、自由に話す場所", "talk"),
                                       ("help_ch", "質問", "使い方や困ったことを聞く場所", "talk"),
                                       ("board", "掲示板", "募集、締め切り、休み、自分の予定。ボタンから使ってください。", "panel"),
                                       ("idea", "アイデア箱", "思いつきを1行でどうぞ", "talk"),
                                       ("shelf", "参考資料", "リンクや作品を、#タグ を付けて残す場所", "talk"),
                                       ("shared_ch", "共通資料", "全企画に共通のルールとスキル（閲覧専用）", "read")):
            if key in desk.PLACES:
                if not bot.get_channel(store.place(0, key)):
                    store.set_place(0, key, (await common.create_text_channel(name, topic=topic, overwrites=rules[kind])).id)
                await desk.put(bot, 0, key)
            else:
                await have(key, lambda: common.create_text_channel(name, topic=topic, overwrites=rules[kind]))
        await have("voice_ch", lambda: common.create_voice_channel("作業通話", overwrites=rules["voice"]))
        private = await have("admin_category", lambda: guild.create_category("企画ルーム管理", overwrites=rules["admin"]))
        for key, name, topic in (("requests_ch", "参加申請", "新しく入った人の承認（管理者だけに表示）"),
                                 ("settings_ch", "設定", "全企画に共通の設定（管理者だけに表示）"),
                                 ("history_ch", "変更履歴", "設定やルールの変更の記録（管理者だけに表示）")):
            await have(key, lambda: private.create_text_channel(name, topic=topic, overwrites=rules["admin"]))
        await write_welcome(bot, guild)
        await admin.refresh_panel(bot)
        await bot.sync_common()
        if not store.meta("prepared"):
            others = [m for m in guild.members if not m.bot and m.id != guild.owner_id]
            if not others:
                await lock(bot, guild)
            else:
                await private_note(bot, f"👥 すでに{len(others)}人が参加しているので、サーバー全体の権限はまだ変えていません。\n"
                                   "厳しくすると、「メンバー」のロールがない人は「はじめに」と、個別に許可されたチャンネル以外が見えなくなります。"
                                   "先に、今いる人へ「メンバー」のロールを付けてください。", buttons(Act("lock", 0, 0, "全体の権限を厳しくする", RED)))
            store.meta("prepared", now())


async def try_prepare(bot, guild) -> None:
    """参加したときに自動で行う。サーバーの持ち主を最初の管理者にする。"""
    if bot.store.meta("prepared"):
        return
    try:
        await prepare(bot, guild, guild.get_member(guild.owner_id) or await guild.fetch_member(guild.owner_id))
        log.info("共通のチャンネルとロールを作りました。")
    except discord.HTTPException as e:
        log.warning("共通のチャンネルを作り切れませんでした。ボットの権限を確認し、Discordで /setup を実行してください。（%s）", e)


# ---- サーバー全体の権限 ----
async def lock(bot, guild) -> list[str]:
    """@everyone から見る・書く・招待する権限を外す。変えられなかったものの名前を返す。"""
    own = guild.self_role.permissions if guild.self_role else discord.Permissions.none()
    able = [k for k in STRICT if getattr(own, k)]
    before = guild.default_role.permissions
    if bot.store.meta("everyone_before") is None:
        bot.store.meta("everyone_before", before.value)
    after = discord.Permissions(before.value)
    after.update(**dict.fromkeys(able, False))
    if after != before:
        await guild.default_role.edit(permissions=after, reason="承認されていない人の権限を絞る")
    bot.store.meta("locked", 1)
    await private_note(bot, "🔒 **サーバー全体の権限を厳しくしました。** 承認されていない人は「はじめに」しか見えず、招待リンクも作れません。\n"
                       "もとからあるチャンネルをメンバーに見せるときは、そのチャンネルの権限に「メンバー」を追加してください。",
                       buttons(Act("unlock", 0, 0, "元に戻す")))
    return [k for k in STRICT if k not in able]


async def private_note(bot, text: str, view=None) -> None:
    if channel := bot.get_channel(int(bot.store.meta("requests_ch") or 0)):
        await channel.send(text[:2000], allowed_mentions=QUIET, **({"view": view} if view else {}))


def need_admin(bot, i) -> None:
    if not bot.is_admin(i.user):
        raise Refuse("管理者だけが使えます。")


@on("lock")
async def lock_button(bot, i, _a, _b):
    need_admin(bot, i)
    role_id = int(bot.store.meta("member_role") or 0)
    out = [m.display_name for m in i.guild.members if not m.bot and m.id != i.guild.owner_id and not bot.has_role(m, role_id)]

    async def go(i):
        need_admin(bot, i)
        await i.response.defer(ephemeral=True)
        left = await lock(bot, i.guild)
        await say(i, "厳しくしました。" + ("\n一部の権限は変えられませんでした。設定チェックで出る招待URLから、ボットを入れ直してください。" if left else ""))
    await say(i, (f"「メンバー」のロールがない{len(out)}人は、多くのチャンネルが見えなくなります: {cut('、'.join(out), 500)}\n" if out else "")
              + "サーバー全体の権限を厳しくしますか？", view=SafeView().button("厳しくする", go, RED))


@on("unlock")
async def unlock(bot, i, _a, _b):
    need_admin(bot, i)
    before = bot.store.meta("everyone_before")
    if before is None or bot.store.meta("locked") != "1":
        raise Refuse("元に戻すものはありません。")
    await i.response.defer(ephemeral=True)
    old, new = discord.Permissions(int(before)), discord.Permissions(i.guild.default_role.permissions.value)
    new.update(**{k: getattr(old, k) for k in STRICT if getattr(i.guild.self_role.permissions, k)})
    await i.guild.default_role.edit(permissions=new, reason="権限を元に戻す")
    bot.store.meta("locked", 0)
    await say(i, "元に戻しました。")


# ---- 新しく入った人 ----
async def arrived(bot, member) -> None:
    """入った人を承認待ちにして、管理者に知らせる。"""
    if not bot.store.meta("prepared"):
        return
    if member.bot:
        return await private_note(bot, f"🤖 ボット **{discord.utils.escape_markdown(member.display_name)}** が追加されました。心当たりがなければ外してください。")
    bot.store.run("REPLACE INTO joins(user_id, name) VALUES(?,?)", member.id, member.display_name)
    if bot.settings.get(0, "join") == "approve":
        await request_card(bot, member)


async def catch_up(bot, guild) -> None:
    """ボットが止まっている間に入った人も、承認待ちにする。"""
    since = int(bot.store.meta("prepared") or 0)
    for m in guild.members:
        if since and m.id != guild.owner_id and m.joined_at and m.joined_at.timestamp() > since \
                and not bot.store.one("SELECT 1 FROM joins WHERE user_id=?", m.id) and not m.bot:
            await arrived(bot, m)


async def request_card(bot, member) -> None:
    store = bot.store
    row = store.one("SELECT * FROM joins WHERE user_id=?", member.id)
    channel = bot.get_channel(int(store.meta("requests_ch") or 0))
    if not channel:
        return
    age = discord.utils.utcnow() - member.created_at
    text = (f"🚪 **参加の申請**　{member.mention}（{discord.utils.escape_markdown(member.display_name)}）\n"
            f"アカウント作成: {discord.utils.format_dt(member.created_at, 'D')}")
    if age < timedelta(days=30):
        text += "\n⚠️ 作られてから30日たっていないアカウントです。本人か確かめてください。"
    text += f"\n本人から: {discord.utils.escape_markdown(cut(row['note'], 500)) or '（まだ書いていません）'}"
    view = buttons(Act("approve", 0, member.id, "承認する", GREEN), Act("hold", 0, member.id, "承認しない"))
    try:
        await channel.get_partial_message(row["msg_id"] or 0).edit(content=text, view=view, allowed_mentions=QUIET)
    except discord.NotFound:
        message = await channel.send(text, view=view, allowed_mentions=QUIET)
        store.update("joins", {"user_id": member.id}, msg_id=message.id)


async def left(bot, member) -> None:
    row = bot.store.one("SELECT * FROM joins WHERE user_id=?", member.id)
    if row and row["status"] == WAIT and row["msg_id"] and (channel := bot.get_channel(int(bot.store.meta("requests_ch") or 0))):
        try:
            await channel.get_partial_message(row["msg_id"]).edit(
                content=f"🚪 {discord.utils.escape_markdown(row['name'])} さんは、承認の前に退出しました。", view=None)
        except discord.NotFound:
            pass
    # 入り直したときは、もう一度承認が必要
    bot.store.run("UPDATE joins SET status=?, note='', msg_id=NULL WHERE user_id=?", GONE, member.id)


async def judge(bot, i, user_id: int, status: str) -> None:
    need_admin(bot, i)
    row = bot.store.one("SELECT * FROM joins WHERE user_id=?", user_id)
    if not row or row["status"] == GONE:
        raise Refuse("この人は、もうサーバーにいません。")
    if row["status"] == OK:
        raise Refuse("もう承認されています。")
    await i.response.defer()
    name = discord.utils.escape_markdown(row["name"])
    if status == OK:
        member = i.guild.get_member(user_id) or await i.guild.fetch_member(user_id)
        await member.add_roles(i.guild.get_role(int(bot.store.meta("member_role"))))
        text = f"✅ <@{user_id}>（{name}）を承認しました（{i.user.display_name}）"
        if lounge := bot.get_channel(int(bot.store.meta("lounge_ch") or 0)):
            await lounge.send(f"👋 <@{user_id}> さんが参加しました。", allowed_mentions=QUIET)
    else:
        text = (f"⛔ <@{user_id}>（{name}）は承認していません（{i.user.display_name}）\n「はじめに」以外は見えません。"
                "サーバーから外すときは、Discordのメンバー一覧から行ってください。")
    bot.store.update("joins", {"user_id": user_id}, status=status)
    view = buttons(Act("approve", 0, user_id, "やっぱり承認する")) if status == NO else None
    await i.edit_original_response(content=text, view=view, allowed_mentions=QUIET)


@on("approve")
async def approve(bot, i, _, user_id):
    await judge(bot, i, user_id, OK)


@on("hold")
async def hold(bot, i, _, user_id):
    await judge(bot, i, user_id, NO)


async def write_welcome(bot, guild) -> None:
    """「はじめに」の案内を出すか、書き直す。"""
    store, free = bot.store, bot.settings.get(0, "join") == "button"
    channel = bot.get_channel(int(store.meta("welcome_ch") or 0))
    if not channel:
        return
    text = (store.meta("welcome_text") or TEXT).replace("{server}", guild.name).replace("{bot}", bot.user.mention)[:1900]
    text += ("\n\n**👇 最初に「メンバーになる」を押すと、共通のチャンネルが見えるようになります。**" if free else
             "\n\n**👇 最初に「参加を申請する」から、名前と参加の目的を送ってください。管理者が承認すると、ほかのチャンネルが見えるようになります。**")
    view = buttons(Act("join", 0, 0, "メンバーになる" if free else "参加を申請する", GREEN))
    try:
        await channel.get_partial_message(int(store.meta("welcome_msg") or 0)).edit(content=text, view=view, allowed_mentions=QUIET)
    except discord.NotFound:
        message = await channel.send(text, view=view, allowed_mentions=QUIET)
        store.meta("welcome_msg", message.id)


@on("join")
async def join(bot, i, _a, _b):
    store, role = bot.store, i.guild.get_role(int(bot.store.meta("member_role") or 0))
    if not role:
        raise Refuse("準備がまだ終わっていません。管理者に `/setup` を頼んでください。")
    if bot.has_role(i.user, role.id):
        raise Refuse("もうメンバーになっています。")
    if bot.settings.get(0, "join") == "button":
        await i.response.defer(ephemeral=True)
        await i.user.add_roles(role)
        store.run("INSERT OR IGNORE INTO joins(user_id, name) VALUES(?,?)", i.user.id, i.user.display_name)
        store.update("joins", {"user_id": i.user.id}, status=OK)
        return await say(i, "メンバーになりました。企画に入るときは、その企画の人に「追加して」と伝えてください。")
    row = store.one("SELECT * FROM joins WHERE user_id=?", i.user.id)
    if row and row["status"] == NO:
        raise Refuse("参加は承認されていません。管理者に直接確認してください。")

    async def done(i, v):
        await i.response.defer(ephemeral=True)
        store.run("INSERT OR IGNORE INTO joins(user_id, name) VALUES(?,?)", i.user.id, i.user.display_name)
        store.update("joins", {"user_id": i.user.id}, name=i.user.display_name, status=WAIT, note=f"{v[0].strip()} / {v[1].strip()}")
        await request_card(bot, i.user)
        await say(i, "申請を送りました。承認されるまでお待ちください。")
    await i.response.send_modal(Modal("参加の申請（管理者だけに見えます）", [
        field("呼ばれている名前", limit=50), field("参加の目的・だれの紹介か", limit=300, hint="例: 〇〇さんの紹介。音を担当します")], done))


def register(bot) -> None:
    @bot.tree.command(name="welcome", description="「はじめに」の案内文を変える（管理者用）")
    @app_commands.guild_only()
    async def welcome(i: discord.Interaction):
        if not bot.is_admin(i.user):
            raise Refuse("この操作をする権限がありません。")

        async def done(i, v):
            await i.response.defer(ephemeral=True)
            bot.store.meta("welcome_text", v[0].strip())   # 空なら最初の文に戻る
            await write_welcome(bot, i.guild)
            await say(i, f"変更しました → <#{bot.store.meta('welcome_ch')}>")
        await i.response.send_modal(Modal("「はじめに」の案内文", [field(
            "案内文（空にすると最初の文に戻る）", bot.store.meta("welcome_text") or TEXT, long=True, required=False, limit=1800,
            hint="{server} はサーバー名、{bot} はボットの名前に置き換わります")], done))
