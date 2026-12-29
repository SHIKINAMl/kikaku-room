"""運用の見守り。自動バックアップ、止まっていたことの記録、夜の間の連絡のまとめ。"""
import asyncio
import io
import logging
import os
import sqlite3
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path

import aiohttp
from . import tracker, when
from .store import now
from .ui import PING, QUIET
from .workspace import JST

log = logging.getLogger(__name__)
KEEP = 7             # 残す自動バックアップの数
GAP = 15 * 60        # これより長く止まっていたら知らせる（秒）


async def admin_note(bot, text: str) -> None:
    if channel := bot.get_channel(int(bot.store.meta("history_ch") or 0)):
        await channel.send(text[:2000], allowed_mentions=QUIET)


# ---- バックアップ ----
def save(data: Path, target: Path) -> Path:
    """ボットを止めずに、/data をまるごと1つのファイルにする。別のスレッドで動かす。"""
    name = f"auto-{datetime.now(JST):%Y%m%d-%H%M%S}.tgz"
    part = target / f"{name}.part"
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "room.db"
        source, dest = sqlite3.connect(data / "room.db"), sqlite3.connect(copy)
        try:
            source.backup(dest)   # 書き込みの途中でも、つじつまの合う写しになる
            if dest.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise OSError("記録のファイルが壊れています")
        finally:
            source.close()
            dest.close()
        try:
            with tarfile.open(part, "w:gz", compresslevel=6) as tar:
                tar.add(copy, "./room.db")
                for folder, subs, files in os.walk(data):
                    here = Path(folder)
                    for path in [here / x for x in (*subs, *files)]:
                        if path.parent == data and path.name.startswith("room.db"):
                            continue
                        add(tar, path, f"./{path.relative_to(data)}")
            part.chmod(0o640)
            part.rename(target / name)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
    for old in sorted(target.glob("auto-*.tgz"))[:-KEEP]:
        old.unlink()
    return target / name


def add(tar, path: Path, name: str) -> None:
    try:
        info = tar.gettarinfo(path, name)
        if info is None:   # 通信用の特殊なファイル
            return
        if not info.isreg():
            return tar.addfile(info)
        body = path.read_bytes()
    except FileNotFoundError:   # 見ている間に消えた一時ファイル
        return
    if info.islnk():
        info.type, info.linkname = tarfile.REGTYPE, ""
    info.size = len(body)
    tar.addfile(info, io.BytesIO(body))


async def backup(bot) -> None:
    target, store, today = bot.cfg.backup_dir, bot.store, when.today().isoformat()
    if not target or store.meta("backup_day") == today or datetime.now(JST).hour < int(bot.settings.number(0, "backup_hour")):
        return
    store.meta("backup_day", today)
    try:
        made = await asyncio.to_thread(save, bot.cfg.data_dir, target)
        log.info("自動バックアップ: %s（%.1fMB）", made.name, made.stat().st_size / 1e6)
        if store.meta("backup_bad") == "1":
            await admin_note(bot, "💾 自動バックアップが、また動くようになりました。")
        store.meta("backup_bad", 0)
    except (OSError, sqlite3.Error, tarfile.TarError) as e:
        log.exception("自動バックアップに失敗")
        store.meta("backup_bad", 1)
        await admin_note(bot, f"⚠️ **自動バックアップに失敗しました。**（{type(e).__name__}: {e}）\n動かしているPCのディスクの空きを確かめ、`room start` をもう一度実行してください。明日も失敗したら、また知らせます。")


# ---- 止まったことに気づく ----
async def awake(bot) -> None:
    """起動したとき。長く止まっていたら記録する。"""
    last = int(bot.store.meta("alive") or 0)
    bot.store.meta("alive", now())
    if last and now() - last > GAP:
        await admin_note(bot, f"🔌 ボットは {when.show(last)} から {when.show(now())} まで止まっていました。この間のGitHubの変化は、これから取り込みます。")


async def beat(bot, count: int) -> None:
    bot.store.meta("alive", now())
    if not bot.cfg.heartbeat_url or count % 3:
        return
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s, s.get(bot.cfg.heartbeat_url) as r:
            if r.status >= 400:
                log.warning("見守りサービスに受け付けてもらえませんでした（%s）", r.status)
    except (aiohttp.ClientError, TimeoutError) as e:
        log.warning("見守りサービスにつながりません: %s", type(e).__name__)


# ---- 静かな時間が終わったとき ----
async def morning(bot, category_id) -> None:
    if tracker.quiet(bot, category_id):
        return
    rows = bot.store.all("SELECT rowid, * FROM night WHERE category_id=? ORDER BY rowid", category_id)
    if not rows:
        return
    people = {}
    for r in rows:
        people.setdefault(r["user_id"], []).append(f"- {r['text']}　{r['url']}")
    channel = bot.get_channel(bot.store.project(category_id)["progress_ch"] or 0)
    if channel:
        for user_id, lines in people.items():
            await channel.send((f"🌅 <@{user_id}> 静かな時間の間に、{len(lines)}件の連絡がありました。\n" + tracker.fit(lines, 1700))[:2000], allowed_mentions=PING, suppress_embeds=True)
    bot.store.run("DELETE FROM night WHERE category_id=? AND rowid<=?", category_id, rows[-1]["rowid"])


async def tick(bot, count: int) -> None:
    await beat(bot, count)
    await backup(bot)
