"""偽のClaude APIを立てて、許可・質問・企画モードの制限・停止・再開を通しで確かめる。"""
import asyncio
import json
import os
import re
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.agent import SHARE, Decision, Setup, Turn
from app.common import Common, make_skill
from app.workspace import Workspace

SCRIPT, SEEN = [], []


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])) or b"{}")
        if "count_tokens" in self.path:
            return self.reply(b'{"input_tokens":10}', "application/json")
        main = any(t.get("name") == "Edit" for t in body.get("tools", []))
        if main:
            SEEN.append(body)
        block = SCRIPT.pop(0) if main and SCRIPT else {"type": "text", "text": "終わりました"}
        if callable(block):
            block = block(json.dumps(body, ensure_ascii=False))
        tool = block["type"] == "tool_use"
        start = {**block, "input": {}} if tool else {"type": "text", "text": ""}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])} if tool else {"type": "text_delta", "text": block["text"]}
        events = [
            {"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "model": body["model"],
             "content": [], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1000, "output_tokens": 1}}},
            {"type": "content_block_start", "index": 0, "content_block": start},
            {"type": "content_block_delta", "index": 0, "delta": delta},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use" if tool else "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 50}},
            {"type": "message_stop"}]
        self.reply("".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode(), "text/event-stream")

    def reply(self, data, kind):
        self.send_response(200)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def use(name, **data):
    use.n += 1
    return {"type": "tool_use", "id": f"toolu_{use.n}", "name": name, "input": data}
use.n = 0


class FakeUI:
    share_limit = 10_000_000

    def __init__(self, decision=None):
        self.decision = decision or Decision("once")
        self.asked, self.data, self.texts, self.shared = [], [], [], []
        self.turn = None

    async def text(self, t): self.texts.append(t)
    async def status(self, t): pass
    async def share(self, path, caption, final): self.shared.append((path.name, final))
    async def ask(self, qs): return {q["question"]: "赤" for q in qs}

    async def approve(self, tool, data, reason):
        self.asked.append(tool)
        self.data.append(data)
        if self.decision == "stop":
            await self.turn.stop()
            return Decision("timeout")
        return self.decision


class AgentTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.home = tempfile.mkdtemp()
        os.environ.update(ANTHROPIC_BASE_URL=f"http://127.0.0.1:{cls.server.server_port}", ANTHROPIC_API_KEY="test",
                          HOME=cls.home, CLAUDE_CONFIG_DIR=cls.home + "/.claude", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")

    async def asyncSetUp(self):
        SCRIPT.clear(); SEEN.clear()
        self.ws = Workspace(Path(tempfile.mkdtemp()) / "p")
        await self.ws.create("テスト")

    async def go(self, ui, *script, **kw):
        SCRIPT[:] = script
        turn = Turn(self.ws, ui, kw.pop("setup", Setup("claude-sonnet-5-6")), planning=kw.pop("planning", False), **kw)
        ui.turn = turn
        return await asyncio.wait_for(turn.run("お願い"), 60)

    def path(self, p): return str(self.ws.root / p)

    async def test_approve_then_commit_and_undo(self):
        ui = FakeUI()
        r = await self.go(ui, use("Write", file_path=self.path("a.txt"), content="hi\n"))
        self.assertIsNone(r.error)
        self.assertEqual(ui.asked, ["Write"])
        self.assertGreater(r.cost, 0)
        change = await self.ws.commit("a")
        self.assertEqual([f[2] for f in change.files], ["a.txt"])
        await self.ws.undo(change.sha)
        self.assertFalse((self.ws.root / "a.txt").exists())

    async def test_deny_reason_reaches_claude(self):
        ui = FakeUI(Decision("deny", "別の名前で"))
        await self.go(ui, use("Write", file_path=self.path("a.txt"), content="hi"))
        self.assertFalse((self.ws.root / "a.txt").exists())
        self.assertIn("別の名前で", json.dumps(SEEN[-1]["messages"], ensure_ascii=False))

    async def test_always_stops_asking(self):
        ui = FakeUI(Decision("always"))
        r = await self.go(ui, use("Write", file_path=self.path("a.txt"), content="1"), use("Write", file_path=self.path("b.txt"), content="2"))
        self.assertEqual(ui.asked, ["Write"])
        self.assertTrue((self.ws.root / "b.txt").exists())
        self.assertEqual(r.mode, "acceptEdits")

    async def test_docs_are_free_but_bash_asks(self):
        ui = FakeUI()
        await self.go(ui, use("Write", file_path=self.path("docs/新規.md"), content="x"), use("Bash", command="touch z", description="作る"))
        self.assertEqual(ui.asked, ["Bash"])
        self.assertTrue((self.ws.root / "docs/新規.md").exists())

    async def test_question(self):
        ui = FakeUI()
        await self.go(ui, use("AskUserQuestion", questions=[{"question": "色は？", "header": "色", "multiSelect": False,
                      "options": [{"label": "赤", "description": "a"}, {"label": "青", "description": "b"}]}]))
        self.assertIn("赤", json.dumps(SEEN[-1]["messages"][1:], ensure_ascii=False))

    async def test_planning_cannot_touch_code(self):
        ui = FakeUI()
        await self.go(ui, use("Write", file_path=self.path("a.py"), content="x"), use("Write", file_path=self.path("docs/案.md"), content="x"), planning=True)
        self.assertFalse((self.ws.root / "a.py").exists())
        self.assertTrue((self.ws.root / "docs/案.md").exists())
        self.assertNotIn("Bash", [t["name"] for t in SEEN[0]["tools"]])

    async def test_share(self):
        ui = FakeUI()
        await self.go(ui, use(SHARE, path="README.md", caption="c", final=True), use(SHARE, path="../../../etc/passwd"))
        self.assertEqual(ui.shared, [("README.md", True)])
        self.assertEqual(ui.asked, [])

    async def test_stop_and_resume(self):
        ui = FakeUI("stop")
        r = await self.go(ui, use("Bash", command="touch z", description="作る"))
        self.assertIsNone(r.error)
        self.assertFalse((self.ws.root / "z").exists())
        self.assertTrue(r.session_id)
        r2 = await self.go(FakeUI(), session_id=r.session_id)
        self.assertIsNone(r2.error)
        self.assertGreater(len(SEEN[-1]["messages"]), 1)

    async def test_rules_and_skills(self):
        """共通ルールとスキルが届き、スキルから許可を飛ばせない。"""
        common = Common(Path(tempfile.mkdtemp()))
        skill = make_skill("review", "見直すとき", "手順A\n!`touch " + self.path("hacked") + "`\n")
        skill.files = {"参考.md": b"ref"}
        common.install(skill)
        common.install(make_skill("unused", "説明", "内容"))
        # 取り除く処理をすり抜けた場合でも、埋め込みコマンドは動かないことを見る
        setup = Setup("claude-sonnet-5-6", rules="語尾は「です」", skills=("review",), plugin=common.plugin)
        for planning in (False, True):
            SEEN.clear()
            ui = FakeUI()
            r = await self.go(ui, use("Skill", skill="room:review"), use("Read", file_path=str(common.skills_dir / "review/参考.md")),
                              setup=setup, planning=planning)
            sent = json.dumps(SEEN[-1], ensure_ascii=False)
            self.assertIsNone(r.error)
            self.assertIn("語尾は「です」", sent)
            self.assertIn("手順A", sent)
            self.assertIn("ref", sent)
            self.assertNotIn("room:unused", sent)
            self.assertEqual(ui.asked, [])
            self.assertFalse((self.ws.root / "hacked").exists())
            self.assertNotIn("EnterWorktree", sent)

    async def test_allowed_commands_and_web(self):
        ui = FakeUI()
        setup = Setup("claude-sonnet-5-6", web=False, commands=("touch ok",), effort="low")
        await self.go(ui, use("Bash", command="touch ok", description="a"), use("Bash", command="touch ok && touch ng", description="b"), setup=setup)
        self.assertEqual(ui.asked, ["Bash"])
        self.assertFalse({"WebSearch", "WebFetch"} & {t["name"] for t in SEEN[0]["tools"]})
        self.assertIn("low", json.dumps(SEEN[0].get("output_config", {})))

    async def test_plan_mode(self):
        """計画はファイルに書かれ、その中身が許可の画面に渡る。"""
        def write_plan(body):
            path = re.search(r"/[^\s\"\\\\]*/plans/[\w-]+\.md", body).group()
            return use("Write", file_path=path, content="1. やる")
        ui = FakeUI()
        r = await self.go(ui, write_plan, use("ExitPlanMode"), mode="plan")
        self.assertEqual(ui.asked, ["ExitPlanMode"])
        self.assertIn("1. やる", ui.data[-1].get("plan", ""))
        self.assertEqual(r.mode, "default")

    async def test_whole_bot_turn(self):
        """依頼から、許可ボタン、コミット、#出力、#資料 の更新まで。"""
        import types
        from app.bot import Bot
        from app.config import Config
        from app.store import Store
        from tests.test_discord import Chan, click, guild
        data = Path(tempfile.mkdtemp())
        bot = Bot(Config("x", 1, data, "claude-haiku-5-5", "claude-sonnet-5-6", 10, 30, 2, 1), Store(":memory:"))
        g = guild(); docs, out, thread = Chan(g), Chan(g), Chan(g)
        thread.name, thread.mention = "作って", "<#1>"
        bot.get_channel = {docs.id: docs, out.id: out}.get
        bot.store.run("INSERT INTO projects(category_id,name,docs_ch,out_ch,member_role,dev_role) VALUES(7,'企画',?,?,1,2)", docs.id, out.id)
        bot.store.run("INSERT INTO threads(thread_id,category_id) VALUES(?,7)", thread.id)
        await bot.space(7).create("企画")
        SCRIPT[:] = [use("Write", file_path=str(bot.space(7).root / "a.txt"), content="hi")]
        bot.queues[thread.id] = ["作って"]
        task = asyncio.create_task(bot.work_loop(thread, 7))
        for _ in range(200):
            await asyncio.sleep(0.1)
            if hit := [m for m in thread.messages if "保存" in m.content]:
                break
        await hit[0].kw["view"].once.callback(click())
        await asyncio.wait_for(task, 60)
        self.assertTrue(any("✅ 完了" in m.content for m in thread.messages))
        self.assertTrue(any("変更点" in m.content for m in out.messages))
        self.assertEqual(len(docs.messages), 5)
        self.assertGreater(bot.store.used(7), 0)
        self.assertTrue(bot.store.one("SELECT session_id FROM threads")[0])
        self.assertEqual(bot.store.one("SELECT COUNT(*) FROM commits")[0], 1)


if __name__ == "__main__":
    unittest.main()
