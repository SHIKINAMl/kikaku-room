"""Discordのボタン・選択肢・入力画面。"""
import asyncio
import io
import logging

import discord

from .ai import AIError
from .github import GitHubError
from .text import split

log = logging.getLogger(__name__)
QUIET = discord.AllowedMentions.none()
PING = discord.AllowedMentions(everyone=False, roles=False, users=True)   # 本人への連絡だけ通知する


class Refuse(ValueError):
    """理由を本人だけに見せて止める。"""


async def say(i, text: str, **kw) -> None:
    """押した本人だけに見える返事。"""
    send = i.followup.send if i.response.is_done() else i.response.send_message
    await send(text[:2000], ephemeral=True, **kw)


async def explain_error(i, error: Exception) -> None:
    error = getattr(error, "original", error)
    if isinstance(error, (ValueError, GitHubError, AIError)):
        await say(i, f"⚠️ {error}")
    else:
        log.error("操作に失敗", exc_info=error)
        await say(i, "うまくいきませんでした。ボットのログを確認してください。")


def text_file(text: str, name: str) -> discord.File:
    return discord.File(io.BytesIO(text.encode()), name)


# ---- 再起動しても使えるボタン ----
HANDLERS = {}


def on(name: str):
    """ボタンが押されたときの処理を登録する。処理は (bot, interaction, 企画の番号, もう1つの番号) を受け取る。"""
    def add(func):
        HANDLERS[name] = func
        return func
    return add


class Act(discord.ui.DynamicItem[discord.ui.Button], template=r"kr:(?P<act>[a-z_]+):(?P<a>\d+):(?P<b>\d+)"):
    def __init__(self, act: str, a: int, b: int = 0, label: str = "-", style=discord.ButtonStyle.secondary, row=None):
        self.act, self.a, self.b = act, int(a), int(b)
        super().__init__(discord.ui.Button(label=label[:80], style=style, custom_id=f"kr:{act}:{self.a}:{self.b}", row=row))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["act"], match["a"], match["b"], item.label or "-", item.style)

    async def callback(self, i):
        try:
            await HANDLERS[self.act](i.client, i, self.a, self.b)
        except Exception as e:
            await explain_error(i, e)


def buttons(*items: discord.ui.Item) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for item in items:
        view.add_item(item)
    return view


async def react(message, emoji: str) -> None:
    """受け取った印。付けられなくても、処理は続ける。"""
    try:
        await message.add_reaction(emoji)
    except discord.HTTPException as e:
        log.info("リアクションを付けられません: %s", e)


GREEN, BLUE, RED = discord.ButtonStyle.success, discord.ButtonStyle.primary, discord.ButtonStyle.danger


class SafeView(discord.ui.View):
    """その場だけの画面。失敗したら理由を見せる。"""

    def __init__(self, timeout=600):
        super().__init__(timeout=timeout)

    async def on_error(self, i, error, item):
        await explain_error(i, error)

    def button(self, label, handler, style=discord.ButtonStyle.secondary, row=None):
        item = discord.ui.Button(label=label, style=style, row=row)
        item.callback = handler
        self.add_item(item)
        return self


class Modal(discord.ui.Modal):
    """入力欄を並べた画面。送信すると done(interaction, 値の一覧) を呼ぶ。"""

    def __init__(self, title: str, fields: list[discord.ui.TextInput], done):
        super().__init__(title=title[:45])
        self.fields, self.done = fields, done
        for f in fields:
            self.add_item(f)

    async def on_submit(self, i):
        await self.done(i, [f.value for f in self.fields])

    async def on_error(self, i, error):
        await explain_error(i, error)


def field(label, default="", *, long=False, required=True, limit=4000, hint=""):
    return discord.ui.TextInput(label=label[:45], default=default[:limit] or None, required=required, max_length=limit,
                                placeholder=hint[:100] or None,
                                style=discord.TextStyle.paragraph if long else discord.TextStyle.short)


def pick_one(placeholder: str, options: dict, done, many: bool = False) -> SafeView:
    """{値: 表示} から選ぶ画面。done(interaction, 選んだ値) を呼ぶ。many なら値の一覧を渡す。"""
    options = dict(list(options.items())[:25])
    menu = discord.ui.Select(placeholder=placeholder[:150], max_values=len(options) if many else 1,
                             options=[discord.SelectOption(label=str(v)[:100] or "-", value=str(k)) for k, v in options.items()])

    async def chosen(i):
        await done(i, menu.values if many else menu.values[0])
    menu.callback = chosen
    view = SafeView()
    view.add_item(menu)
    return view


# ---- Claudeからの質問 ----
class QuestionView(SafeView):
    def __init__(self, allowed, question: dict):
        super().__init__(timeout=None)
        self.allowed = allowed
        self.future = asyncio.get_running_loop().create_future()
        options = question["options"]
        self.menu = discord.ui.Select(
            placeholder="選んでください",
            max_values=len(options) if question.get("multiSelect") else 1,
            options=[discord.SelectOption(label=o["label"][:100], value=str(n),
                                          description=(o.get("description") or "")[:100] or None)
                     for n, o in enumerate(options)])

        async def chosen(i):
            await self.finish(i, ", ".join(options[int(v)]["label"] for v in self.menu.values))

        async def write(i):
            async def done(i, values):
                await self.finish(i, values[0].strip())
            await i.response.send_modal(Modal("回答", [field("回答", long=True, limit=1000)], done))
        self.menu.callback = chosen
        self.add_item(self.menu)
        self.button("自由に書く", write, row=1)

    async def interaction_check(self, i):
        if self.allowed(i.user):
            return True
        await say(i, "この操作をする権限がありません。")
        return False

    async def finish(self, i, value):
        if self.future.done():
            raise Refuse("もう回答済みです。")
        self.future.set_result(value)
        self.stop()
        await i.response.edit_message(content=f"{i.message.content}\n➡️ {value}（{i.user.display_name}）"[:2000], view=None,
                                      allowed_mentions=QUIET)


class DiscordUI:
    """agent.UI の Discord 版。"""

    def __init__(self, channel, allowed, wait_minutes: int):
        self.channel, self.allowed, self.wait_seconds = channel, allowed, wait_minutes * 60
        self.last = None

    async def text(self, text):
        for part in split(text):
            self.last = await self.channel.send(part, allowed_mentions=QUIET, suppress_embeds=True)

    async def ask(self, questions):
        answers = {}
        for q in questions:
            view = QuestionView(self.allowed, q)
            listing = "\n".join(f"- **{o['label']}**：{o.get('description', '')}" for o in q["options"])
            message = await self.channel.send(f"❓ **{q['question']}**\n{listing}"[:1900], view=view, allowed_mentions=QUIET)
            try:
                answers[q["question"]] = await asyncio.wait_for(view.future, self.wait_seconds)
            except TimeoutError:
                view.stop()
                await message.edit(content=f"{message.content}\n⌛ 締め切りました"[:2000], view=None)
                return None
        return answers
