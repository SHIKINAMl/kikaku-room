"""偽のClaude APIを立てて、相談相手のClaudeと1回だけの問い合わせを確かめる。"""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path

from app import ai
from app.agent import Setup, Turn
from app.common import Common, make_skill
from app.workspace import Workspace
from tests.fakes import SCRIPT, SEEN, start_claude, use


class FakeUI:
    def __init__(self, answer="赤"):
        self.answer, self.texts = answer, []

    async def text(self, t): self.texts.append(t)
    async def ask(self, qs): return {q["question"]: self.answer for q in qs} if self.answer else None


class AgentTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.update(start_claude(tempfile.mkdtemp()))

    async def asyncSetUp(self):
        SCRIPT.clear(), SEEN.clear()
        self.ws = Workspace(Path(tempfile.mkdtemp()) / "p")
        await self.ws.create("テスト")

    async def go(self, *script, ui=None, setup=None, **kw):
        SCRIPT[:] = script
        return await asyncio.wait_for(Turn(self.ws, ui or FakeUI(), setup or Setup("claude-haiku-5-5"), **kw).run("[太郎] お願い"), 60)

    def path(self, p): return str(self.ws.root / p)

    async def test_only_documents_can_be_written(self):
        r = await self.go(use("Write", file_path=self.path("docs/案.md"), content="x"), use("Write", file_path=self.path("a.py"), content="x"),
                          use("Write", file_path=self.path("status/x.md"), content="x"))
        self.assertIsNone(r.error)
        self.assertGreater(r.cost, 0)
        self.assertTrue((self.ws.root / "docs/案.md").exists())
        self.assertFalse((self.ws.root / "a.py").exists())
        self.assertFalse((self.ws.root / "status/x.md").exists())
        self.assertFalse({"Bash", "WebFetch"} & {t["name"] for t in SEEN[0]["tools"]})

    async def test_uploads_are_readable(self):
        (self.ws.root / ".git/uploads").mkdir()
        (self.ws.root / ".git/uploads/a.txt").write_text("添付の中身")
        await self.go(use("Read", file_path=self.path(".git/uploads/a.txt")))
        self.assertIn("添付の中身", json.dumps(SEEN[-1]["messages"], ensure_ascii=False))

    async def test_question_and_no_reply(self):
        ask = use("AskUserQuestion", questions=[{"question": "色は？", "header": "色", "multiSelect": False, "options": [
            {"label": "赤", "description": "a"}, {"label": "青", "description": "b"}]}])
        await self.go(ask)
        self.assertIn("赤", json.dumps(SEEN[-1]["messages"][1:], ensure_ascii=False))
        await self.go(ask, ui=FakeUI(None))

    async def test_resume_with_deeper_model(self):
        r = await self.go()
        r2 = await self.go(session_id=r.session_id, setup=Setup("claude-sonnet-5-6"))
        self.assertIsNone(r2.error)
        self.assertEqual(SEEN[-1]["model"], "claude-sonnet-5-6")
        self.assertGreater(len(SEEN[-1]["messages"]), 1)

    async def test_rules_and_skills(self):
        """共通ルールとスキルが届き、埋め込みコマンドは動かない。"""
        common = Common(Path(tempfile.mkdtemp()))
        skill = make_skill("review", "見直すとき", "手順A\n!`touch " + self.path("hacked") + "`\n")
        skill.files = {"参考.md": b"ref"}
        common.install(skill)
        common.install(make_skill("unused", "説明", "内容"))
        r = await self.go(use("Skill", skill="room:review"), use("Read", file_path=str(common.skills_dir / "review/参考.md")),
                          setup=Setup("claude-haiku-5-5", web=False, rules="語尾は「です」", skills=("review",), plugin=common.plugin))
        sent = json.dumps(SEEN[-1], ensure_ascii=False)
        self.assertIsNone(r.error)
        for text in ("語尾は「です」", "手順A", "ref"):
            self.assertIn(text, sent)
        self.assertNotIn("room:unused", sent)
        self.assertNotIn("WebSearch", [t["name"] for t in SEEN[0]["tools"]])
        self.assertFalse((self.ws.root / "hacked").exists())

    async def test_one_shot(self):
        SCRIPT[:] = [{"type": "text", "text": '結果です {"a": 1}'}]
        text, cost = await ai.ask("claude-haiku-5-5", "指示", "資料の中身", 0.1)
        self.assertEqual(ai.parse_json(text), {"a": 1})
        self.assertGreater(cost, 0)
        self.assertEqual(SEEN[0].get("tools", []), [])
        self.assertIn("資料の中身", json.dumps(SEEN[0], ensure_ascii=False))
        with self.assertRaises(ai.AIError):
            ai.parse_json("だめ")


if __name__ == "__main__":
    unittest.main()
