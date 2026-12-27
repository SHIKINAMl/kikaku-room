"""Discordのボタン・選択肢・投稿。"""
import asyncio
import io
import json
import time

import discord

from .agent import Decision
from .text import code, edit_preview, short_path, split

QUIET = discord.AllowedMentions.none()


def text_file(text: str, name: str) -> discord.File:
    return discord.File(io.BytesIO(text.encode()), name)


class Guarded(discord.ui.View):
    """決まった人だけが押せるボタン群。"""

    def __init__(self, allowed):
        super().__init__(timeout=None)
        self.allowed = allowed
        self.future = asyncio.get_running_loop().create_future()

    async def interaction_check(self, interaction):
        if self.allowed(interaction.user):
            return True
        await interaction.response.send_message("この操作をする権限がありません。", ephemeral=True)
        return False

    async def finish(self, interaction, value, label):
        if self.future.done():
            await interaction.response.send_message("もう回答済みです。", ephemeral=True)
            return
        self.future.set_result(value)
        self.stop()
        content = f"{interaction.message.content}\n{label}（{interaction.user.display_name}）"
        await interaction.response.edit_message(content=content[:2000], view=None, allowed_mentions=QUIET)


class TextModal(discord.ui.Modal):
    def __init__(self, title, label, done, required=True):
        super().__init__(title=title)
        self.done = done
        self.field = discord.ui.TextInput(label=label, style=discord.TextStyle.paragraph,
                                          required=required, max_length=1000)
        self.add_item(self.field)

    async def on_submit(self, interaction):
        await self.done(interaction, self.field.value.strip())


class ApprovalView(Guarded):
    def __init__(self, allowed, can_always: bool):
        super().__init__(allowed)
        if not can_always:
            self.remove_item(self.always)

    @discord.ui.button(label="許可", style=discord.ButtonStyle.success)
    async def once(self, interaction, _):
        await self.finish(interaction, Decision("once"), "✅ 許可")

    @discord.ui.button(label="この作業中は許可", style=discord.ButtonStyle.primary)
    async def always(self, interaction, _):
        await self.finish(interaction, Decision("always"), "✅ この作業中は許可")

    @discord.ui.button(label="拒否", style=discord.ButtonStyle.danger)
    async def deny(self, interaction, _):
        async def done(i, reason):
            await self.finish(i, Decision("deny", reason), f"⛔ 拒否{'：' + reason if reason else ''}")
        await interaction.response.send_modal(TextModal("拒否", "理由や、代わりにしてほしいこと（任意）", done, False))


class QuestionView(Guarded):
    def __init__(self, allowed, question: dict):
        super().__init__(allowed)
        options = question["options"]
        self.menu = discord.ui.Select(
            placeholder="選んでください",
            max_values=len(options) if question.get("multiSelect") else 1,
            options=[discord.SelectOption(label=o["label"][:100], value=str(n),
                                          description=(o.get("description") or "")[:100] or None)
                     for n, o in enumerate(options)])

        async def chosen(interaction):
            labels = [options[int(v)]["label"] for v in self.menu.values]
            await self.finish(interaction, ", ".join(labels), "➡️ " + "、".join(labels))
        self.menu.callback = chosen
        self.add_item(self.menu)

    @discord.ui.button(label="自由に書く", style=discord.ButtonStyle.secondary, row=1)
    async def other(self, interaction, _):
        async def done(i, value):
            await self.finish(i, value, f"➡️ {value}")
        await interaction.response.send_modal(TextModal("回答", "回答", done))


class StopView(discord.ui.View):
    def __init__(self, allowed, on_stop):
        super().__init__(timeout=None)
        self.allowed, self.on_stop = allowed, on_stop

    @discord.ui.button(label="停止", emoji="⏹️", style=discord.ButtonStyle.secondary)
    async def halt(self, interaction, _):
        if not self.allowed(interaction.user):
            await interaction.response.send_message("この操作をする権限がありません。", ephemeral=True)
            return
        await interaction.response.send_message(f"⏹️ {interaction.user.display_name} が停止しました。",
                                                allowed_mentions=QUIET)
        await self.on_stop()


class DiscordUI:
    """agent.UI の Discord 版。"""

    def __init__(self, channel, root, allowed, wait_minutes: int, out_channel=None):
        self.channel, self.root, self.allowed = channel, root, allowed
        self.wait_seconds, self.out_channel = wait_minutes * 60, out_channel
        self.share_limit = channel.guild.filesize_limit
        self.stopped: asyncio.Event | None = None
        self.panel = None
        self._last_edit = 0.0

    async def begin(self, turn) -> None:
        self.stopped = turn.stopped
        self.panel = await self.channel.send("🔧 作業を始めます", view=StopView(self.allowed, turn.stop))

    async def end(self, text: str) -> None:
        if self.panel:
            await self._edit(self.panel, content=text[:1900], view=None)

    @staticmethod
    async def _edit(message, **kw):
        try:
            await message.edit(allowed_mentions=QUIET, **kw)
        except discord.HTTPException:
            pass

    async def text(self, text):
        for part in split(text):
            await self.channel.send(part, allowed_mentions=QUIET, suppress_embeds=True)

    async def status(self, text):
        # Discordの回数制限を避けるため、更新は3秒に1回まで
        if self.panel and time.monotonic() - self._last_edit > 3:
            self._last_edit = time.monotonic()
            await self._edit(self.panel, content=f"🔧 {text}")

    async def _wait(self, view, message):
        """返事・停止・時間切れのどれかを待つ。"""
        stop = asyncio.create_task(self.stopped.wait())
        try:
            await asyncio.wait({view.future, stop}, timeout=self.wait_seconds,
                               return_when=asyncio.FIRST_COMPLETED)
        finally:
            stop.cancel()
        if view.future.done():
            return view.future.result()
        view.future.cancel()
        view.stop()
        await self._edit(message, content=f"{message.content}\n⌛ 締め切りました"[:2000], view=None)
        return None

    async def approve(self, tool, data, reason):
        files = []
        if tool in ("Edit", "Write"):
            body, lang = edit_preview(tool, data, self.root), "diff"
            title = f"📝 `{short_path(data.get('file_path', ''), self.root)}` を{'編集' if tool == 'Edit' else '保存'}してもいいですか？"
        elif tool == "Bash":
            body, lang = data.get("command", ""), "bash"
            title = f"💻 コマンドを実行してもいいですか？ {(data.get('description') or '')[:200]}"
        elif tool == "ExitPlanMode":
            body, lang = data.get("plan", ""), "md"
            title = "🗺️ この計画で進めてもいいですか？"
        else:
            body, lang = json.dumps(data, ensure_ascii=False, indent=2), "json"
            title = f"🔐 {tool} を使ってもいいですか？"
        if reason:
            title += f"\n-# {reason[:200]}"
        shown = code(body, lang)
        if len(title) + len(shown) > 1700:
            files = [text_file(body, f"確認.{lang if lang != 'bash' else 'sh'}")]
            shown = code(body[:900] + "\n…", lang) + "\n**続きがあります。全文は添付を確認してください。**"
        view = ApprovalView(self.allowed, can_always=tool != "ExitPlanMode")
        message = await self.channel.send(f"{title[:600]}\n{shown}", view=view, files=files, allowed_mentions=QUIET)
        return await self._wait(view, message) or Decision("timeout")

    async def ask(self, questions):
        answers = {}
        for q in questions:
            view = QuestionView(self.allowed, q)
            listing = "\n".join(f"- **{o['label']}**：{o.get('description', '')}" for o in q["options"])
            message = await self.channel.send(f"❓ **{q['question']}**\n{listing}"[:1900], view=view,
                                              allowed_mentions=QUIET)
            answer = await self._wait(view, message)
            if answer is None:
                return None
            answers[q["question"]] = answer
        return answers

    async def share(self, path, caption, final):
        await self.channel.send(f"📎 {caption or path.name}"[:1900], file=discord.File(path), allowed_mentions=QUIET)
        if final and self.out_channel:
            await self.out_channel.send(f"📦 {caption or path.name}"[:1900], file=discord.File(path),
                                        allowed_mentions=QUIET)


def change_message(change, heading: str) -> dict:
    """変更点のまとめ。短ければ本文、長ければ添付。"""
    names = [f"`{p}` +{a} −{d}" for a, d, p in change.files]
    listing = "\n".join(names[:12]) + (f"\nほか {len(names) - 12} 件" if len(names) > 12 else "")
    content = f"{heading}\n{listing}"[:1500]
    shown = code(change.diff, "diff")
    if len(content) + len(shown) <= 1900:
        return {"content": f"{content}\n{shown}", "allowed_mentions": QUIET}
    return {"content": content, "file": text_file(change.diff, "変更点.diff"), "allowed_mentions": QUIET}
