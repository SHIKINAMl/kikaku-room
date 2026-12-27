"""Discord側の部品を、偽のチャンネルで確かめる。"""
import asyncio
import itertools
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from app import docs_sync
from app.store import Store
from app.text import code, split
from app.ui import ApprovalView, DiscordUI, QuestionView, change_message
from app.workspace import Change, Workspace


class Msg:
    ids = itertools.count(1)
    def __init__(self, box, content="", **kw):
        self.id, self.box, self.content, self.kw = next(self.ids), box, content, kw
        assert len(content) <= 2000
    async def edit(self, **kw):
        self.content = kw.get("content", self.content)
        assert len(self.content) <= 2000
        self.kw.update(kw)
    async def delete(self): self.box.messages.remove(self)
    async def create_thread(self, **kw):
        t = Chan(self.box.guild); self.box.guild.threads[t.id] = t
        return t


class Chan:
    def __init__(self, guild):
        self.id, self.guild, self.messages, self.archived = next(Msg.ids), guild, [], False
    async def send(self, content="", **kw):
        m = Msg(self, content, **kw); self.messages.append(m); return m
    async def fetch_message(self, i): return next(m for m in self.messages if m.id == i)
    def get_partial_message(self, i): return next(m for m in self.messages if m.id == i)
    async def edit(self, **kw): self.archived = kw["archived"]


def guild():
    g = types.SimpleNamespace(threads={}, filesize_limit=10_000_000)
    async def fetch(i): return g.threads[i]
    g.fetch_channel = fetch
    return g


def click(name="太郎"):
    i = MagicMock(); i.user.display_name = name; i.message.content = "?"
    i.response.edit_message = AsyncMock(); i.response.send_message = AsyncMock()
    return i


class DiscordTest(unittest.IsolatedAsyncioTestCase):
    def test_split(self):
        text = "前\n```py\n" + "\n".join(f"line {n} " + "あ" * 50 for n in range(200)) + "\n```\n後\n" + "長" * 5000
        parts = split(text)
        self.assertTrue(all(len(p) <= 1900 for p in parts))
        self.assertTrue(all(p.count("```") % 2 == 0 for p in parts))
        self.assertEqual("".join(parts).count("長"), 5000)
        self.assertEqual(split("  "), [])
        self.assertEqual(code("a```b").count("```"), 2)

    async def test_docs_sync(self):
        g = guild(); ch = Chan(g); store = Store(":memory:")
        await docs_sync.sync(store, 1, ch, {"README.md": "短い", "docs/a.md": "x\n" * 3000})
        a = list(g.threads.values())[1]
        self.assertGreater(len(a.messages), 2)
        a.archived = True
        await docs_sync.sync(store, 1, ch, {"README.md": "短い", "docs/a.md": "縮んだ"})
        self.assertEqual([m.content for m in a.messages], ["縮んだ"])
        self.assertFalse(a.archived)
        await docs_sync.sync(store, 1, ch, {"README.md": "短い", "docs/a.md": "y\n" * 3000})
        self.assertGreater(len(a.messages), 2)

    async def test_approval_flow_and_long_diff(self):
        ch = Chan(guild())
        ui = DiscordUI(ch, Path(tempfile.mkdtemp()), lambda u: True, 1); ui.stopped = asyncio.Event()
        task = asyncio.create_task(ui.approve("Write", {"file_path": "a.py", "content": "z\n" * 3000}, None))
        await asyncio.sleep(0.05)
        m = ch.messages[-1]
        self.assertEqual(len(m.kw["files"]), 1)
        await m.kw["view"].once.callback(click())
        self.assertEqual((await task).kind, "once")
        task = asyncio.create_task(ui.approve("Bash", {"command": "ls"}, "理由"))
        await asyncio.sleep(0.05); ui.stopped.set()
        self.assertEqual((await task).kind, "timeout")

    async def test_permission_check(self):
        view = ApprovalView(lambda u: False, True)
        i = click()
        self.assertFalse(await view.interaction_check(i))
        i.response.send_message.assert_awaited()

    async def test_question_view(self):
        q = {"question": "q", "multiSelect": True, "options": [{"label": "A", "description": "a"}, {"label": "B", "description": ""}]}
        view = QuestionView(lambda u: True, q)
        with patch.object(discord.ui.Select, "values", ["0", "1"]):
            await view.menu.callback(click())
        self.assertEqual(view.future.result(), "A, B")

    def test_change_message(self):
        self.assertIn("```diff", change_message(Change("s", [("1", "0", "a")], "+x"), "h")["content"])
        self.assertIn("file", change_message(Change("s", [("1", "0", f"f{n}") for n in range(50)], "+x\n" * 2000), "h"))

    async def test_workspace(self):
        ws = Workspace(Path(tempfile.mkdtemp()) / "p"); await ws.create("名前")
        await ws.decide("改行\n# 見出し", "太郎")
        self.assertIn("改行 # 見出し（太郎）", ws.documents()["docs/決定事項.md"])
        (ws.root / ".env").write_text("x"); (ws.root / "l").symlink_to("/etc/passwd")
        for bad in (".env", ".git/config", "l", "/etc/passwd", "nai"):
            with self.assertRaises(ValueError): ws.resolve_share(bad, 10**6)


if __name__ == "__main__":
    unittest.main()
