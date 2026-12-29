"""会議、投票、テストプレイ、共通の場所、運用の見守り、録音の受け渡しを確かめる。"""
import asyncio
import dataclasses
import json
import sqlite3
import tarfile
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from app import plaza, polls, rooms, tracker, upkeep, when
from app.store import Store, now
from app.workspace import JST
from tests.fakes import File, Msg, Press, Thread
from tests.test_flow import Base
from app.ui import HANDLERS, explain_error

DAY = 86400


def soon(days=0, hour=21):
    return f"{datetime.now(JST) + timedelta(days=days):%Y-%m-%d} {hour}:00"


class RoomsTest(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # 時刻に左右されないように、静かな時間は使わない
        self.bot.settings.set(0, "quiet_from", "0")
        self.bot.settings.set(0, "quiet_to", "0")
        await self.cmd("setup", self.boss, None)
        for u in (self.taro, self.hana):
            u.roles.append(self.g.get_role(int(self.store.meta("member_role"))))

    def place(self, key, c=None): return self.g.channels[self.store.place(self.c if c is None else c, key)]
    def room(self): return self.store.one("SELECT * FROM rooms ORDER BY thread_id DESC")
    def thread(self): return self.g.channels[self.room()["thread_id"]]

    async def hit(self, act, user, a=0, b=0, channel=None, message=None):
        """番号を自分で決めてボタンを押す。"""
        i = Press(user, self.g, channel or self.place("board", 0), self.bot)
        i.message = message or i.message
        try:
            await HANDLERS[act](self.bot, i, a, b)
        except Exception as e:
            await explain_error(i, e)
        return i

    async def write(self, thread, user, text, *files):
        m = Msg(thread, text, user)
        m.attachments = list(files)
        thread.messages.append(m)
        await self.bot.on_message(m)
        return m

    async def meet(self, at=None, topics=""):
        i = await self.press("meet_new", self.taro, channel=self.place("meet"))
        done = await i.fill("定例会議", at or soon(3), topics)
        self.assertIn("作りました", done.said)
        return self.thread()

    def fields(self):
        row = self.room()
        return {f.name: f.value for f in rooms.card(self.bot, row)["embed"].fields}

    # ---- 会議 ----
    async def test_meeting(self):
        await self.start()
        n, _ = await self.make_issue()
        self.store.set_issue(self.c, n, status="対応中", assignee_id=self.hana.id, active_at=now() - 9 * DAY)
        await self.cmd("release set", self.boss, self.ch("plan_ch"), "展示会", "2099-01-10")
        t = await self.meet(topics="タイトルの案\n- 音の担当")
        self.assertIn(str(self.hana.id), t.text())
        f = self.fields()
        self.assertIn("音の担当", f["🗒️ 話したいこと"])
        self.assertIn("すり抜ける", f["⏰ 止まっていそうなこと"])
        self.assertIn("展示会", f["🚩 近い公開予定"])
        # 出欠と進捗
        await self.press("rsvp_yes", self.taro, t.id, t)
        await self.press("rsvp_no", self.hana, t.id, t)
        self.assertIn("企画のメンバー", (await self.press("rsvp_yes", self.out, t.id, t)).said)
        await (await self.press("room_report", self.hana, t.id, t)).fill("絵を2枚\n次の案", "", "時間が足りない")
        again = await self.press("room_report", self.hana, t.id, t)
        self.assertEqual([x.default for x in again.modal.fields], ["絵を2枚\n次の案", None, "時間が足りない"])
        self.assertIn("時間が足りない", self.fields()["📣 進捗"])
        # スレッドに書くだけで記録になる
        m = await self.write(t, self.taro, "決定：主人公は剣を持つ\n宿題：敵の絵を3枚 / 花子 / 2099-01-05\nただの会話")
        self.assertEqual(m.reactions, ["✅"])
        talk = await self.write(t, self.hana, "音は来週までに作る")
        self.assertEqual(talk.reactions, [])
        for emoji, who in (("📌", self.taro), ("📌", self.taro), ("👍", self.taro), ("📝", self.out)):
            await self.bot.on_raw_reaction_add(types.SimpleNamespace(guild_id=1, member=who, user_id=who.id, channel_id=t.id, message_id=talk.id, emoji=emoji))
        f = self.fields()
        self.assertIn("音は来週までに作る", f["決まったこと（2）"])
        self.assertIn("敵の絵を3枚 / 花子", f["宿題（1）"])
        self.assertEqual(rooms.todos(self.store, self.c, self.hana.id)[0]["due"], "2099-01-05")
        # 終える（Claudeが足したものも、人が確かめてから残る）
        self.replies.append(json.dumps({"summary": "敵の話をした", "decisions": ["色は青"], "todos": ["音を1つ /  / 1/20"], "open": ["題名"]}, ensure_ascii=False))
        end = await self.press("room_end", self.taro, t.id, t)
        self.assertIn("色は青", end.said)
        self.assertEqual(self.room()["status"], "open")
        self.assertIn("主人公は剣を持つ", self.asked[-1][2])
        edit = await end.click("直す")
        edit = await edit.fill("敵の話をした", "主人公は剣を持つ\n色は緑", "敵の絵を3枚 / 花子 / 2099-01-05\n音を1つ / 太郎", "題名")
        await edit.click("この内容で残す")
        ws = self.bot.space(self.c)
        decided = ws.read("docs/決定事項.md")
        self.assertEqual((decided.count("剣を持つ"), decided.count("色は緑"), decided.count("色は青")), (1, 1, 0))
        doc = next(v for k, v in ws.documents().items() if "議事録" in k)
        for x in ("敵の話をした", "- 出る: 太郎", "音を1つ / 太郎", "- 題名", "時間が足りない"):
            self.assertIn(x, doc)
        self.assertEqual(self.room()["status"], "done")
        # やり直しても、二重に残さない
        self.replies.append("{}")
        redo = await self.press("room_end", self.taro, t.id, t)
        await redo.click("この内容で残す")
        self.assertEqual(ws.read("docs/決定事項.md").count("色は緑"), 1)
        self.assertEqual(len(rooms.todos(self.store, self.c)), 2)
        self.assertEqual(sum("議事録" in k for k in ws.documents()), 1)
        # 宿題をIssueにする、終わりにする
        i = await self.press("todo_issue", self.hana, t.id, t)
        todo = rooms.todos(self.store, self.c)[0]
        made = await self.pick(i, str(todo["id"]))
        self.assertIn("登録しました", (await made.click("登録する")).said)
        listed = await self.press("todos", self.hana, channel=self.place("meet"))
        await self.pick(listed, str(todo["id"]))
        self.assertEqual(len(rooms.todos(self.store, self.c)), 1)
        # 次の会議の議題に、残りの宿題が出る
        await self.meet(soon(5))
        self.assertIn("音を1つ", self.fields()["📝 残っている宿題"])

    async def test_topics_and_extra_meeting(self):
        await self.start()
        box = self.place("meet")

        async def propose(user, text):
            return await (await self.press("topic_new", user, channel=box)).fill(text)
        self.assertIn("企画のメンバー", (await self.press("topic_new", self.out, channel=box)).said)
        self.assertIn("次の会議の議題", (await propose(self.taro, "難しさを下げるか")).said)
        await propose(self.taro, "音の担当")
        hard, sound = rooms.notes(self.store, 0, "topic", category_id=self.c)
        card = box.get_partial_message(sound["message_id"])
        self.assertIn("自分が出した", (await self.press("topic_up", self.taro, sound["id"], box)).said)

        async def back():
            i = Press(self.hana, self.g, box, self.bot)
            i.message = card
            await HANDLERS["topic_up"](self.bot, i, self.c, sound["id"])
            return i
        self.assertIn("ほか1人", (await back()).said)
        self.assertNotIn("話したい人", (await back()).said)   # もう一度押すと取り消し
        await back()
        self.assertIn("音の担当（太郎）　🙋1", box.messages[-1].kw["embed"].description)
        # 臨時会議には、その話だけを載せる
        i = await self.press("meet_extra", self.hana, hard["id"], box)
        self.assertEqual(i.modal.fields[0].default, "難しさを下げるか")
        await i.fill("難しさを下げるか", "")
        extra = self.thread()
        self.assertIn("臨時会議です。**今から", extra.text())
        self.assertIn(f"<@{self.taro.id}>", extra.text())
        self.assertNotIn("音の担当", self.fields()["🗒️ 話したいこと"])
        self.assertEqual([n["text"] for n in rooms.notes(self.store, 0, "topic", category_id=self.c)], ["音の担当"])
        # 次の会議には、ためた議題が載り、あとから出したものも加わる
        t = await self.meet()
        self.assertIn(when.show(when.parse(soon(3))), (await propose(self.hana, "絵の色")).said)
        lines = self.fields()["🗒️ 話したいこと"].splitlines()
        self.assertIn("音の担当", lines[0])   # 話したい人が多い順
        self.assertIn("絵の色", lines[1])
        # 結論が出なかったことは、次に回す。やり直しても1つだけ
        self.bot.cfg = dataclasses.replace(self.bot.cfg, ai=False)
        for _ in range(2):
            end = await self.press("room_end", self.taro, t.id, t)
            edit = await (await end.click("直す")).fill("", "", "", "題名をどうするか")
            await edit.click("この内容で残す")
        self.assertEqual([n["text"] for n in rooms.notes(self.store, 0, "topic", category_id=self.c)], ["題名をどうするか"])

    async def test_bring_a_thread_to_a_meeting(self):
        await self.start()
        thread = await self.topic(kind="talk_ch")
        i = await self.press("thread_meet", self.taro, thread.id, thread)
        self.assertIn("次の会議", (await i.click("次の会議で話す")).said)
        self.assertIn("もう次の会議", (await i.click("次の会議で話す")).said)
        self.assertIn(f"<#{thread.id}>", rooms.notes(self.store, 0, "topic", category_id=self.c)[0]["text"])
        await (await i.click("臨時会議")).fill("すり抜け", soon(2))
        self.assertEqual((self.room()["link"], self.room()["at"]), ("臨時", when.parse(soon(2))))

    async def test_bot_suggests_topics(self):
        await self.start()
        n, _ = await self.make_issue()
        self.store.set_issue(self.c, n, status="対応中", assignee_id=self.taro.id, active_at=now() - 9 * DAY)
        rooms.add_todo(self.store, self.c, 0, "絵を描く / 花子 / 2020-01-01")
        box = self.place("meet")

        def said(): return [m for m in box.messages if "💡" in m.content]
        with patch("app.when.hour", return_value=8):
            await self.bot.patrol_once()
        self.assertEqual(said(), [])
        with patch("app.when.hour", return_value=12):
            await self.meet(soon(1))   # 会議が近ければ、声をかけない
            await self.bot.patrol_once()
            self.assertEqual(said(), [])
            self.store.run("UPDATE rooms SET status='done'")
            self.bot.settings.set(self.c, "suggest", "off")
            await self.bot.patrol_once()
            self.assertEqual(said(), [])
            self.bot.settings.set(self.c, "suggest", "on")
            for _ in range(2):
                await self.bot.patrol_once()
            self.assertEqual(len(said()), 1)
            self.assertIn("9日止まっている", said()[0].content)
            self.assertIn("絵を描く", said()[0].content)
            self.store.run("DELETE FROM notices WHERE key LIKE 'suggest:%'")   # 次の日も、同じことは出さない
            await self.bot.patrol_once()
            self.assertEqual(len(said()), 1)
        note = self.store.one("SELECT * FROM notes WHERE kind='suggest'")["id"]
        i = await self.press("meet_extra", self.taro, note, box)
        self.assertIn("絵を描く", i.modal.fields[0].default)
        await self.press("suggest_add", self.taro, note, box)
        self.assertEqual(len(rooms.notes(self.store, 0, "topic", category_id=self.c)), 2)
        self.assertIn("もうありません", (await self.press("suggest_add", self.taro, note, box)).said)

    async def test_take_over_a_running_project(self):
        old = self.gh.new_issue("前からある作業")
        self.gh.new_issue("担当がいる作業")["assignees"] = [{"login": "someone"}]
        self.gh.papers = {"README.md": "# 遊び方", "docs/企画書.md": "剣と魔法", "node_modules/x/README.md": "x", "LICENSE.md": "MIT", "src/note.md": "x"}
        self.assertIn("管理者だけ", (await self.hit("take_new", self.taro)).said)
        i = await self.hit("take_new", self.boss)
        self.assertIn("形か", (await i.fill("ゲーム", "リポジトリ")).said)
        i = await i.fill("ゲーム", "https://github.com/me/game")
        for x in ("Issue: 2件", "`README.md`、`docs/企画書.md`"):
            self.assertIn(x, i.said)
        self.assertNotIn("LICENSE", i.said)
        self.assertEqual(self.store.projects(), [])   # 確かめるまで作らない
        self.assertIn("引き継ぎました", (await i.click("引き継ぐ")).said)
        self.c = self.store.projects()[0]["category_id"]
        self.assertEqual((self.p()["repo"], self.p()["confirmed"], self.p()["lead_id"]), ("me/game", 1, self.boss.id))
        ws = self.bot.space(self.c)
        self.assertIn("剣と魔法", ws.read("docs/引き継ぎ/docs_企画書.md"))
        self.assertIn("遊び方", ws.read("README.md"))
        self.assertIn("つながっています", (await (await self.hit("take_new", self.boss)).fill("二つ目", "me/game")).said)
        # 前からあるIssueの担当になる
        await self.cmd("invite", self.boss, self.ch("plan_ch"), self.taro)
        i = await self.press("issue_pick", self.taro, channel=self.ch("progress_ch"))
        self.assertEqual([o.value for o in i.view.children[0].options], [str(old["number"])])
        await (await self.pick(i, str(old["number"]))).fill("src")
        self.assertEqual(self.issue(old["number"])["assignee_id"], self.taro.id)
        # 状況をまとめる。書いても、文書を貼ってもよい
        t = self.thread()
        await (await self.press("take_say", self.taro, t.id, t)).fill("1面まで動く", "2Dで作る", "音を入れる / 太郎", "保存は壊れやすい")
        paper = "# 引き継ぎ\n- 無関係\n## 決まっていること\n- 2Dで作る\n- 日本語だけ\n## 残っていること\n- [ ] 敵を増やす\n- [x] 終わった作業\n"
        await self.write(t, self.boss, "", File("メモ 1.md", paper.encode()))
        self.assertIn("決まったこと 1件、宿題 1件", t.text())
        self.assertIn("日本語だけ", ws.read("docs/引き継ぎ/メモ_1.md"))
        await (await self.press("room_end", self.taro, t.id, t)).click("この内容で残す")
        self.assertEqual(ws.read("docs/決定事項.md").count("2Dで作る"), 1)
        doc = next(v for k, v in ws.documents().items() if "引き継ぎ/20" in k)
        for x in ("1面まで動く", "保存は壊れやすい", "敵を増やす"):
            self.assertIn(x, doc)
        # まとめてIssueにする
        left = rooms.todos(self.store, self.c)
        self.assertEqual([x["text"] for x in left], ["音を入れる", "敵を増やす"])
        i = await self.pick(await self.press("todo_issues", self.taro, t.id, t), *[str(x["id"]) for x in left])
        self.assertIn("2件を登録", (await i.click("登録する")).said)
        self.assertIn("2件", i.said)
        self.assertEqual({"音を入れる", "敵を増やす"} - {x["title"] for x in self.gh.items.values()}, set())
        self.assertIn("残っている作業はありません", (await self.press("todo_issues", self.taro, t.id, t)).said)

    async def test_documents_follow_github(self):
        self.gh.papers = {"README.md": "# 剣のゲーム\n\n魔法陣を育てるゲームです。\n\n## 遊び方", "docs/仕様.md": "古い仕様"}
        await (await (await self.hit("take_new", self.boss)).fill("ゲーム", "me/game")).click("引き継ぐ")
        self.c = self.store.projects()[0]["category_id"]
        ws, docs = self.bot.space(self.c), self.ch("docs_ch")

        def shown(path):
            row = self.store.one("SELECT * FROM docs WHERE path=?", path)
            return self.g.channels[row["thread_id"]].text() if row else None
        # 概要と企画書は、ひな形のままにしない
        self.assertIn("魔法陣を育てる", shown("README.md"))
        self.assertIn("魔法陣を育てる", shown("docs/企画書.md"))
        t = self.thread()
        await (await self.press("take_say", self.boss, t.id, t)).fill("1面まで動く", "", "音を入れる", "")
        await (await self.press("room_end", self.boss, t.id, t)).click("この内容で残す")
        # 進み具合は企画書に書かず、自動の「今の状況」に任せる
        self.assertNotIn("1面まで動く", shown("docs/企画書.md"))
        await self.bot.patrol_once()
        self.assertIn("音を入れる", shown("docs/今の状況.md"))
        self.assertIn("blob/main/docs/仕様.md", shown("docs/今の状況.md"))
        # GitHubで変わったら追いかける。消えた文書は外す
        self.gh.papers = {"README.md": "# 剣のゲーム\n\n新しい説明です。", "docs/計画.md": "次の計画"}
        await self.go_poll()
        self.assertIn("古い仕様", shown("docs/引き継ぎ/docs_仕様.md"))   # 変更がなければ、取りにいかない
        self.gh.base_sha = "b2"
        await self.go_poll()
        self.assertIn("新しい説明", shown("README.md"))
        self.assertIsNone(shown("docs/引き継ぎ/docs_仕様.md"))
        self.assertIn("次の計画", shown("docs/引き継ぎ/docs_計画.md"))
        # 人やClaudeが直した企画書は、上書きしない
        await ws.write("docs/企画書.md", "# 直した企画書", "x")
        self.gh.base_sha = "b3"
        await self.go_poll()
        self.assertEqual(ws.read("docs/企画書.md"), "# 直した企画書")
        # 手で更新。1つ失敗しても、ほかは更新する
        real = Thread.send
        async def broken(me, content="", **kw):
            if "役割" in content:
                raise discord.HTTPException(MagicMock(status=500), "x")
            return await real(me, content, **kw)
        self.store.run("DELETE FROM docs")
        with patch.object(Thread, "send", broken), self.assertLogs("app.docs_sync", "ERROR"):
            i = await self.press("docs_new", self.boss, channel=self.ch("plan_ch"))
        self.assertIn("出せなかった文書: docs/役割分担.md", i.said)
        self.assertIn("直した企画書", shown("docs/企画書.md"))
        self.assertNotIn("出せなかった", (await self.press("docs_new", self.boss, channel=self.ch("plan_ch"))).said)
        self.assertTrue(docs.messages)

    async def test_state_follows_work(self):
        await self.start()
        ws = self.bot.space(self.c)

        async def state():
            await self.bot.patrol_once()
            return ws.read("docs/今の状況.md")
        t = await self.topic()
        self.assertIn(f"すり抜け → <#{t.id}>", (await state()).split("まだIssueになっていないバグ報告")[1])
        n, _ = await self.make_issue()
        self.gh.new_issue("絵を描く")
        await self.go_poll()
        text = await state()
        self.assertIn(f"#{n} ジャンプで壁をすり抜ける（募集中・担当なし）", text.split("直っていない不具合")[1])
        self.assertIn("絵を描く", text.split("残っていること")[1])
        pr = self.gh.new_pull("壁を直す", "taro", f"{n}-wall", f"Closes #{n}")
        await self.go_poll()
        self.gh.merge(pr, closes=n)
        await self.go_poll()
        await self.press("fixed", self.hana, n)
        text = await state()
        self.assertIn("壁を直す", text.split("最近取り込んだ変更")[1])
        self.assertNotIn("直っていない不具合", text)
        # 変わらなければ、履歴を増やさない
        before = await ws._git("rev-parse", "HEAD")
        await state()
        self.assertEqual(await ws._git("rev-parse", "HEAD"), before)

    async def test_handover_is_absorbed(self):
        self.gh.papers = {"README.md": "# 剣\n\n魔法陣のゲームです。", "docs/仕様.md": "敵は3種類"}
        await (await (await self.hit("take_new", self.boss)).fill("ゲーム", "me/game")).click("引き継ぐ")
        self.c = self.store.projects()[0]["category_id"]
        await self.cmd("invite", self.boss, self.ch("plan_ch"), self.taro)
        ws, t, plan = self.bot.space(self.c), self.thread(), self.ch("plan_ch")
        await (await self.press("take_say", self.boss, t.id, t)).fill("", "2Dで作る", "終わった作業", "")
        await ws.decide("2Dで作る", "管理")
        await self.cmd("setup", self.boss, None)
        labels = lambda: [x.item.label for x in plan.messages[-1].kw["view"].children]
        self.assertIn("引き継ぎを資料にまとめる", labels())
        self.assertIn("まとめ役か", (await self.press("take_plan", self.taro, channel=plan)).said)

        async def read(answer):
            self.replies.append(answer)
            i = await self.press("take_plan", self.boss, channel=plan)
            self.assertIn("Opus", i.said)
            await i.click("読んでもらう")
            await asyncio.gather(*self.bot.tasks)
        good = ("===企画書===\n# 企画書: ゲーム\n\n## 主な内容\n\n敵は3種類で、魔法陣を育てて戦う。強さは陣の大きさで決まる。\n===決定事項===\n- 2Dで作る\n- 敵は3種類\n"
                "===ルール===\n- 保存の処理を変える前に相談する\n===残っていること===\n- 音を入れる\n===確かめたいこと===\nなし")
        # 途中で切れた返事では、何も変えない
        await read(good[:120])
        self.assertIn("途中で切れた", plan.text())
        self.assertIn("取り消され", (await self.press("take_ok", self.boss, channel=plan)).said)
        await read(good)
        self.assertEqual(self.asked[-1][0], "claude-opus-5-6")
        self.assertIn("敵は3種類", self.asked[-1][2])
        self.assertTrue((ws.root / "docs/引き継ぎ/docs_仕様.md").exists())   # 確かめるまで片付けない
        self.assertNotIn("**確かめたいこと**", plan.text())
        await self.press("take_ok", self.boss, channel=plan)
        self.assertIn("魔法陣を育てて戦う", ws.read("docs/企画書.md"))
        decided = ws.read("docs/決定事項.md")
        self.assertEqual((decided.count("2Dで作る"), decided.count("敵は3種類")), (1, 1))
        self.assertIn("保存の処理", ws.rules())
        self.assertEqual([x["text"] for x in rooms.todos(self.store, self.c)], ["音を入れる"])
        self.assertFalse(any("引き継ぎ" in k for k in ws.documents()))
        self.assertIsNone(self.store.one("SELECT 1 FROM docs WHERE path LIKE '%引き継ぎ%'"))
        self.assertIn("敵は3種類", ws.read("old/引き継ぎ/docs_仕様.md"))
        self.assertNotIn("引き継ぎを資料にまとめる", labels())
        self.assertIn("片付いています", (await self.press("take_plan", self.boss, channel=plan)).said)
        # そのあとGitHubが変わっても、写しは戻さず、概要だけを合わせる
        self.gh.base_sha, self.gh.papers = "b2", {"README.md": "# 剣\n\n新しい概要です。", "docs/仕様.md": "敵は4種類"}
        await self.go_poll()
        self.assertIn("新しい概要", ws.read("README.md"))
        self.assertFalse(any("引き継ぎ" in k for k in ws.documents()))
        self.assertIn("魔法陣を育てて戦う", ws.read("docs/企画書.md"))

    # ---- DiscordからGitHubを操作する ----
    async def test_issue_from_discord(self):
        await self.start()
        i = await self.press("issues", self.taro, channel=self.ch("progress_ch"))
        new = await (await i.click("新しく作る")).fill("音を足す", "ジャンプの音", "- 鳴る")
        self.assertIn("登録しました", (await new.click("登録する")).said)
        n = max(self.gh.items)
        self.assertNotIn("話し合いから作成", self.gh.items[n]["body"])
        i = await self.pick(await self.press("issues", self.taro, channel=self.ch("progress_ch")), str(n))
        self.assertIn("ジャンプの音", i.embed.description)
        await (await self.press("issue_say", self.taro, n)).fill("今週やります")
        found = await (await (await self.press("issues", self.taro)).click("探す")).fill(f"#{n}")
        self.assertIn("今週やります", str(found.embed.to_dict()))
        self.assertIn("見つかりません", (await (await (await self.press("issues", self.taro)).click("探す")).fill("ない言葉")).said)
        # 直す。書いている間にGitHubで変わったら、上書きしない
        edit = await self.press("issue_edit", self.taro, n)
        self.gh.items[n]["body"] = "ほかの人が直した"
        self.assertIn("GitHubで本文が変わりました", (await edit.fill("題", "本文")).said)
        await (await self.press("issue_edit", self.taro, n)).fill("効果音を足す", "新しい本文")
        self.assertEqual((self.gh.items[n]["title"], self.gh.items[n]["body"], self.issue(n)["title"]), ("効果音を足す", "新しい本文", "効果音を足す"))
        self.gh.items[n]["body"] = "長" * 5000
        long = await self.press("issue_edit", self.taro, n)
        self.assertEqual(len(long.modal.fields), 1)
        await long.fill("効果音")
        self.assertEqual(len(self.gh.items[n]["body"]), 5000)
        # 閉じる、開き直す
        await (await self.press("issue_close", self.taro, n)).click("終わった")
        self.assertEqual((self.gh.items[n]["state"], self.issue(n)["status"]), ("closed", "完了"))
        await self.go_poll()
        self.assertNotIn("GitHubでIssueが閉じられ", self.ch("progress_ch").text())
        await self.press("issue_reopen", self.taro, n)
        self.assertEqual((self.gh.items[n]["state"], self.issue(n)["status"]), ("open", "募集中"))
        self.assertIn("企画のメンバー", (await self.press("issue_close", self.out, n)).said)

    async def test_merge_from_discord(self):
        await self.start()
        n, thread = await self.make_issue()
        pr = self.gh.new_pull("壁を直す", "taro", f"{n}-wall", f"Closes #{n}")
        await self.go_poll()
        k = pr["number"]
        i = await self.pick(await self.press("pulls", self.hana, channel=self.ch("progress_ch")), str(k))
        self.assertIn("できます", str(i.embed.to_dict()))
        self.assertIn("まとめ役", (await self.press("pr_merge", self.hana, k)).said)
        for change, why in (({"mergeable": False}, "競合"), ({"draft": True}, "下書き")):
            pr.update(change)
            self.assertIn(why, (await self.press("pr_merge", self.boss, k)).said)
            pr.update(mergeable=True, draft=False)
        for ci, why in (("failure", "失敗しています"), ("running", "途中")):
            self.gh.ci_result = ci
            self.assertIn(why, (await self.press("pr_merge", self.boss, k)).said)
        self.gh.ci_result = "success"
        i = await self.press("pr_merge", self.boss, k)
        self.assertEqual(pr["state"], "open")   # 確認の前には取り込まない
        self.assertIn("マージしました", (await i.click("マージする")).said)
        self.assertEqual(pr["method"], "merge")
        self.assertIn("確認をお願いします", thread.text())
        self.assertIn("もう閉じて", (await self.press("pr_merge", self.boss, k)).said)
        other = self.gh.new_pull("やめる", "hana", "x")
        await self.go_poll()
        self.assertIn("作った人か", (await self.press("pr_close", self.taro, other["number"])).said)
        await (await self.press("pr_close", self.hana, other["number"])).click("閉じる")
        self.assertEqual(other["state"], "closed")

    # ---- Claudeが話し合いを読む ----
    async def test_ai_can_read_forums(self):
        from app import bot as bot_module, talk
        await self.start()
        n, bug = await self.make_issue()
        idea = await self.topic(kind="talk_ch")
        await self.write(idea, self.taro, "色は青がいい")
        text = await talk.sync(self.bot, self.c)
        self.assertIn(f"Issue #{n}", text)
        self.assertIn("議論: すり抜け", text)
        home = self.bot.space(self.c).root / ".git/talk"
        self.assertIn("色は青がいい", (home / f"{idea.id}.md").read_text())
        self.assertIn("すり抜ける", (home / "GitHub.md").read_text())
        self.assertFalse(any("talk" in k for k in self.bot.space(self.c).documents()))
        # 変わっていないスレッドは読み直さない
        with patch.object(talk, "lines", AsyncMock(return_value=["x"])) as read:
            await talk.sync(self.bot, self.c)
            self.assertEqual(read.await_count, 1)   # #企画 だけ
        # ボットが止まっている間に立った話題も受け付ける
        late = self.g.add(Thread(self.ch("talk_ch"), "止まっている間の話"))
        late.messages.append(Msg(late, "あとで気づいてほしい", self.hana))
        await self.bot.patrol_once()
        await self.bot.patrol_once()
        self.assertEqual(late.text().count("話がまとまったら"), 1)
        # 呼びかけると、一覧が渡る。同じ名前のロールを選んだ場合も受け取る
        calls = []

        class FakeTurn:
            def __init__(self, *a, **kw): pass
            async def run(self, prompt):
                calls.append(prompt)
                return types.SimpleNamespace(session_id="s", cost=0, error=None)
        with patch.object(bot_module, "Turn", FakeTurn):
            m = Msg(idea, "@開発デスク どう思う？", self.hana)
            m.role_mentions = [self.g.self_role]
            idea.messages.append(m)
            await self.bot.on_message(m)
            await asyncio.gather(*self.bot.tasks)
            await self.press("ask_ai", self.taro, late.id, late)
            await asyncio.gather(*self.bot.tasks)
        self.assertEqual(len(calls), 2)
        self.assertIn("止まっている間の話", calls[0])
        self.assertIn("あとで気づいてほしい", calls[1])

    async def test_buttons_stay_at_the_bottom(self):
        await self.start()
        for key in ("plan_ch", "progress_ch"):
            box = self.ch(key)
            await box.send("ほかの投稿")
            await self.bot.patrol_once()
            self.assertIsNotNone(box.messages[-1].kw.get("view"))
            count, last = len(box.messages), box.messages[-1]
            await self.bot.patrol_once()   # もう一番下にあれば、出し直さない
            self.assertEqual((len(box.messages), box.messages[-1]), (count, last))
        await self.write(self.ch("plan_ch"), self.taro, "ボタン")
        self.assertIsNotNone(self.ch("plan_ch").messages[-1].kw.get("view"))
        # 話している最中は、割り込まない
        box = self.ch("plan_ch")
        m = await box.send("今の話")
        m.id = discord.utils.time_snowflake(discord.utils.utcnow())
        await self.bot.patrol_once()
        self.assertIs(box.messages[-1], m)

    def live(self, box):
        """ボタンが付いている投稿と、そのボタンの名前。"""
        return [(m, [x.item.label for x in m.kw["view"].children if hasattr(x, "act")]) for m in box.messages if m.kw.get("view")]

    async def test_thread_has_one_current_set_of_buttons(self):
        await self.start()
        n, t = await self.make_issue()
        (m, names), = self.live(t)
        self.assertIs(m, t.messages[-1])
        self.assertIn("自分がやる", names)
        self.assertNotIn("Issueにする", names)
        await (await self.press("claim", self.taro, n, t)).fill("src")
        (m, names), = self.live(t)
        self.assertTrue("手放す" in names and "自分がやる" not in names and m is t.messages[-1])
        # 話が続いて流れたら、一番下に出し直す
        for k in range(12):
            await self.write(t, self.hana, f"話{k}")
        (m, _), = self.live(t)
        self.assertIs(m, t.messages[-1])
        # 話が止まったあとも同じ
        await self.write(t, self.hana, "ひとこと")
        self.assertIsNot(self.live(t)[0][0], t.messages[-1])
        await self.bot.patrol_once()
        self.assertIs(self.live(t)[0][0], t.messages[-1])
        count = len(t.messages)
        await self.bot.patrol_once()
        self.assertEqual(len(t.messages), count)
        # 催促、PR、確認で、必要なボタンに変わる
        self.store.set_issue(self.c, n, active_at=now() - 9 * DAY)
        await tracker.nudge(self.bot, self.c)
        self.assertIn("続ける", self.live(t)[0][1])
        await self.press("keep", self.taro, n, t)
        self.assertNotIn("続ける", self.live(t)[0][1])
        pr = self.gh.new_pull("壁", "taro", f"{n}-a", f"Closes #{n}")
        await self.go_poll()
        self.assertIn(f"PR #{pr['number']} を見る", self.live(t)[0][1])
        box = self.ch("progress_ch")
        self.assertTrue(any("見る・マージする" in x for _, x in self.live(box)))
        self.gh.merge(pr, closes=n)
        await self.go_poll()
        self.assertFalse(any("見る・マージする" in x for _, x in self.live(box)))   # 終わったPRのボタンは外す
        (m, names), = self.live(t)
        self.assertIn("直った・できている", names)
        await self.press("fixed", self.hana, n, t)
        self.assertEqual(self.live(t), [])   # 終わったら、ボタンは残さない
        await self.press("issue_reopen", self.taro, n, t)
        self.store.set_issue(self.c, n, status="対応中")
        await self.bot.patrol_once()
        self.assertEqual(len(self.live(t)), 1)

    async def test_progress_keeps_only_the_newest_buttons(self):
        await self.start()
        box = self.ch("progress_ch")
        data = self.gh.new_issue("スレッドのない作業")
        await self.go_poll()
        n = data["number"]
        await (await self.press("claim", self.taro, n, box)).fill("")
        await tracker.release(self.bot, self.issue(n), "↩️ 外しました")
        mine = [m for m, names in self.live(box) if "自分がやる" in names]
        self.assertEqual(len(mine), 1)
        self.assertIn("外しました", mine[0].content)
        await (await self.press("issue_close", self.taro, n, box)).click("終わった")
        self.assertEqual([names for _, names in self.live(box) if "自分がやる" in names or "開き直す" in names], [])

    async def test_old_buttons_are_swept(self):
        from app.ui import Act, buttons
        await self.start()
        n, t = await self.make_issue()
        box = self.ch("progress_ch")
        old = [await t.send("古い", view=buttons(Act("claim", self.c, n, "自分がやる"))), await t.send("古い", view=buttons(Act("topic_issue", self.c, t.id, "Issueにする"))),
               await box.send("古い", view=buttons(Act("pr_open", self.c, 99, "見る")))]
        other = await box.send("別のもの", view=buttons(Act("announce", self.c, 1, "出す")))
        self.store.run("DELETE FROM meta WHERE key LIKE 'swept:%'")
        await self.bot.patrol_once()
        await self.bot.patrol_once()
        self.assertTrue(all(m.kw["view"] is None for m in old))
        self.assertIsNotNone(other.kw["view"])
        self.assertEqual(len(self.live(t)), 1)

    async def test_meeting_card_and_polls_stay_visible(self):
        await self.start()
        t = await self.meet()
        self.assertEqual(len(self.live(t)), 1)
        for k in range(12):
            await self.write(t, self.taro, f"話{k}")
        (m, names), = self.live(t)
        self.assertTrue(m is t.messages[-1] and "会議を終える" in names)
        plan = self.ch("plan_ch")

        def shown(): return next(m.kw["embed"].description for m, x in self.live(plan) if "投票で決める" in x)
        self.assertIn(f"<#{t.id}>", shown())   # 次の会議も、#企画 から分かる
        await self.poll("poll_new", "色", "青\n赤", "3")
        self.assertIn("投票の受付中: [色]", shown())
        await self.hit("poll_end", self.taro, self.store.one("SELECT id FROM polls")["id"])
        self.assertNotIn("受付中", shown())
        await (await self.press("room_end", self.taro, t.id, t)).click("この内容で残す")
        self.assertEqual(self.live(t), [])

    async def test_forums_are_dressed(self):
        await self.start()
        for key in ("bug_ch", "talk_ch", "asset_ch"):
            f = self.ch(key)
            self.assertTrue(f.default_reaction_emoji and f.available_tags and f.topic)
            guide, = f.threads
            self.assertTrue(guide.pinned and guide.locked)
        # 前からあるフォーラムも、/setup でそろえる。案内は増やさない
        f = self.ch("talk_ch")
        f.default_reaction_emoji, f.available_tags = None, []
        await self.cmd("setup", self.boss, None)
        self.assertTrue(f.default_reaction_emoji and f.available_tags)
        self.assertEqual(len(f.threads), 1)
        # 案内の文が変わったら、前の投稿を書き直す
        f.threads[0].messages[0].content = "古い案内"
        await self.bot.freshen(self.g)
        self.assertIn("［Issueにする］", f.threads[0].messages[0].content)
        # 文字で打っても、ボタンが出る
        t = await self.topic(kind="talk_ch")
        await self.write(t, self.taro, "Issueにする")
        self.assertEqual([x.item.label for x in t.messages[-1].kw["view"].children][0], "Issueにする")
        count = len(t.messages)
        await self.write(t, self.taro, "あとでIssueにすると思う")
        self.assertEqual(len(t.messages), count + 1)
        self.store.run("DELETE FROM topics")
        t.messages.clear()
        await self.bot.patrol_once()
        self.assertIsNone(self.store.one("SELECT 1 FROM topics"))

    async def test_setup_reports_what_failed(self):
        await self.start()
        box = self.ch("progress_ch")
        old = box.get_partial_message(self.store.one("SELECT panel_msg FROM places WHERE key='progress'")["panel_msg"])
        self.assertIn("1つの企画", (await self.cmd("setup", self.boss, None)).said)
        self.assertIn("版:", (await self.cmd("setup", self.boss, None)).said)
        with patch.object(self.place("meet"), "get_partial_message", side_effect=discord.HTTPException(MagicMock(status=500), "x")), self.assertLogs("kikaku-room", "ERROR"):
            self.assertIn("うまくいかなかった場所", (await self.cmd("setup", self.boss, None)).said)
        # 起動しただけでも、古いボタンが新しくなる
        old.kw["view"] = None
        self.assertEqual(await self.bot.freshen(self.g), [])
        self.assertIsNotNone(box.messages[-1].kw["view"])

    async def test_take_over_without_repo(self):
        i = await (await self.hit("take_new", self.boss)).fill("紙のゲーム", "")
        await i.click("引き継ぐ")
        self.c = self.store.projects()[0]["category_id"]
        self.assertIsNone(self.p()["repo"])
        self.assertEqual(self.room()["kind"], "take")
        self.assertTrue(self.place("meet"))

    async def test_meeting_without_ai(self):
        await self.start(link=False)
        self.bot.cfg = dataclasses.replace(self.bot.cfg, ai=False)
        t = await self.meet(at="")
        await self.press("rsvp_yes", self.taro, t.id, t)
        await (await self.press("room_note", self.taro, t.id, t)).fill("毎週日曜に集まる", "")
        await self.write(t, self.taro, "", File("memo.txt", "会議の文字起こし".encode()))
        self.assertIn("会議の文字起こし", self.room()["transcript"])
        end = await self.press("room_end", self.taro, t.id, t)
        self.assertEqual(self.asked, [])
        await end.click("この内容で残す")
        self.assertIn("毎週日曜", self.bot.space(self.c).read("docs/決定事項.md"))

    async def test_regular_and_reminders(self):
        await self.start()
        self.assertIn("まとめ役", (await self.press("regular", self.taro, channel=self.place("meet"))).said)
        i = await self.press("regular", self.boss, channel=self.place("meet"))
        self.assertIn("日 21:00", (await i.fill("定例", "いつも 9時", "1")).said)
        await i.fill("定例", "日 21:00", "2")
        row = self.store.one("SELECT * FROM regular")
        self.assertEqual(datetime.fromtimestamp(row["next_at"], JST).strftime("%w %H:%M"), "0 21:00")
        self.assertIn("2週ごと", self.place("meet").messages[-1].kw["embed"].description)
        again = await self.press("regular", self.boss, channel=self.place("meet"))
        self.assertEqual(again.modal.fields[1].default, "日21:00")
        self.assertEqual(when.next_weekly("日21:00"), when.next_weekly("日 21:00"))
        # 前日になるまで作らない
        self.store.run("UPDATE regular SET next_at=?", now() + 3 * DAY)
        await self.bot.patrol_once()
        self.assertIsNone(self.room())
        at = now() + DAY - 100
        self.store.run("UPDATE regular SET next_at=?", at)
        await self.bot.patrol_once()
        await self.bot.patrol_once()
        self.assertEqual(self.store.one("SELECT COUNT(*) AS n FROM rooms")["n"], 1)
        self.assertEqual(self.store.one("SELECT next_at FROM regular")["next_at"], at + 14 * DAY)
        # 長く止まっていたら、過ぎた回は作らずに進める
        self.store.run("UPDATE regular SET next_at=?", now() - 20 * DAY)
        await self.bot.patrol_once()
        self.assertGreater(self.store.one("SELECT next_at FROM regular")["next_at"], now())
        self.assertEqual(self.store.one("SELECT COUNT(*) AS n FROM rooms")["n"], 1)
        # 直前と、終わっていないときの知らせは1回ずつ
        t = self.thread()
        await self.press("rsvp_yes", self.taro, t.id, t)
        await self.press("rsvp_no", self.hana, t.id, t)
        self.store.run("UPDATE rooms SET at=?", now() + 300)
        for _ in range(2):
            await self.bot.patrol_once()
        call = [m.content for m in t.messages if "まもなく" in m.content]
        self.assertEqual(len(call), 1)
        self.assertIn(str(self.taro.id), call[0])
        self.assertNotIn(str(self.hana.id), call[0])
        self.store.run("UPDATE rooms SET at=?", now() - 2 * DAY)
        for _ in range(2):
            await self.bot.patrol_once()
        self.assertEqual(t.text().count("議事録が残ります"), 1)
        # 先の会議は、前日にまだ答えていない人だけに知らせる
        t = await self.meet(soon(4))
        await self.press("rsvp_yes", self.taro, t.id, t)
        self.store.run("UPDATE rooms SET at=? WHERE thread_id=?", now() + DAY - 50, t.id)
        for _ in range(2):
            await self.bot.patrol_once()
        call = [m.content for m in t.messages if "⏰" in m.content]
        self.assertEqual(len(call), 1)
        self.assertNotIn(str(self.taro.id), call[0])

    async def test_retro_and_test_play(self):
        await self.start()
        await self.cmd("release set", self.boss, self.ch("plan_ch"), "展示会", "2099-01-10")
        i = await self.press("rel_end", self.boss, channel=self.ch("progress_ch"))
        self.assertIn("おつかれさま", (await self.pick(i, "0")).said)
        await (await self.press("retro_new", self.taro, channel=self.place("meet"))).fill("展示会")
        t = self.thread()
        await (await self.press("retro_say", self.hana, t.id, t)).fill("絵が好評", "準備が遅れた", "1週間前に締める\n担当を2人にする")
        end = await self.press("room_end", self.taro, t.id, t)
        await end.click("この内容で残す")
        doc = next(v for k, v in self.bot.space(self.c).documents().items() if "ふりかえり" in k)
        self.assertIn("準備が遅れた", doc)
        self.assertNotIn("花子", doc)
        self.assertEqual(len(rooms.todos(self.store, self.c)), 2)
        # GitHubのリリース。つなぐ前からあったものは出さない
        rel = {"draft": False, "tag_name": "v0.3", "name": "0.3", "html_url": "https://github.com/o/r/releases/1", "body": "敵を追加 <@5>", "assets": [
            {"id": 1, "name": "game.zip", "size": 4}, {"id": 2, "name": "big.zip", "size": 10 ** 9}]}
        self.gh.published = [{**rel, "id": 7, "draft": True}, {**rel, "id": 8}]
        await self.go_poll()
        await self.go_poll()
        rooms_ = self.store.all("SELECT * FROM rooms WHERE kind='test'")
        self.assertEqual([r["title"] for r in rooms_], ["0.3"])
        t = self.g.channels[rooms_[0]["thread_id"]]
        self.assertIn("配れないファイル", t.text())
        self.assertNotIn("<@5>", t.text())
        self.assertEqual([f.filename for f in t.messages[0].kw["files"]], ["game.zip"])
        # 「見るだけ」の人も感想を書ける
        guest = self.out
        self.assertIn("この企画の人だけ", (await self.press("test_say", guest, t.id, t)).said)
        guest.roles.append(self.g.get_role(self.p()["viewer_role"]))
        i = await self.press("test_say", guest, t.id, t)
        self.assertIn("1〜5", (await i.fill("音が良い", "", "落ちた", "9")).said)
        await i.fill("音が良い", "", "2面で落ちた", "4")
        self.assertIn("4.0 / 5", rooms.card(self.bot, rooms.get(self.store, t.id))["embed"].description)
        i = await self.press("note_issue", self.taro, t.id, t)
        bug = rooms.notes(self.store, t.id, "bug")[0]
        await (await self.pick(i, str(bug["id"]))).click("登録する")
        self.assertIn("bug", self.gh.items[max(self.gh.items)]["labels"])
        # #お知らせ には、まとめ役が確かめてから出す
        self.assertIn("まとめ役", (await self.press("announce", self.taro, t.id, t)).said)
        await (await self.press("announce", self.boss, t.id, t)).fill("遊べます！")
        self.assertIn("遊べます！", self.g.channels[int(self.store.meta("news_ch"))].text())
        await (await self.press("room_end", self.taro, t.id, t)).click("この内容で残す")
        self.assertTrue(any("テストプレイ" in k for k in self.bot.space(self.c).documents()))

    # ---- 投票 ----
    async def poll(self, act, *values, where="plan_ch"):
        i = await self.press(act, self.taro, channel=self.ch(where) if where.endswith("_ch") else self.place(where))
        return await i.fill(*values)

    async def vote(self, user, *values):
        row = self.store.one("SELECT * FROM polls ORDER BY id DESC")
        return await self.pick(await self.hit("vote", user, row["id"]), *values)

    async def test_vote(self):
        await self.start()
        self.assertIn("2〜10個", (await self.poll("poll_new", "色", "青", "3")).said)
        await self.poll("poll_new", "タイトルの色", "青\n赤\n青", "3")
        pid = self.store.one("SELECT * FROM polls")["id"]
        self.assertIn("企画のメンバー", (await self.hit("vote", self.out, pid)).said)
        await self.vote(self.taro, "0")
        await self.vote(self.taro, "1")   # 選び直し
        await self.vote(self.hana, "1")
        shown = next(m.kw["embed"] for m in self.ch("plan_ch").messages if "タイトルの色" in (getattr(m.kw.get("embed"), "title", "") or ""))
        self.assertIn("**赤**　2票", shown.description)
        self.assertIn(str(self.hana.id), (await self.hit("poll_who", self.taro, pid)).said)
        self.assertIn("始めた人", (await self.hit("poll_end", self.hana, pid)).said)
        await self.hit("poll_end", self.taro, pid)
        self.assertIn("タイトルの色：赤", self.bot.space(self.c).read("docs/決定事項.md"))
        self.assertIn("終わっています", (await self.hit("vote", self.hana, pid)).said)
        # 同数ならまとめ役が決める。締め切りは自動
        await self.poll("poll_new", "名前", "A\nB", "1")
        pid += 1
        await self.vote(self.taro, "0")
        await self.vote(self.hana, "1")
        self.store.run("UPDATE polls SET closes_at=1 WHERE id=?", pid)
        await self.bot.patrol_once()
        self.assertNotIn("名前：", self.bot.space(self.c).read("docs/決定事項.md"))
        self.assertIn("まとめ役", (await self.hit("poll_pick", self.taro, pid, 1)).said)
        await self.hit("poll_pick", self.boss, pid, 1)
        self.assertIn("もう決まって", (await self.hit("poll_pick", self.boss, pid, 0)).said)
        self.assertIn("名前：B", self.bot.space(self.c).read("docs/決定事項.md"))

    async def test_dates(self):
        await self.start()
        self.assertIn("もう過ぎて", (await self.poll("date_new", "定例", "2020-01-01 21:00\n1/5 21:00", "3", where="meet")).said)
        await self.poll("date_new", "定例", f"{soon(3)}\n{soon(2)}\n{soon(4)}", "2", where="meet")
        await self.vote(self.taro, "0", "1")
        await self.vote(self.hana, "1")
        i = await self.hit("vote", self.boss, 1)
        await i.click("どれも行けない")
        await self.hit("poll_end", self.taro, 1)
        await self.hit("poll_pick", self.taro, 1, 1)
        self.assertEqual(self.room()["at"], when.parse(soon(3)))
        said = {r["user_id"]: r["answer"] for r in self.store.all("SELECT * FROM rsvps")}
        self.assertEqual(said, {self.taro.id: "出る", self.hana.id: "出る", self.boss.id: "出られない"})

    # ---- コマンドなしの操作 ----
    async def test_buttons_replace_commands(self):
        await self.start()
        plan = self.ch("plan_ch")
        await (await self.press("decide", self.taro, channel=plan)).fill("2Dで作る")
        self.assertIn("2Dで作る", self.bot.space(self.c).read("docs/決定事項.md"))
        self.assertIn("企画のメンバー", (await self.press("decide", self.out, channel=plan)).said)
        progress = self.ch("progress_ch")
        self.assertIn("まとめ役", (await self.press("rel_add", self.taro, channel=progress)).said)
        await (await self.press("rel_add", self.boss, channel=progress)).fill("仮公開", "2099-02-10")
        n, _ = await self.make_issue()
        await self.pick(await self.press("rel_mark", self.taro, n), "0")
        self.assertEqual(self.issue(n)["release"], "仮公開")
        await self.pick(await self.press("rel_mark", self.taro, n), "-")
        self.assertIsNone(self.issue(n)["release"])
        await (await self.press("use", self.taro, channel=progress)).fill("Assets/Title.unity")
        i = await self.press("free", self.taro, channel=progress)
        await self.pick(i, next(x for x in i.view.children).options[0].value)
        self.assertEqual(self.store.all("SELECT * FROM uses"), [])
        self.assertIn("登録しました", (await (await self.hit("login", self.hana)).fill("https://github.com/hana2")).said)
        self.assertIn("管理者だけ", (await self.hit("project_new", self.hana)).said)
        await (await self.hit("project_new", self.boss)).fill("二つ目")
        self.assertEqual(len(self.store.projects()), 2)
        self.assertIn("まとめ役か管理者", (await self.press("settings", self.hana, channel=plan)).said)
        self.assertIsNotNone((await self.press("settings", self.boss, channel=plan)).embed)

    async def test_only_admin_commands_remain(self):
        """ふだんの操作は、コマンドを増やさずボタンで行う。"""
        self.assertEqual({c.name for c in self.bot.tree.get_commands()}, {"project", "settings", "rules", "setup", "welcome", "skill"})

    async def test_every_button_has_a_handler(self):
        """出しているボタンに、処理の付け忘れがない。"""
        import re
        used = set()
        for path in Path("app").glob("*.py"):
            text = path.read_text(encoding="utf-8")
            used |= set(re.findall(r'\bAct\("([a-z_]+)"', text)) | set(re.findall(r'\("[^"]+", "([a-z_]+)", (?:GREEN|BLUE|GREY|grey|discord)', text))
        self.assertGreater(len(used), 50)
        self.assertEqual(used - set(HANDLERS), set())

    # ---- 共通の場所 ----
    async def test_ideas(self):
        box = self.place("idea", 0)
        m = await self.write(box, self.taro, "音ゲーと畑を混ぜたゲーム")
        self.assertEqual(m.reactions, ["👍"])

        async def like(user, add=True):
            data = types.SimpleNamespace(guild_id=1, member=user, user_id=user.id, channel_id=box.id, message_id=m.id, emoji="👍")
            await (self.bot.on_raw_reaction_add if add else self.bot.on_raw_reaction_remove)(data)
        self.bot.settings.set(0, "idea_likes", "2")
        thread = self.g.channels[self.store.one("SELECT * FROM ideas")["thread_id"]]
        for u in (self.taro, self.hana, self.hana):   # 自分と、同じ人の2回目は数えない
            await like(u)
        self.assertNotIn("反応が集まって", thread.text())
        await like(self.hana, False)
        await like(self.boss)
        self.assertNotIn("反応が集まって", thread.text())
        await like(self.hana)
        self.assertIn("反応が集まって", thread.text())
        self.assertIn("👍2　[音ゲー", (await self.hit("idea_top", self.hana)).said)
        self.assertIn("管理者だけ", (await self.hit("idea_go", self.hana, 0, m.id)).said)
        i = await self.hit("idea_go", self.boss, 0, m.id)
        self.assertEqual(i.modal.fields[0].default, "音ゲーと畑を混ぜたゲーム")
        await i.fill("畑の音ゲー")
        self.c = self.store.projects()[0]["category_id"]
        self.assertIn("音ゲーと畑", self.bot.space(self.c).read("docs/企画書.md"))
        self.assertIn("企画ができました", thread.text())
        self.assertIn("もう企画に", (await self.hit("idea_go", self.boss, 0, m.id)).said)

    async def test_shelf(self):
        box = self.place("shelf", 0)
        m = await self.write(box, self.taro, "https://example.com/water 水の表現 #絵 #水")
        await self.write(box, self.hana, "あの映画の音楽 ＃音")
        self.assertIn("`絵`", box.messages[-1].kw["embed"].description)
        found = await (await self.hit("shelf_find", self.hana)).fill("#水 表現")
        self.assertIn("1件", found.said)
        self.assertIn("水の表現", found.said)
        await self.bot.on_raw_message_delete(types.SimpleNamespace(guild_id=1, message_id=m.id))
        self.assertIn("見つかりません", (await (await self.hit("shelf_find", self.hana)).fill("水")).said)
        self.assertIn("サーバーのメンバー", (await self.hit("shelf_find", self.out)).said)

    async def test_board(self):
        board = self.place("board", 0)
        await (await self.hit("ad_new", self.taro)).fill("効果音を3つ", "2099-01-01")
        ad = self.store.one("SELECT * FROM ads")
        m = board.get_partial_message(ad["message_id"])
        self.assertIn("自分の募集", (await self.hit("ad_help", self.taro, 0, m.id, message=m)).said)
        await self.hit("ad_help", self.hana, 0, m.id, message=m)
        self.assertIn("もう手を", (await self.hit("ad_help", self.hana, 0, m.id, message=m)).said)
        thread = self.g.channels[self.store.one("SELECT * FROM ads")["thread_id"]]
        self.assertIn(f"<@{self.taro.id}>", thread.text())
        self.assertIn("出した人か", (await self.hit("ad_end", self.hana, 0, m.id)).said)
        self.store.run("UPDATE ads SET until='2020-01-01'")
        await self.bot.patrol_once()
        self.assertIn("募集は終わりました", m.content)
        day = (when.today() + timedelta(days=7)).isoformat()
        await (await self.hit("dl_new", self.taro)).fill("コンテスト", day, "")
        for _ in range(2):
            await self.bot.patrol_once()
        self.assertEqual(sum("コンテスト" in x.content for x in board.messages), 1)
        self.store.run("UPDATE deadlines SET day=?", (when.today() + timedelta(days=1)).isoformat())
        await self.bot.patrol_once()
        self.assertEqual(sum("コンテスト" in x.content for x in board.messages), 2)
        self.assertIn("自分が足した", (await self.hit("dl_end", self.hana)).said)
        await self.pick(await self.hit("dl_end", self.taro), "1")
        self.assertEqual(self.store.all("SELECT * FROM deadlines"), [])

    async def test_away_and_mine(self):
        await self.start()
        self.store.set_project(self.c, lead_id=self.taro.id, deputy_id=self.hana.id)
        n, _ = await self.make_issue()
        self.store.set_issue(self.c, n, status="対応中", assignee_id=self.taro.id, assignee_login="taro", active_at=now() - 9 * DAY)
        t = await self.meet(soon(2))
        i = await self.hit("mine", self.taro)
        shown = i.embed.fields[0].value
        for x in (f"#{n}", "出欠を答えていません"):
            self.assertIn(x, shown)
        done = await (await self.hit("away", self.taro)).fill((when.today() + timedelta(days=10)).isoformat(), "旅行")
        self.assertIn("任せたい作業", done.said)
        self.assertIn(f"代理の <@{self.hana.id}>", self.ch("progress_ch").text())
        self.assertEqual(self.store.one("SELECT answer FROM rsvps WHERE thread_id=?", t.id)["answer"], "出られない")
        await tracker.nudge(self.bot, self.c)
        self.assertIsNone(self.issue(n)["nudged_at"])
        # 休みが終わると、日数を数え直す
        self.store.run("UPDATE away SET until='2020-01-01'")
        await self.bot.patrol_once()
        self.assertEqual(self.store.all("SELECT * FROM away"), [])
        await tracker.nudge(self.bot, self.c)
        self.assertIsNone(self.issue(n)["nudged_at"])
        # 作業を手放す
        done = await (await self.hit("away", self.taro)).fill((when.today() + timedelta(days=3)).isoformat(), "")
        menu = next(x for x in done.view.children)
        await self.pick(done, menu.options[0].value)
        self.assertEqual(self.issue(n)["status"], "募集中")
        back = await self.hit("away", self.taro)
        await back.click("休みを終える")
        self.assertFalse(tracker.is_away(self.store, self.taro.id))

    # ---- 運用 ----
    async def test_quiet_hours(self):
        await self.start()
        hour = datetime.now(JST).hour
        self.bot.settings.set(0, "quiet_from", str(hour))
        self.bot.settings.set(0, "quiet_to", str((hour + 1) % 24))
        await tracker.feed(self.bot, self.c, f"⚠️ <@{self.taro.id}> **重なっています**", ping=True)
        ch = self.ch("progress_ch")
        self.assertTrue(ch.messages[-1].kw["silent"])
        await self.bot.patrol_once()
        self.assertNotIn("🌅", ch.text())
        self.bot.settings.set(0, "quiet_to", str(hour))
        for _ in range(2):
            await self.bot.patrol_once()
        self.assertEqual(ch.text().count("🌅"), 1)
        self.assertIn("重なっています", next(m.content for m in ch.messages if "🌅" in m.content))
        await tracker.feed(self.bot, self.c, "昼")
        self.assertFalse(ch.messages[-1].kw["silent"])

    async def test_backup(self):
        data, target = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        live = Store(data / "room.db")
        live.meta("x", "before")
        (data / "projects/1/.git/refs").mkdir(parents=True)
        (data / "projects/1/a.md").write_text("企画")
        (data / "link").symlink_to("projects")
        self.bot.cfg = dataclasses.replace(self.bot.cfg, data_dir=data, backup_dir=target)
        self.bot.settings.set(0, "backup_hour", "0")
        for n in range(9):
            (target / f"auto-2020010{n}-000000.tgz").touch()
        for _ in range(2):   # 1日に1回だけ
            await upkeep.backup(self.bot)
        files = sorted(target.iterdir())
        self.assertEqual(len(files), upkeep.KEEP)
        with tarfile.open(files[-1]) as tar:
            names = tar.getnames()
            out = Path(tempfile.mkdtemp())
            tar.extractall(out, filter="data")
        self.assertIn("./projects/1/.git/refs", names)
        self.assertEqual((out / "projects/1/a.md").read_text(), "企画")
        self.assertEqual(sqlite3.connect(out / "room.db").execute("SELECT value FROM meta WHERE key='x'").fetchone()[0], "before")
        # 失敗したら知らせる
        self.bot.cfg = dataclasses.replace(self.bot.cfg, backup_dir=target / "none")
        self.store.meta("backup_day", "x")
        await upkeep.backup(self.bot)
        self.assertIn("バックアップに失敗", self.g.channels[int(self.store.meta("history_ch"))].text())

    async def test_downtime(self):
        await upkeep.awake(self.bot)
        history = self.g.channels[int(self.store.meta("history_ch"))]
        self.assertNotIn("🔌", history.text())
        self.store.meta("alive", now() - 3 * 3600)
        await upkeep.awake(self.bot)
        self.assertIn("🔌", history.text())

    async def test_one_failure_does_not_stop_others(self):
        await self.start()
        with patch.object(plaza, "tick", AsyncMock(side_effect=RuntimeError)), patch.object(polls, "tick", AsyncMock(side_effect=RuntimeError)), \
                patch.object(rooms, "tick", AsyncMock()) as run, self.assertLogs("kikaku-room", "ERROR"):
            await self.bot.patrol_once()
        run.assert_awaited()

    # ---- 録音 ----
    async def test_recording(self):
        await self.start()
        t = await self.meet(at="")
        self.assertIn("オフ", (await self.press("rec_new", self.taro, t.id, t)).said)
        box = Path(tempfile.mkdtemp())
        self.bot.cfg = dataclasses.replace(self.bot.cfg, voice_dir=box)
        self.assertIn("通話チャンネルに入って", (await self.press("rec_new", self.taro, t.id, t)).said)
        call = self.g.channels[int(self.store.meta("voice_ch"))]
        call.members, call.permissions_for = [self.taro, self.hana], lambda m: types.SimpleNamespace(connect=True)
        self.taro.voice = types.SimpleNamespace(channel=call)
        await self.press("rec_new", self.taro, t.id, t)
        self.assertIn("ほかの録音", (await self.press("rec_new", self.taro, t.id, t)).said)
        # 全員が同意するまで始まらない
        await self.hit("rec_yes", self.taro, 1, 0, t)
        self.assertEqual(list(box.iterdir()), [])
        await self.hit("rec_yes", self.hana, 1, 0, t)
        home = box / "rec-1"
        task = json.loads((home / "job.json").read_text())
        self.assertEqual((set(task["people"]), task["stop"]), ({str(self.taro.id), str(self.hana.id)}, False))
        # 途中で入った人は、同意するまで録らない
        call.members.append(self.boss)
        spot = types.SimpleNamespace
        await self.bot.on_voice_state_update(self._in(self.boss), spot(channel=None), spot(channel=call))
        self.assertIn("録音していません", t.text())
        self.assertNotIn(str(self.boss.id), json.loads((home / "job.json").read_text())["people"])
        await self.hit("rec_stop", self.hana, 1, 0, t)
        self.assertTrue(json.loads((home / "job.json").read_text())["stop"])
        # 文字起こしが届いたら、議事録の材料になり、音声は残らない
        (home / "transcript.json").write_text(json.dumps({"parts": [{"start": 65, "who": str(self.hana.id), "text": "青にします"}, {"start": 2, "who": str(self.taro.id), "text": "始めます"}]}))
        await self.bot.patrol_once()
        self.assertEqual(self.room()["transcript"], "[0:00:02] 太郎: 始めます\n[0:01:05] 花子: 青にします")
        self.assertFalse(home.exists())
        self.assertIn("音声は消しました", t.text())
        self.replies.append("{}")
        await self.press("room_end", self.taro, t.id, t)
        self.assertIn("青にします", self.asked[-1][2])

    def _in(self, user):
        user.guild = self.g
        return user

    async def test_refusing_and_leaving(self):
        await self.start()
        box = Path(tempfile.mkdtemp())
        self.bot.cfg = dataclasses.replace(self.bot.cfg, voice_dir=box)
        t = await self.meet(at="")
        call = self.g.channels[int(self.store.meta("voice_ch"))]
        call.members, call.permissions_for = [self.taro], lambda m: types.SimpleNamespace(connect=True)
        self.taro.voice = types.SimpleNamespace(channel=call)
        await self.press("rec_new", self.taro, t.id, t)
        await self.hit("rec_stop", self.taro, 1, 0, t)
        self.assertEqual(self.store.one("SELECT status FROM recs")["status"], "cancel")
        self.assertIn("終わっています", (await self.hit("rec_yes", self.taro, 1, 0, t)).said)
        await self.press("rec_new", self.taro, t.id, t)
        await self.hit("rec_yes", self.taro, 2, 0, t)
        call.members = []   # 全員が抜けたら止める
        await self.bot.on_voice_state_update(self._in(self.taro), types.SimpleNamespace(channel=call), types.SimpleNamespace(channel=None))
        self.assertTrue(json.loads((box / "rec-2/job.json").read_text())["stop"])

    async def test_voice_memo(self):
        box = Path(tempfile.mkdtemp())
        self.bot.cfg = dataclasses.replace(self.bot.cfg, voice_dir=box)
        with patch.object(File, "save", AsyncMock(), create=True):
            m = await self.write(self.place("idea", 0), self.taro, "", File("voice-message.ogg"))
        self.assertIn("👂", m.reactions)
        home = next(box.iterdir())
        self.assertTrue((home / "done").exists())
        (home / "transcript.json").write_text(json.dumps({"parts": [{"start": 0, "text": "畑のゲーム"}]}))
        (box / "rec-9").mkdir()
        (box / "rec-9/transcript.json").write_text("壊れた")
        (box / "rec-9/job.json").write_text("{}")
        with self.assertLogs("app.voice", "ERROR"):
            await self.bot.patrol_once()
        self.assertEqual(self.store.one("SELECT text FROM ideas")["text"], "畑のゲーム")
        self.assertTrue((box / "rec-9/transcript.failed.json").exists())


class WhenTest(unittest.TestCase):
    def test_parse(self):
        clock = datetime(2026, 12, 28, 7, 30, tzinfo=JST)
        with patch("app.when.datetime", wraps=datetime) as d:
            d.now.return_value = clock

            def at(text): return datetime.fromtimestamp(when.parse(text), JST).strftime("%Y-%m-%d %H:%M")
            self.assertEqual(at("1/10 21:00"), "2027-01-10 21:00")
            self.assertEqual(at("１２／３０（水）２１時半"), "2026-12-30 21:30")
            self.assertEqual(at("2027年2月3日 9時"), "2027-02-03 09:00")
            self.assertEqual(at("明日 20:00"), "2026-12-29 20:00")
            self.assertEqual(at("今日 8:00"), "2026-12-28 08:00")
            self.assertEqual(when.parse_day("12/28").isoformat(), "2026-12-28")
            for bad in ("今日 7:00", "13/40 21:00", "1/10", "いつか", "2/30 10:00"):
                with self.assertRaises(ValueError):
                    when.parse(bad)
            self.assertEqual(datetime.fromtimestamp(when.next_weekly("月 7:00"), JST).day, 4)   # 今日の7時は過ぎた
            self.assertEqual(datetime.fromtimestamp(when.next_weekly("月曜 21時"), JST).day, 28)


if __name__ == "__main__":
    unittest.main()
