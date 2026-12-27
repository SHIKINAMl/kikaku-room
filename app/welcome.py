"""サーバーに入ったときに作る、案内のチャンネル。"""
import logging

import discord
from discord import app_commands

from .ui import QUIET, Modal, Refuse, field, say

log = logging.getLogger(__name__)
TEXT = """# {server}へようこそ
ここは、企画の相談から開発、素材づくりまでを進める場所です。

**はじめに**
1. 参加する企画のメンバーに `/invite` で追加してもらう
2. #役割分担 で「自己申告」を書く
3. GitHubを使う人は `/github 自分の名前` で登録する

**困ったとき、思いついたとき**
- 不具合を見つけた → #バグ報告
- 提案や仕様の相談 → #議論
- 絵・音・3Dの依頼と提出 → #素材
- 今の状況を知りたい → #進捗

**お願い**
- 作業を始める前に「自分がやる」を押す
- 途中でも、1日1回は状況を共有する
- 会話は {bot} を通じてAIに送られることがあります。個人情報やパスワードは書かない"""


def text_for(bot, guild) -> str:
    text = bot.store.meta("welcome_text") or TEXT
    return text.replace("{server}", guild.name).replace("{bot}", bot.user.mention)[:2000]


async def post(bot, guild, again: bool = False) -> None:
    """案内を出す。again でなければ、一度出したあとは何もしない（消されたチャンネルを勝手に作り直さない）。"""
    async with bot.locks[0, "welcome"]:
        store = bot.store
        if store.meta("welcome_ch") and not again:
            return
        channel = bot.get_channel(int(store.meta("welcome_ch") or 0))
        if not channel:
            O = discord.PermissionOverwrite
            channel = await guild.create_text_channel("はじめに", topic="このサーバーの使い方（閲覧専用）", position=0, overwrites={
                guild.default_role: O(view_channel=True, read_message_history=True, send_messages=False, create_public_threads=False,
                                      create_private_threads=False, send_messages_in_threads=False),
                guild.me: O(view_channel=True, send_messages=True, read_message_history=True, embed_links=True, attach_files=True)})
            store.meta("welcome_ch", channel.id)
        try:
            await channel.get_partial_message(int(store.meta("welcome_msg") or 0)).edit(content=text_for(bot, guild), allowed_mentions=QUIET)
        except discord.NotFound:
            store.meta("welcome_msg", (await channel.send(text_for(bot, guild), allowed_mentions=QUIET)).id)


async def try_post(bot, guild) -> None:
    try:
        await post(bot, guild)
    except discord.HTTPException as e:
        log.warning("案内のチャンネルを作れませんでした。ボットの権限を確認し、/setup を実行してください。（%s）", e)


def register(bot) -> None:
    @bot.tree.command(name="welcome", description="「はじめに」の案内文を変える（管理者用）")
    @app_commands.guild_only()
    async def welcome(i: discord.Interaction):
        if not bot.is_admin(i.user):
            raise Refuse("この操作をする権限がありません。")

        async def done(i, v):
            await i.response.defer(ephemeral=True)
            bot.store.meta("welcome_text", v[0].strip())   # 空なら最初の文に戻る
            await post(bot, i.guild, again=True)
            await say(i, f"変更しました → <#{bot.store.meta('welcome_ch')}>")
        await i.response.send_modal(Modal("「はじめに」の案内文", [field(
            "案内文（空にすると最初の文に戻る）", bot.store.meta("welcome_text") or TEXT, long=True, required=False, limit=1800,
            hint="{server} はサーバー名、{bot} はボットの名前に置き換わります")], done))
