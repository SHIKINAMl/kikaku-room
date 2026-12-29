"""企画の最初に役割分担を決めるフェーズ。"""
import json
import re

import discord

from . import ai
from .ui import BLUE, GREEN, QUIET, Act, Modal, Refuse, SafeView, buttons, field, on, say

DRAFT = """あなたはチームの役割分担のたたき台を作ります。決めるのは人なので、案だけを出してください。
- 本人の「やりたいこと」を優先し、「避けたいこと」と使える時間を守る。1人に偏らせない。兼任はよい。
- 分野は企画の内容から選ぶ（例: プログラム、絵、音、文章）。「動作確認」は必ず入れ、できれば作る人と別の人にする。
- 担当がいない分野は people を空にする。名前は申告にあるものだけを、そのまま使う。
次の形のJSONだけを返す:
{"sheet":[{"area":"分野","people":["名前"]}],"lead":"まとめ役に向く人の名前","comments":["足りない役割や偏りなど、話し合うとよい点（3つまで、短く）"]}"""


def people(sheet: str) -> dict[str, list[str]]:
    """「分野: 名前、名前」の行を読む。"""
    found = {}
    for line in sheet.splitlines():
        match = re.match(r"\s*[-・*]?\s*([^:：]+)[:：](.*)", line)
        if match:
            found[match.group(1).strip()] = [n for n in (x.strip() for x in re.split(r"[、,，]", match.group(2))) if n and n != "募集中"]
    return found


def tidy(sheet: str) -> str:
    rows = people(sheet)
    if sheet.strip() and not rows:
        raise Refuse("「分野: 名前、名前」の形で、1行に1つずつ書いてください。")
    return "\n".join(f"{area}: {'、'.join(names) or '募集中'}" for area, names in rows.items())


def name_of(store, category_id, user_id) -> str:
    row = store.one("SELECT name FROM members WHERE category_id=? AND user_id=?", category_id, user_id or 0)
    return row["name"] if row else "（まだ決まっていません）"


def document(store, p) -> str:
    rows = people(p["sheet"])
    waiting = [m["name"] for m in store.all("SELECT * FROM members WHERE category_id=?", p["category_id"]) if not m["agreed"]]
    lines = ["# 役割分担", "", f"- **まとめ役:** {name_of(store, p['category_id'], p['lead_id'])}"
             "（優先順位と最終決定、マージ）", f"- **不在のときの代理:** {name_of(store, p['category_id'], p['deputy_id'])}", "", "## 担当", ""]
    lines += [f"- **{area}:** {'、'.join(names) or '募集中'}" for area, names in rows.items()] or ["（まだ決まっていません）"]
    lines += ["", "## 連絡のきまり", "", f"- **連絡の頻度:** {p['contact'] or '（未定）'}", f"- **返事がないとき:** {p['no_reply'] or '（未定）'}"]
    if waiting:
        lines += ["", f"※ まだ確認していない人がいるため、仮の分担です: {'、'.join(waiting)}"]
    return "\n".join(lines) + "\n"


def panel(bot, category_id) -> dict:
    store, p = bot.store, bot.store.project(category_id)
    rows = store.all("SELECT * FROM members WHERE category_id=? ORDER BY rowid", category_id)
    embed = discord.Embed(title=f"👥 {p['name']} の役割分担", description=(
        "✅ 確定済みです。交代や見直しもここからできます。" if p["confirmed"] else
        "**1.** 全員が「自己申告」を書く\n**2.** 「たたき台を作る」でClaudeに案を出してもらう（省略可）\n"
        "**3.** 話し合って「分担を編集」\n**4.** 「まとめ役を決める」→ 全員が「これでOK」→ まとめ役が「確定」"))
    embed.add_field(name="まとめ役", value=name_of(store, category_id, p["lead_id"]))
    embed.add_field(name="代理", value=name_of(store, category_id, p["deputy_id"]))
    embed.add_field(name="分担", value=(p["sheet"] or "（まだありません）")[:1000], inline=False)
    embed.add_field(name="連絡のきまり", value=f"頻度: {p['contact'] or '未定'}\n返事がないとき: {p['no_reply'] or '未定'}"[:1000], inline=False)
    embed.add_field(name="メンバー", value="\n".join(
        f"{'✅' if m['agreed'] else '⬜'} {m['name']}{'' if m['can'] or m['want'] else '（申告待ち）'}" for m in rows)[:1000] or "—", inline=False)
    view = buttons(Act("role_self", category_id, label="自己申告", style=BLUE), Act("role_draft", category_id, label="たたき台を作る"),
                   Act("role_edit", category_id, label="分担を編集"), Act("role_lead", category_id, label="まとめ役を決める"),
                   Act("role_ok", category_id, label="これでOK", style=GREEN, row=1), Act("role_fix", category_id, label="確定", style=GREEN, row=1))
    return {"embed": embed, "view": view}


async def refresh(bot, category_id) -> None:
    p = bot.store.project(category_id)
    channel = bot.get_channel(p["roles_ch"])
    if not channel:
        return
    if p["roles_msg"]:
        try:
            await channel.get_partial_message(p["roles_msg"]).edit(**panel(bot, category_id))
            return
        except discord.NotFound:
            pass
    message = await channel.send(**panel(bot, category_id))
    bot.store.set_project(category_id, roles_msg=message.id)
    try:
        await message.pin()   # 流れても、ピン留めから開ける
    except discord.HTTPException:
        pass


async def join(bot, category_id, user) -> None:
    bot.store.run("INSERT OR IGNORE INTO members(category_id, user_id, name) VALUES(?,?,?)", category_id, user.id, user.display_name)


def reset(store, category_id) -> None:
    """分担が変わったら、もう一度みんなに確認してもらう。"""
    store.run("UPDATE members SET agreed=0 WHERE category_id=?", category_id)


async def save(bot, i, category_id, note: str) -> None:
    await refresh(bot, category_id)
    p = bot.store.project(category_id)
    if p["confirmed"]:
        await bot.space(category_id).write("docs/役割分担.md", document(bot.store, p), "役割分担を変更")
        await bot.sync_docs(category_id)
    await say(i, note)


@on("role_self")
async def role_self(bot, i, category_id, _):
    bot.need_member(i.user, category_id)
    await join(bot, category_id, i.user)
    m = bot.store.one("SELECT * FROM members WHERE category_id=? AND user_id=?", category_id, i.user.id)

    async def done(i, v):
        bot.store.update("members", {"category_id": category_id, "user_id": i.user.id}, name=i.user.display_name,
                         want=v[0].strip(), can=v[1].strip(), hours=v[2].strip(), avoid=v[3].strip())
        await i.response.defer(ephemeral=True)
        await save(bot, i, category_id, "保存しました。あとから何度でも直せます。")
    await i.response.send_modal(Modal("自己申告（企画のメンバーに見えます）", [
        field("やりたいこと", m["want"], limit=300, hint="例: 敵の動きを作りたい"),
        field("できること", m["can"], limit=300, hint="例: Unity、ドット絵"),
        field("使える時間の目安", m["hours"], limit=100, hint="例: 週5時間くらい、平日の夜"),
        field("避けたいこと", m["avoid"], limit=300, required=False, hint="例: 発表、締め切り直前の大きな作業")], done))


@on("role_draft")
async def role_draft(bot, i, category_id, _):
    bot.need_member(i.user, category_id)
    rows = [m for m in bot.store.all("SELECT * FROM members WHERE category_id=?", category_id) if m["want"] or m["can"]]
    if not rows:
        raise Refuse("先に、メンバーの自己申告を集めてください。")
    if bot.store.project(category_id)["sheet"]:
        # 話し合って決めた内容を、うっかり消さないため
        return await say(i, "今の分担を、新しいたたき台で置き換えますか？", view=SafeView().button(
            "置き換える", lambda i: make_draft(bot, i, category_id, rows), BLUE))
    await make_draft(bot, i, category_id, rows)


async def make_draft(bot, i, category_id, rows) -> None:
    await i.response.defer(ephemeral=True, thinking=True)
    told = "\n".join(json.dumps({"名前": m["name"], "やりたい": m["want"], "できる": m["can"], "時間": m["hours"], "避けたい": m["avoid"]},
                                ensure_ascii=False) for m in rows)
    ws = bot.space(category_id)
    data = ai.parse_json(await bot.ask(category_id, DRAFT, f"企画書:\n{ws.read('docs/企画書.md')[:6000]}\n\n申告:\n{told}"))
    known = {m["name"] for m in rows}
    lines = [f"{str(r.get('area', '')).strip()}: {'、'.join(n for n in r.get('people') or [] if n in known)}"
             for r in data.get("sheet") or [] if isinstance(r, dict) and r.get("area")]
    if not lines:
        raise ai.AIError("案を作れませんでした。もう一度試してください。")
    bot.store.set_project(category_id, sheet=tidy("\n".join(lines))[:1500])
    reset(bot.store, category_id)
    points = [str(c)[:200] for c in (data.get("comments") or [])[:3]]
    lead = data.get("lead")
    if lead in known:
        points.insert(0, f"まとめ役は {lead} さんが合いそうです。")
    if channel := bot.get_channel(bot.store.project(category_id)["roles_ch"]):
        await channel.send("🤖 **たたき台を作りました。** 決めるのはみなさんです。\n" + "\n".join(f"- {c}" for c in points), allowed_mentions=QUIET)
    await save(bot, i, category_id, "たたき台を分担に入れました。話し合って直してください。")


@on("role_edit")
async def role_edit(bot, i, category_id, _):
    bot.need_member(i.user, category_id)
    p = bot.store.project(category_id)

    async def done(i, v):
        bot.store.set_project(category_id, sheet=tidy(v[0]), contact=v[1].strip(), no_reply=v[2].strip())
        reset(bot.store, category_id)
        await i.response.defer(ephemeral=True)
        await save(bot, i, category_id, "変更しました。もう一度、全員に「これでOK」を押してもらってください。")
    await i.response.send_modal(Modal("分担を編集", [
        field("分担（1行に1つ。分野: 名前、名前）", p["sheet"], long=True, required=False, limit=1500, hint="プログラム: 太郎、花子"),
        field("連絡の頻度", p["contact"], required=False, limit=200, hint="例: 週1回、日曜の夜に状況を書く"),
        field("返事がないとき", p["no_reply"], required=False, limit=200, hint="例: 3日返事がなければ代理が進める")], done))


@on("role_lead")
async def role_lead(bot, i, category_id, _):
    p = bot.store.project(category_id)
    bot.need_member(i.user, category_id)
    if p["confirmed"]:
        bot.need_lead(i.user, category_id)
    view = SafeView()
    for key, text in (("lead_id", "まとめ役を選ぶ"), ("deputy_id", "代理を選ぶ")):
        menu = discord.ui.UserSelect(placeholder=text)

        async def chosen(i, key=key, menu=menu, text=text):
            user = menu.values[0]
            if not bot.is_member(user, bot.store.project(category_id)):
                raise Refuse("この企画のメンバーから選んでください。先に #企画 の「人を追加」で追加できます。")
            await i.response.defer(ephemeral=True)
            await join(bot, category_id, user)
            bot.store.set_project(category_id, **{key: user.id})
            reset(bot.store, category_id)
            if bot.store.project(category_id)["confirmed"]:
                await give_roles(bot, i.guild, category_id)
            await save(bot, i, category_id, f"{text[:-3]}を {user.display_name} にしました。")
        menu.callback = chosen
        view.add_item(menu)
    await i.response.send_message("まとめ役は1人だけにします。代理は、まとめ役がいないときに進める人です。", view=view, ephemeral=True)


@on("role_ok")
async def role_ok(bot, i, category_id, _):
    bot.need_member(i.user, category_id)
    await i.response.defer(ephemeral=True)
    await join(bot, category_id, i.user)
    bot.store.update("members", {"category_id": category_id, "user_id": i.user.id}, agreed=1)
    await save(bot, i, category_id, "OKにしました。")


@on("role_fix")
async def role_fix(bot, i, category_id, _):
    p = bot.store.project(category_id)
    if not p["lead_id"]:
        raise Refuse("先に「まとめ役を決める」で選んでください。まとめ役さえ決まれば、ほかは募集中のままでも始められます。")
    if i.user.id != p["lead_id"]:
        bot.need_lead(i.user, category_id)
    waiting = [m["name"] for m in bot.store.all("SELECT * FROM members WHERE category_id=? AND agreed=0", category_id)
               if m["name"] != name_of(bot.store, category_id, p["lead_id"])]
    if waiting:
        return await say(i, f"まだ「これでOK」を押していない人がいます: {'、'.join(waiting)}\n仮の分担として始めますか？", view=SafeView().button(
            "仮で始める", lambda i: confirm(bot, i, category_id), GREEN))
    await confirm(bot, i, category_id)


async def give_roles(bot, guild, category_id) -> None:
    p = bot.store.project(category_id)
    role = guild.get_role(p["lead_role"])
    for user_id in {p["lead_id"], p["deputy_id"]} - {None}:
        member = guild.get_member(user_id) or await guild.fetch_member(user_id)
        await member.add_roles(role)


async def confirm(bot, i, category_id) -> None:
    await i.response.defer(ephemeral=True)
    async with bot.locks[category_id, "roles"]:
        first = not bot.store.project(category_id)["confirmed"]
        bot.store.update("members", {"category_id": category_id, "user_id": i.user.id}, agreed=1)
        await give_roles(bot, i.guild, category_id)
        await bot.open_channels(i.guild, category_id)
        bot.store.set_project(category_id, confirmed=1)
        await save(bot, i, category_id, "確定しました。分担表は #資料 にも載せました。")
    p = bot.store.project(category_id)
    if first and (channel := bot.get_channel(p["roles_ch"])):
        await channel.send(f"🎉 分担が決まりました。<#{p['bug_ch']}>、<#{p['talk_ch']}>、<#{p['asset_ch']}>、<#{p['progress_ch']}>、<#{bot.store.place(category_id, 'meet')}>、<#{bot.store.place(category_id, 'test')}> が使えます。\n"
                           "交代や手伝いの募集は、このチャンネルでどうぞ。", allowed_mentions=QUIET)
