"""管理用のカテゴリ・設定パネル・共通ルール・スキルの画面。"""
import json
import logging

import discord
from discord import app_commands

from .common import make_skill, read_upload
from .settings import COMMON, SPECS, clean
from .ui import QUIET

log = logging.getLogger(__name__)
HERE = "共通に合わせる"


def skills_for(bot, scope: int) -> list[str]:
    off = json.loads(bot.settings.own(scope, "skills_off") or "[]")
    return [n for n in bot.common.skills() if n not in off]


def panel_embed(bot, scope: int) -> discord.Embed:
    s, common = bot.settings, scope == COMMON
    title = "⚙️ 共通の設定" if common else f"⚙️ {bot.store.project(scope)['name']} の設定"
    embed = discord.Embed(title=title, description="変えたい項目を選んでください。"
                          + ("企画ごとの設定があれば、そちらが優先されます。" if common else "🔸はこの企画だけの設定です。"))
    for key in s.keys(scope):
        mark = "" if common or s.own(scope, key) is None else "🔸"
        embed.add_field(name=mark + SPECS[key].label, value=s.show(scope, key)[:1000])
    embed.add_field(name="スキル", value="、".join(skills_for(bot, scope))[:1000] or "なし", inline=False)
    return embed


def allowed(bot, user, scope: int, admin: bool = False) -> bool:
    if bot.is_admin(user):
        return True
    p = bot.store.project(scope) if scope != COMMON else None
    return bool(p) and not admin and not p["archived"] and bot.is_dev(user, p)


async def refuse(i, text="この操作をする権限がありません。"):
    send = i.followup.send if i.response.is_done() else i.response.send_message
    await send(text, ephemeral=True)


async def changed(bot, i, scope: int, what: str, edit: bool = False) -> None:
    """変更後の表示、パネルの更新、履歴への記録をまとめて行う。"""
    embed = panel_embed(bot, scope)
    if edit:
        await i.response.edit_message(content="変更しました。", embed=embed, view=None)
    elif i.response.is_done():
        await i.followup.send("変更しました。", embed=embed, ephemeral=True)
    else:
        await i.response.send_message("変更しました。", embed=embed, ephemeral=True)
    where = "共通" if scope == COMMON else bot.store.project(scope)["name"]
    try:
        if channel := bot.get_channel(int(bot.store.meta("history_ch") or 0)):
            await channel.send(f"🕘 **{where}**　{what}（{i.user.display_name}）"[:1900], allowed_mentions=QUIET)
        if scope == COMMON:
            await refresh_panel(bot)
    except discord.HTTPException:
        log.exception("管理チャンネルの更新に失敗")


async def refresh_panel(bot) -> None:
    channel = bot.get_channel(int(bot.store.meta("settings_ch") or 0))
    if not channel:
        return
    view = PanelView(bot, COMMON)
    try:
        await channel.get_partial_message(int(bot.store.meta("panel_msg") or 0)).edit(embed=panel_embed(bot, COMMON), view=view)
    except discord.NotFound:
        message = await channel.send(embed=panel_embed(bot, COMMON), view=view)
        bot.store.meta("panel_msg", message.id)


class Modal(discord.ui.Modal):
    """入力欄を並べた画面。送信すると done(interaction, 値の一覧) を呼ぶ。"""

    def __init__(self, title: str, fields: list[discord.ui.TextInput], done):
        super().__init__(title=title[:45])
        self.fields, self.done = fields, done
        for f in fields:
            self.add_item(f)

    async def on_submit(self, i):
        try:
            await self.done(i, [f.value for f in self.fields])
        except ValueError as e:
            await refuse(i, f"⚠️ {e}")

    async def on_error(self, i, error):
        log.error("入力の処理に失敗", exc_info=error)
        await refuse(i, "うまくいきませんでした。ボットのログを確認してください。")


def field(label, default="", *, long=False, required=True, limit=4000, hint=""):
    return discord.ui.TextInput(label=label[:45], default=default or None, required=required, max_length=limit,
                                placeholder=hint[:100] or None,
                                style=discord.TextStyle.paragraph if long else discord.TextStyle.short)


class PanelView(discord.ui.View):
    """共通の設定は、再起動後も押せるように固定のIDを使う。"""

    def __init__(self, bot, scope: int):
        super().__init__(timeout=None if scope == COMMON else 840)
        self.bot, self.scope = bot, scope
        menu = discord.ui.Select(placeholder="変える項目を選ぶ", custom_id=f"room:set:{scope}", options=[
            discord.SelectOption(label=SPECS[k].label, value=k, description=SPECS[k].help[:100],
                                 emoji="🔒" if SPECS[k].admin and scope != COMMON else None)
            for k in bot.settings.keys(scope)])
        menu.callback = lambda i: open_setting(bot, i, scope, i.data["values"][0])
        self.add_item(menu)
        rules = discord.ui.Button(label="共通ルールを編集" if scope == COMMON else "この企画のルールを編集",
                                  custom_id=f"room:rules:{scope}")
        rules.callback = lambda i: open_rules(bot, i, scope)
        self.add_item(rules)
        if scope == COMMON:
            skill = discord.ui.Button(label="スキルを作る", custom_id="room:skill:new")
            skill.callback = lambda i: open_skill(bot, i)
        else:
            skill = discord.ui.Button(label="使うスキルを選ぶ", custom_id=f"room:skills:{scope}")
            skill.callback = lambda i: choose_skills(bot, i, scope)
        self.add_item(skill)

    async def on_error(self, i, error, item):
        log.error("設定の操作に失敗", exc_info=error)
        await refuse(i, "うまくいきませんでした。ボットのログを確認してください。")


async def open_setting(bot, i, scope: int, key: str) -> None:
    spec, s = SPECS[key], bot.settings
    if not allowed(bot, i.user, scope, spec.admin):
        return await refuse(i, "この項目を変えられるのは管理者だけです。" if spec.admin else "この操作をする権限がありません。")

    async def save(i, raw, edit=False):
        if not allowed(bot, i.user, scope, spec.admin):
            return await refuse(i)
        before = s.show(scope, key)
        s.set(scope, key, None if raw is None else clean(key, raw))
        await changed(bot, i, scope, f"{spec.label}: {before} → {s.show(scope, key)}", edit)

    if spec.choices:
        now = s.own(scope, key) if scope != COMMON else s.get(scope, key)
        options = [discord.SelectOption(label=v, value=k, default=k == now) for k, v in spec.choices.items()]
        if scope != COMMON:
            options.append(discord.SelectOption(label=HERE, value="-", default=now is None))
        view = discord.ui.View(timeout=300)
        menu = discord.ui.Select(options=options)

        async def chosen(i):
            await save(i, None if menu.values[0] == "-" else menu.values[0], edit=True)
        menu.callback = chosen
        view.add_item(menu)
        return await i.response.send_message(f"**{spec.label}**\n{spec.help}", view=view, ephemeral=True)

    async def done(i, values):
        text = values[0].strip()
        await save(i, None if not text and (scope != COMMON or spec.number) else text)
    empty = "空にすると共通に合わせます" if scope != COMMON else "空にすると最初の値に戻ります" if spec.number else ""
    await i.response.send_modal(Modal(spec.label, [field(
        spec.label, s.own(scope, key) or (s.get(scope, key) if scope == COMMON else ""), long=not spec.number,
        required=False, limit=20 if spec.number else 1000, hint=empty or spec.help)], done))


async def open_rules(bot, i, scope: int) -> None:
    if not allowed(bot, i.user, scope):
        return await refuse(i)
    old = bot.common.rules if scope == COMMON else bot.space(scope).rules()
    if len(old) > 4000:
        return await refuse(i, "ルールが4000文字を超えているため、この画面では編集できません。Claudeに短くするよう頼んでください。")

    async def done(i, values):
        if not allowed(bot, i.user, scope):
            return await refuse(i)
        await i.response.defer(ephemeral=True)
        if scope == COMMON:
            bot.common.rules = values[0]
        else:
            await bot.space(scope).set_rules(values[0])
        await changed(bot, i, scope, "ルールを変更")
        await (bot.sync_common() if scope == COMMON else bot.sync_docs(bot.store.project(scope)))
    await i.response.send_modal(Modal("共通ルール" if scope == COMMON else "この企画のルール", [field(
        "ルール", old, long=True, required=False, hint="例: 返事は敬語で。新しいライブラリを入れる前に必ず相談する。")], done))


async def open_skill(bot, i, name: str = "") -> None:
    if not bot.is_admin(i.user):
        return await refuse(i)
    old = bot.common.skills().get(name) if name else None
    if name and not old:
        return await refuse(i, "そのスキルはありません。")
    if old and len(old.body.strip()) > 4000:
        return await refuse(i, "内容が4000文字を超えています。直したファイルを `/skill add` で入れ直してください。")

    async def done(i, values):
        if not bot.is_admin(i.user):
            return await refuse(i)
        skill = make_skill(old.name if old else values[0], *values[-2:])
        if old:
            skill.extra = old.extra
        elif skill.name in bot.common.skills():
            raise ValueError("同じ名前のスキルがあります。`/skill edit` で直せます。")
        bot.common.install(skill, keep_files=bool(old))
        await i.response.defer(ephemeral=True)
        await changed(bot, i, COMMON, f"スキル「{skill.name}」を{'変更' if old else '追加'}")
        await bot.sync_common()
    fields = [] if old else [field("名前（半角英数字）", limit=50, hint="例: plan-review")]
    fields += [field("使う場面", old.description if old else "", long=True, limit=1000, hint="例: 企画書の抜けや矛盾を確認してほしいと頼まれたとき"),
               field("内容（Claudeへの手順）", old.body.strip() if old else "", long=True)]
    await i.response.send_modal(Modal(f"スキル：{name}" if old else "スキルを作る", fields, done))


async def choose_skills(bot, i, scope: int) -> None:
    if not allowed(bot, i.user, scope):
        return await refuse(i)
    names = list(bot.common.skills())
    if not names:
        return await refuse(i, "まだスキルがありません。管理者が #設定 で作れます。")
    on = skills_for(bot, scope)
    menu = discord.ui.Select(min_values=0, max_values=len(names), placeholder="使わない場合は全部外す",
                             options=[discord.SelectOption(label=n, value=n, default=n in on) for n in names])

    async def chosen(i):
        if not allowed(bot, i.user, scope):
            return await refuse(i)
        off = [n for n in names if n not in menu.values]
        bot.settings.set(scope, "skills_off", json.dumps(off, ensure_ascii=False) if off else None)
        await changed(bot, i, scope, f"使うスキル: {'、'.join(menu.values) or 'なし'}", edit=True)
    menu.callback = chosen
    view = discord.ui.View(timeout=300)
    view.add_item(menu)
    await i.response.send_message("この企画で使うスキルを選んでください。", view=view, ephemeral=True)


class ConfirmSkill(discord.ui.View):
    def __init__(self, bot, skill):
        super().__init__(timeout=600)
        self.bot, self.skill = bot, skill

    @discord.ui.button(label="追加する", style=discord.ButtonStyle.success)
    async def yes(self, i, _):
        if not self.bot.is_admin(i.user):
            return await refuse(i)
        try:
            self.bot.common.install(self.skill)
        except (ValueError, OSError) as e:
            log.warning("スキルを追加できません: %s", e)
            return await i.response.edit_message(content=f"⚠️ 追加できませんでした。{e if isinstance(e, ValueError) else ''}", view=None)
        await changed(self.bot, i, COMMON, f"スキル「{self.skill.name}」を追加", edit=True)
        await self.bot.sync_common()

    @discord.ui.button(label="やめる", style=discord.ButtonStyle.secondary)
    async def no(self, i, _):
        await i.response.edit_message(content="追加しませんでした。", view=None, attachments=[])


def register(bot) -> None:
    tree = bot.tree

    @tree.command(name="setup", description="管理用のカテゴリ（設定・共通資料・変更履歴）を作る")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def setup(i: discord.Interaction):
        if not bot.is_admin(i.user):
            return await refuse(i)
        await i.response.defer(ephemeral=True)
        store, O = bot.store, discord.PermissionOverwrite
        role = i.guild.get_role(int(store.meta("admin_role") or 0))
        if not role:
            role = await i.guild.create_role(name="企画ルーム管理者")
            store.meta("admin_role", role.id)
            await i.user.add_roles(role)
        look = dict(view_channel=True, read_message_history=True, send_messages=False, send_messages_in_threads=False,
                    create_public_threads=False, create_private_threads=False)
        me = O(view_channel=True, send_messages=True, send_messages_in_threads=True, create_public_threads=True,
               manage_threads=True, embed_links=True, attach_files=True, read_message_history=True)
        private = {i.guild.default_role: O(view_channel=False), i.guild.me: me, role: O(**look)}
        category = bot.get_channel(int(store.meta("admin_category") or 0))
        if not category:
            category = await i.guild.create_category("企画ルーム管理", overwrites=private)
            store.meta("admin_category", category.id)
        for key, name, topic, rules in (
                ("settings_ch", "設定", "全企画に共通の設定（管理者だけに表示）", private),
                ("shared_ch", "共通資料", "共通ルールとスキル（閲覧専用。全員に表示）", {i.guild.default_role: O(**look), i.guild.me: me}),
                ("history_ch", "変更履歴", "設定やルールの変更の記録（管理者だけに表示）", private)):
            if not bot.get_channel(int(store.meta(key) or 0)):
                store.meta(key, (await category.create_text_channel(name, topic=topic, overwrites=rules)).id)
        await refresh_panel(bot)
        await bot.sync_common()
        await i.followup.send(f"管理用のカテゴリを用意しました → <#{store.meta('settings_ch')}>\n"
                              f"管理者を増やすときは、サーバーの設定で {role.mention} のロールを付けてください。", ephemeral=True)

    async def scope_of(i):
        p = bot.project_of(i.channel)
        return p["category_id"] if p else COMMON

    @tree.command(name="settings", description="設定を開く（企画の中ではその企画、ほかでは共通の設定）")
    @app_commands.guild_only()
    async def settings(i: discord.Interaction):
        scope = await scope_of(i)
        if not allowed(bot, i.user, scope):
            return await refuse(i)
        await i.response.send_message(embed=panel_embed(bot, scope), view=PanelView(bot, scope), ephemeral=True)

    @tree.command(name="rules", description="ルールを編集する（企画の中ではその企画、ほかでは共通のルール）")
    @app_commands.guild_only()
    async def rules(i: discord.Interaction):
        await open_rules(bot, i, await scope_of(i))

    group = app_commands.Group(name="skill", description="全企画で使えるスキルの管理（管理者用）", guild_only=True)

    @group.command(name="new", description="スキルをその場で書いて作る")
    async def new(i: discord.Interaction):
        await open_skill(bot, i)

    @group.command(name="add", description="SKILL.md か zip（.skill）からスキルを追加する")
    async def add(i: discord.Interaction, file: discord.Attachment):
        if not bot.is_admin(i.user):
            return await refuse(i)
        if file.size > 5 * 1024 * 1024 or not file.filename.lower().endswith((".md", ".zip", ".skill")):
            return await refuse(i, "5MBまでの .md / .zip / .skill を選んでください。")
        await i.response.defer(ephemeral=True)
        try:
            skill = read_upload(file.filename, await file.read())
        except ValueError as e:
            return await i.followup.send(f"⚠️ {e}", ephemeral=True)
        lines = [f"**{skill.name}** を追加しますか？", f"使う場面: {skill.description[:500]}"]
        if skill.name in bot.common.skills():
            lines.append("⚠️ 同じ名前のスキルを置き換えます。")
        lines += [f"⚠️ {n}" for n in skill.notes]
        if skill.files:
            lines.append("ほかのファイル: " + "、".join(skill.files)[:500])
        from .ui import text_file
        await i.followup.send("\n".join(lines)[:1900], file=text_file(skill.text(), "SKILL.md"),
                              view=ConfirmSkill(bot, skill), ephemeral=True)

    async def names(i, current: str):
        return [app_commands.Choice(name=n, value=n) for n in bot.common.skills() if current.lower() in n][:25]

    @group.command(name="edit", description="スキルを直す")
    @app_commands.autocomplete(name=names)
    async def edit(i: discord.Interaction, name: str):
        await open_skill(bot, i, name)

    @group.command(name="remove", description="スキルを消す")
    @app_commands.autocomplete(name=names)
    async def remove(i: discord.Interaction, name: str):
        if not bot.is_admin(i.user):
            return await refuse(i)
        if not bot.common.remove(name):
            return await refuse(i, "そのスキルはありません。")
        await i.response.defer(ephemeral=True)
        await changed(bot, i, COMMON, f"スキル「{name}」を削除")
        await bot.sync_common()

    tree.add_command(group)
