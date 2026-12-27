"""docs/ と README.md を #資料 に反映する。1ファイル＝1スレッド。"""
import hashlib
import json

import discord

from .text import split
from .ui import QUIET


async def sync(store, category_id: int, channel, documents: dict[str, str]) -> None:
    rows = {r["path"]: r for r in store.all("SELECT * FROM docs WHERE category_id=?", category_id)}
    for path in rows.keys() - documents.keys():
        await _remove(channel, rows[path])
        store.run("DELETE FROM docs WHERE category_id=? AND path=?", category_id, path)
    for path, text in documents.items():
        digest = hashlib.sha256(text.encode()).hexdigest()
        row = rows.get(path)
        if row and row["hash"] == digest:
            continue
        head, thread, ids = await _open(channel, path, row)
        parts = split(text) or ["（空）"]
        for n, part in enumerate(parts):
            if n < len(ids):
                try:
                    await thread.get_partial_message(ids[n]).edit(content=part, allowed_mentions=QUIET)
                    continue
                except discord.NotFound:
                    ids = ids[:n]  # 消された投稿より後ろは作り直す
            ids.append((await thread.send(part, allowed_mentions=QUIET, suppress_embeds=True)).id)
        for old in ids[len(parts):]:
            try:
                await thread.get_partial_message(old).delete()
            except discord.NotFound:
                pass
        await head.edit(content=f"📄 **{path}**\n-# 最終更新 {discord.utils.format_dt(discord.utils.utcnow(), 'f')}")
        store.run("REPLACE INTO docs VALUES(?,?,?,?,?,?)", category_id, path, digest,
                  head.id, thread.id, json.dumps(ids[:len(parts)]))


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
