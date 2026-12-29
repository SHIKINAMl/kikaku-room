"""会議の録音と文字起こし（初期設定ではオフ）。

このボットは録音しない。録音係（voice/recorder）と文字起こし係（voice/transcriber）に、共有フォルダのファイルで頼む。
通話にいる全員が同意するまで始めず、同意していない人の声は録らない。文字にしたら音声は消える。
"""
import json
import logging
import re
import shutil
from datetime import timedelta

import discord

from . import rooms, tracker
from .text import cut
from .ui import GREEN, QUIET, RED, Act, Refuse, buttons, on, react, say, text_file

log = logging.getLogger(__name__)
AUDIO = (".ogg", ".mp3", ".m4a", ".wav", ".flac", ".aac", ".opus", ".webm")
MAX_AUDIO = 200 * 1024 * 1024


def folder(bot, name: str):
    if not bot.cfg.voice_dir:
        raise Refuse("録音と文字起こしは、今はオフになっています。")
    return bot.cfg.voice_dir / name


def put(path, data: dict) -> None:
    """読む側が書きかけを見ないように、別名で書いてから置き換える。"""
    part = path.with_suffix(".part")
    part.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    part.replace(path)


def humans(channel) -> list:
    return [m for m in channel.members if not m.bot]


def get(store, rec_id):
    return store.one("SELECT * FROM recs WHERE id=?", rec_id)


def view_of(rec):
    if rec["status"] == "consent":
        return buttons(Act("rec_yes", rec["id"], 0, "録音に同意する", GREEN), Act("rec_stop", rec["id"], 0, "録音しない", RED))
    return buttons(Act("rec_yes", rec["id"], 0, "途中から同意する"), Act("rec_stop", rec["id"], 0, "録音を止める", RED)) if rec["status"] == "recording" else None


def text_of(bot, rec) -> str:
    people, channel = json.loads(rec["people"]), bot.get_channel(rec["voice_id"])
    waiting = [m.display_name for m in humans(channel) if str(m.id) not in people] if channel else []
    names = "、".join(people.values()) or "まだいません"
    if rec["status"] == "consent":
        return (f"🎙️ **録音の確認**（<#{rec['voice_id']}>）\n議事録を作るために録音します。通話にいる全員が同意すると始まります。文字にしたあと、音声は消します。\n"
                f"同意した人: {names}\nまだの人: {'、'.join(waiting) or 'なし'}")
    if rec["status"] == "recording":
        return f"🔴 **録音中**（<#{rec['voice_id']}>）　録音している人: {names}" + (f"\n録音していない人: {'、'.join(waiting)}" if waiting else "")
    return {"done": "⏹️ 録音を終えました。文字起こしができたら、ここに出します。", "cancel": "録音しませんでした。", "texted": "⏹️ 録音は終わり、文字起こしも済みました。音声は消しました。"}[rec["status"]]


async def show(bot, rec_id) -> None:
    rec = get(bot.store, rec_id)
    if thread := await tracker.open_channel(bot, rec["thread_id"]):
        await thread.get_partial_message(rec["message_id"]).edit(content=cut(text_of(bot, rec), 1900), view=view_of(rec), allowed_mentions=QUIET)


@on("rec_new")
async def rec_new(bot, i, category_id, thread_id):
    folder(bot, "")
    rooms.need(bot, i, thread_id)
    channel = getattr(getattr(i.user, "voice", None), "channel", None)
    if not channel:
        raise Refuse("先に、会議をする通話チャンネルに入ってください。")
    if bot.store.one("SELECT 1 FROM recs WHERE status IN ('consent','recording')"):
        raise Refuse("ほかの録音が動いています。同時に録れるのは1つだけです。")
    me = channel.guild.me
    if not channel.permissions_for(me).connect:
        raise Refuse(f"ボットが <#{channel.id}> に入れません。チャンネルの権限で、ボットに「接続」を許可してください。")
    await i.response.defer(ephemeral=True)
    rec_id = bot.store.insert("recs", category_id=category_id, thread_id=thread_id, voice_id=channel.id)
    message = await i.channel.send(text_of(bot, get(bot.store, rec_id)), view=view_of(get(bot.store, rec_id)), allowed_mentions=QUIET)
    bot.store.update("recs", {"id": rec_id}, message_id=message.id)
    await say(i, "通話にいる全員に、同意をお願いしてください。")


def job(bot, rec, stop=False) -> None:
    put(folder(bot, f"rec-{rec['id']}") / "job.json", {"kind": "meeting", "guild": str(bot.guild_id), "channel": str(rec["voice_id"]), "people": json.loads(rec["people"]), "stop": stop})


@on("rec_yes")
async def rec_yes(bot, i, rec_id, _):
    rec = get(bot.store, rec_id)
    if not rec or rec["status"] not in ("consent", "recording"):
        raise Refuse("この録音は終わっています。")
    await i.response.defer(ephemeral=True)
    people = {**json.loads(rec["people"]), str(i.user.id): i.user.display_name}
    bot.store.update("recs", {"id": rec_id}, people=json.dumps(people, ensure_ascii=False))
    rec, channel = get(bot.store, rec_id), bot.get_channel(rec["voice_id"])
    present = humans(channel) if channel else []
    if rec["status"] == "consent" and present and all(str(m.id) in people for m in present):
        folder(bot, f"rec-{rec_id}").mkdir(parents=True, exist_ok=True)
        bot.store.update("recs", {"id": rec_id}, status="recording")
        rec = get(bot.store, rec_id)
    if rec["status"] == "recording":
        job(bot, rec)
    await show(bot, rec_id)
    await say(i, "同意を受け付けました。途中でやめたくなったら、「録音を止める」を押してください。")


@on("rec_stop")
async def rec_stop(bot, i, rec_id, _):
    rec = get(bot.store, rec_id)
    if not rec or rec["status"] not in ("consent", "recording"):
        raise Refuse("この録音は終わっています。")
    people = json.loads(rec["people"])
    if str(i.user.id) not in people:   # 通話にいる人なら、だれでも止められる
        channel = bot.get_channel(rec["voice_id"])
        if not channel or i.user.id not in [m.id for m in humans(channel)]:
            bot.need_member(i.user, rec["category_id"])
    await i.response.defer()
    await stop(bot, rec)


async def stop(bot, rec) -> None:
    if rec["status"] == "recording":
        job(bot, rec, stop=True)
    bot.store.update("recs", {"id": rec["id"]}, status="done" if rec["status"] == "recording" else "cancel")
    await show(bot, rec["id"])


async def moved(bot, member, before, after) -> None:
    """通話への出入り。"""
    if member.bot or not bot.cfg.voice_dir or before.channel == after.channel:
        return
    rec = bot.store.one("SELECT * FROM recs WHERE status IN ('consent','recording')")
    if not rec or rec["voice_id"] not in [getattr(x.channel, "id", None) for x in (before, after)]:
        return
    channel = bot.get_channel(rec["voice_id"])
    if channel and not humans(channel):
        return await stop(bot, rec)
    await show(bot, rec["id"])
    if after.channel and after.channel.id == rec["voice_id"] and rec["status"] == "recording" and str(member.id) not in json.loads(rec["people"]):
        if thread := await tracker.open_channel(bot, rec["thread_id"]):
            await thread.send(f"👋 {member.display_name} さんの声は録音していません。残してよければ、上の「途中から同意する」を押してください。", allowed_mentions=QUIET)


# ---- 音声メモ ----
async def memo(bot, message) -> None:
    """貼られた音声（スマホで録ったものや、Discordのボイスメッセージ）を文字にするよう頼む。"""
    if not bot.cfg.voice_dir:
        return
    for a in message.attachments:
        name = a.filename.lower()
        if name.endswith(AUDIO) and a.size <= MAX_AUDIO:
            home = folder(bot, f"memo-{a.id}")
            home.mkdir(parents=True, exist_ok=True)
            await a.save(home / ("audio" + name[name.rindex("."):]))
            put(home / "job.json", {"kind": "memo", "channel": str(message.channel.id), "message": str(message.id), "who": message.author.display_name})
            (home / "done").touch()
            await react(message, "👂")


# ---- 文字起こしの受け取り ----
def lines_of(found: list[dict], people: dict) -> str:
    out = []
    for x in sorted(found, key=lambda x: x["start"]):
        clock = str(timedelta(seconds=int(x["start"])))
        who = people.get(str(x.get("who")), "")
        out.append(f"[{clock}] " + (f"{who}: " if who else "") + x["text"].strip())
    return "\n".join(out)


async def tick(bot) -> None:
    if not bot.cfg.voice_dir or not bot.cfg.voice_dir.is_dir():
        return
    for path in sorted(bot.cfg.voice_dir.glob("*/transcript.json")):
        home = path.parent
        try:
            data, task = (json.loads((home / n).read_text(encoding="utf-8")) for n in ("transcript.json", "job.json"))
            if task["kind"] == "memo":
                await memo_done(bot, data, task)
            elif found := re.fullmatch(r"rec-(\d+)", home.name):
                await meeting_done(bot, int(found[1]), data, task)
        except (ValueError, KeyError, OSError, discord.HTTPException):
            log.exception("文字起こしを受け取れませんでした（%s）", home.name)
            path.rename(home / "transcript.failed.json")   # 何度も繰り返さない。内容は残す
            continue
        shutil.rmtree(home, ignore_errors=True)
    for path in bot.cfg.voice_dir.glob("rec-*/error.txt"):   # 録音係が通話に入れなかったときなど
        rec = get(bot.store, int(path.parent.name.removeprefix("rec-")))
        if rec and (thread := await tracker.open_channel(bot, rec["thread_id"])):
            await thread.send(f"⚠️ 録音で問題が起きました: {cut(path.read_text(encoding='utf-8', errors='replace'), 300)}", allowed_mentions=QUIET)
        path.unlink()


async def memo_done(bot, data, task) -> None:
    channel = await tracker.open_channel(bot, int(task["channel"]))
    text = " ".join(x["text"].strip() for x in data["parts"]).strip()
    if not channel:
        return
    room = rooms.get(bot.store, channel.id)
    if text and room and room["kind"] == "meet":
        await rooms.add_transcript(bot, room, f"{task['who']}の音声メモ: {text}")
    if row := bot.store.one("SELECT * FROM ideas WHERE message_id=?", int(task["message"])):
        bot.store.update("ideas", {"message_id": row["message_id"]}, text=cut(f"{row['text']}\n{text}".replace("（添付のアイデア）", "").strip() or "（聞き取れませんでした）", 1500))
        channel = await tracker.open_channel(bot, row["thread_id"]) or channel
    await channel.send(f"👂 **{task['who']} さんの音声メモ**\n{cut(text, 1800)}" if text else "👂 音声から言葉を聞き取れませんでした。", allowed_mentions=QUIET)


async def meeting_done(bot, rec_id, data, task) -> None:
    rec = get(bot.store, rec_id)
    if not rec:
        return
    text, room = lines_of(data["parts"], task["people"]), rooms.get(bot.store, rec["thread_id"])
    if text:
        await rooms.add_transcript(bot, room, text)
    bot.store.update("recs", {"id": rec_id}, status="texted")
    await show(bot, rec_id)
    thread = await tracker.open_channel(bot, rec["thread_id"])
    if not thread:
        return
    if not text:
        await thread.send("📝 録音から言葉を聞き取れませんでした。")
        return
    help_ = ("下のボタンで、議事録にまとめられます。" if bot.cfg.ai else "このファイルをClaudeのアプリに渡すと、まとめてもらえます。結果は「議事録を作る」→「直す」で入れてください。")
    await thread.send(f"📝 **文字起こしができました。** 聞き間違いが混ざることがあります。{help_}", file=text_file(text, "文字起こし.txt"),
                      view=buttons(Act("room_end", rec["category_id"], rec["thread_id"], "議事録を作る", GREEN)))
