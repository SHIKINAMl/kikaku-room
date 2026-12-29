"""docs/ と README.md を #資料 に反映する。1ファイル＝1スレッド。"""
import hashlib
import json
import logging

import discord

from .text import split
from .ui import QUIET

log = logging.getLogger(__name__)


async def sync(store, category_id: int, channel, documents: dict[str, str], force: bool = False) -> list[str]:
    """変わった文書だけを出し直す。1つ失敗しても続け、失敗したものの名前を返す。"""
    rows = {r["path"]: r for r in store.all("SELECT * FROM docs WHERE category_id=?", category_id)}
    failed = []
    for path in [*(rows.keys() - documents.keys()), *documents]:
        try:
            if path not in documents:
                await _remove(channel, rows[path])
                store.run("DELETE FROM docs WHERE category_id=? AND path=?", category_id, path)
            else:
                await _put(store, category_id, channel, path, documents[path], rows.get(path), force)
        except discord.HTTPException:
            log.exception("文書を出せませんでした（%s）", path)
            failed.append(path)
    return failed


async def _put(store, category_id, channel, path, text, row, force) -> None:
    digest = hashlib.sha256(text.encode()).hexdigest()
    if row and row["hash"] == digest and not force:
        return
    head, thread, ids = await _open(channel, path, row)
    parts = split(text) or ["（空）"]
    # 途中で失敗しても、次に続きから直せるように、出した投稿を先に覚えておく
    for n, part in enumerate(parts):
        if n < len(ids):
            try:
                await thread.get_partial_message(ids[n]).edit(content=part, allowed_mentions=QUIET)
                continue
            except discord.NotFound:
                ids = ids[:n]  # 消された投稿より後ろは作り直す
        ids.append((await thread.send(part, allowed_mentions=QUIET, suppress_embeds=True)).id)
        store.run("REPLACE INTO docs VALUES(?,?,?,?,?,?)", category_id, path, "", head.id, thread.id, json.dumps(ids))
    for old in ids[len(parts):]:
        try:
            await thread.get_partial_message(old).delete()
        except discord.NotFound:
            pass
    await head.edit(content=f"📄 **{path}**\n-# 最終更新 {discord.utils.format_dt(discord.utils.utcnow(), 'f')}")
    store.run("REPLACE INTO docs VALUES(?,?,?,?,?,?)", category_id, path, digest, head.id, thread.id, json.dumps(ids[:len(parts)]))


async def _open(channel, path, row):
    if row:
        try:
            head = await channel.fetch_message(row["head_msg"])
            thread = await channel.guild.fetch_channel(row["thread_id"])
            if thread.archived:
                await thread.edit(archived=False)
            return head, thread, json.loads(row["msg_ids"])
        except discord.NotFound:
            await _remove(channel, row)
    head = await channel.send(f"📄 **{path}**")
    thread = await head.create_thread(name=path[-100:], auto_archive_duration=10080)
    return head, thread, []


async def _remove(channel, row):
    for fetch in (lambda: channel.guild.fetch_channel(row["thread_id"]),
                  lambda: channel.fetch_message(row["head_msg"])):
        try:
            await (await fetch()).delete()
        except discord.NotFound:
            pass
