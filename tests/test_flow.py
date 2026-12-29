"""企画の作成から、役割分担、Issue、着手、重なり、結果の報告までを通しで確かめる。"""
import dataclasses
import io
import json
import tempfile
import types
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import discord


from app import ai, assets, roles, server, topics, tracker
from app.bot import Bot
from app.config import Config
from app.store import Store, now
from app.text import areas_of, same_place, similarity, split
from app.ui import HANDLERS, explain_error
from tests.fakes import Chan, FakeGitHub, File, Guild, Msg, Press, Thread, User

DRAFT = {"title": "ジャンプで壁をすり抜ける", "kind": "bug", "what": "すり抜ける", "why": "進めなくなる", "done": ["すり抜けない"],
         "areas": ["Assets/Scripts/Player"], "role": "プログラム", "rest": []}


class Base(unittest.IsolatedAsyncioTestCase):
    forum = True

    async def asyncSetUp(self):
        self.g = Guild(self.forum)
        self.bot = Bot(Config("x", Path(tempfile.mkdtemp()), 1, "t"), Store(":memory:"))
        self.bot.github = self.gh = FakeGitHub()
        self.bot.get_channel, self.bot.fetch_channel = self.g.channels.get, self.g.fetch_channel
        self.bot._connection.user = types.SimpleNamespace(id=1, mention="@bot")
        self.replies = []
        self.asked = []

        async def ask(model, system, material, budget):
            self.asked.append((model, system, material))
            return self.replies.pop(0) if self.replies else "{}", 0.001
        for p in (patch.object(ai, "ask", ask), patch.object(Bot, "push_docs", AsyncMock()), patch("discord.Thread", Thread)):
            p.start()
            self.addCleanup(p.stop)
        self.boss, self.taro, self.hana, self.out = User("管理", True), User("太郎"), User("花子"), User("部外者")
        for u in (self.boss, self.taro, self.hana, self.out):
            self.g.users[u.id] = u
        self.store = self.bot.store

    async def cmd(self, name, user, channel, *args, **kw):
        if name in ("invite", "github", "use", "done", "report", "asset check", "release set", "release mark", "release done"):
            return await self.by_button(name, user, channel, *args)
        c = self.bot.tree
        for part in name.split():
            c = c.get_command(part)
        i = Press(user, self.g, channel, self.bot)
        try:
            await c.callback(i, *args, **kw)
        except Exception as e:
            await explain_error(i, e)
        return i

    async def by_button(self, name, user, channel, *args):
        """ふだんの操作は、コマンドではなくボタンで行う。"""
        act = {"github": "login", "done": "free", "report": "report", "asset check": "asset_check", "release set": "rel_add", "release mark": "rel_mark", "release done": "rel_end"}.get(name, name)
        if name == "invite":
            i = Press(user, self.g, channel, self.bot)
            try:
                await self.bot.add_member(i, self.bot.project_of(channel)["category_id"], args[0], False)
            except Exception as e:
                await explain_error(i, e)
            return i
        i = await self.press(act, user, args[0] if name == "release mark" else 0, channel)
        if i.modal:
            return await i.fill(*args)
        if name in ("done", "release mark", "release done") and i.view:
            menu, want = i.view.children[0], args[-1] if name != "release mark" or len(args) > 1 else "公開予定から外す"
            return await self.pick(i, next(o.value for o in menu.options if o.label.startswith(want)))
        return i

    async def pick(self, i, *values, user=None):
        """返事に付いている選択肢から選ぶ。"""
        menu = next(x for x in i.view.children if hasattr(x, "options"))
        self.assertLessEqual(set(values), {o.value for o in menu.options})
        p = Press(user or i.user, self.g, i.channel, self.bot)
        with patch.object(type(menu), "values", list(values)):
            try:
                await menu.callback(p)
            except Exception as e:
                await i.view.on_error(p, e, menu)
        return p

    async def press(self, act, user, b=0, channel=None):
        i = Press(user, self.g, channel or self.ch("roles_ch"), self.bot)
        try:
            await HANDLERS[act](self.bot, i, self.c, b)
        except Exception as e:
            await explain_error(i, e)
        return i

    def p(self): return self.store.project(self.c)
    def ch(self, key): return self.g.channels[self.p()[key]]
    def issue(self, n): return self.store.issue(self.c, n)

    async def start(self, link=True):
        await self.cmd("project new", self.boss, None, "ゲーム")
        self.c = self.store.projects()[0]["category_id"]
        for u in (self.taro, self.hana):
            await self.cmd("invite", self.boss, self.ch("plan_ch"), u)
        self.store.set_project(self.c, lead_id=self.boss.id, sheet="プログラム: 太郎、花子")
        fix = await self.press("role_fix", self.boss)
        await fix.click("仮で始める")
        if link:
            i = await self.cmd("project link", self.boss, self.ch("plan_ch"), "https://github.com/o/r")
            self.linked = await i.click("つなぐ")
            for u, login in ((self.taro, "taro"), (self.hana, "hana")):
                await self.cmd("github", u, self.ch("plan_ch"), login)

    async def topic(self, user=None, kind="bug_ch"):
        """話題を立てて、Issueにするところまで。"""
        thread = self.g.add(Thread(self.ch(kind), "すり抜け"))
        m = Msg(thread, "壁をすり抜ける", user or self.hana)
        m.id = thread.id
        thread.messages.append(m)
        self.replies.insert(0, '{"questions":["毎回起きますか？"]}') if kind == "bug_ch" else None
        await self.bot.on_message(m)
        return thread

    async def make_issue(self, **change):
        thread = await self.topic()
        self.replies.append(json.dumps({**DRAFT, **change}, ensure_ascii=False))
        i = await self.press("topic_issue", self.hana, thread.id, thread)
        done = await i.click("登録する")
        self.assertIn("登録しました", done.said)
        return max(self.gh.items), thread

    async def go_poll(self):
        await self.bot.visit(self.c, 0)


class FlowTest(Base):
    # ---- 役割分担 ----
    async def test_roles_phase(self):
        await self.cmd("project new", self.boss, None, "ゲーム")
        self.c = self.store.projects()[0]["category_id"]
        self.assertIsNone(self.p()["bug_ch"])
        self.assertEqual([c.name for c in self.g.channels.values() if c.category_id == self.c], ["役割分担", "企画", "資料"])
        self.assertIn("メンバーだけ", (await self.press("role_self", self.taro)).said)
        await self.cmd("invite", self.boss, self.ch("plan_ch"), self.taro)
        i = await self.press("role_self", self.taro)
        self.assertIn("保存しました", (await i.fill("敵を作る", "Unity", "週5時間", "")).said)
        self.replies.append('{"sheet":[{"area":"プログラム","people":["太郎","いない人"]},{"area":"動作確認","people":[]}],"lead":"太郎","comments":["絵の担当がいません"]}')
        await self.press("role_draft", self.taro)
        self.assertEqual(self.p()["sheet"], "プログラム: 太郎\n動作確認: 募集中")
        self.assertIn("敵を作る", self.asked[-1][2])
        self.assertIn("置き換えますか", (await self.press("role_draft", self.taro)).said)
        self.assertIn("先に「まとめ役", (await self.press("role_fix", self.taro)).said)
        i = await self.press("role_edit", self.taro)
        self.assertIn("形で", (await i.fill("自由な文", "", "")).said)
        await i.fill("プログラム：太郎, 山田 花子\n絵: ", "週1回", "3日で代理が進める")
        self.assertIn("山田 花子", self.p()["sheet"])
        self.store.set_project(self.c, lead_id=self.taro.id)
        await self.press("role_ok", self.taro)
        i = await self.press("role_fix", self.taro)
        self.assertIn("管理", i.said)
        self.assertIsNone(self.p()["bug_ch"])
        await i.click("仮で始める")
        self.assertTrue(self.p()["confirmed"] and self.p()["bug_ch"] and self.p()["progress_ch"])
        self.assertTrue(self.bot.is_lead(self.taro, self.p()))
        doc = self.bot.space(self.c).documents()["docs/役割分担.md"]
        for text in ("**まとめ役:** 太郎", "募集中", "3日で代理", "仮の分担"):
            self.assertIn(text, doc)

    async def test_new_project_with_repo(self):
        """カテゴリとリポジトリをまとめて作り、つなぐ。"""
        self.assertIn("GITHUB_ORG", (await self.cmd("project new", self.boss, None, "魔法陣", "magic")).said)
        self.bot.cfg = dataclasses.replace(self.bot.cfg, github_org="team")
        self.gh.items.clear()
        self.assertIn("管理者だけ", (await self.cmd("project new", self.taro, None, "魔法陣", "magic")).said)
        self.assertIn("半角", (await self.cmd("project new", self.boss, None, "魔法陣", "魔法陣")).said)
        self.assertEqual((self.store.projects(), self.gh.made), ([], []))
        i = await self.cmd("project new", self.boss, None, "魔法陣", "Magic Circle")
        self.assertIn("team/magic-circle", i.said)
        self.assertEqual(self.gh.made, [])
        done = await i.click("作る")
        self.assertIn("つなぎました", done.said)
        self.assertIn("必ずPRで", done.said)
        self.c = self.store.projects()[0]["category_id"]
        self.assertEqual((self.gh.made, self.p()["repo"], self.p()["push_docs"], len(self.gh.files)), (["team/magic-circle"], "team/magic-circle", 1, 5))
        self.assertIn("もうあります", (await self.cmd("project new", self.boss, None, "別", "magic-circle")).said)
        # リポジトリ名なしで作り、あとからボタンで作る
        i = await self.cmd("project new", self.boss, None, "あとで")
        self.c = max(p["category_id"] for p in self.store.projects())
        self.assertIsNone(self.p()["repo"])
        self.assertIn("管理者だけ", (await self.press("repo_new", self.taro)).said)
        shown = await (await self.press("repo_new", self.boss)).fill("later")
        self.assertIn("**非公開**", shown.said)
        self.assertIn("つなぎました", (await shown.click("作る")).said)
        self.assertEqual(self.p()["repo"], "team/later")
        self.assertIn("もう `team/later`", (await (await (await self.press("repo_new", self.boss)).fill("again")).click("作る")).said)
        # 公開範囲や種類を選ぶ。選ばない項目は #設定 の初期値になる
        self.bot.settings.set(0, "repo_kind", "unity")
        self.assertIn("`repo` に", (await self.cmd("project new", self.boss, None, "x", visibility="public")).said)
        i = await self.cmd("project new", self.boss, None, "公開版", "open-game", visibility="public", lfs="on")
        self.assertIn("誰でも見られます", i.said)
        self.assertIn("Unity", i.said)
        self.assertIn("公開のリポジトリを作り", (await i.click("作る")).said)
        self.c = max(p["category_id"] for p in self.store.projects())
        self.assertEqual((self.p()["public"], self.p()["push_docs"], self.gh.gitignore), (1, 0, "Unity"))
        self.assertIn("*.fbx filter=lfs", self.gh.files[".gitattributes"])
        self.assertEqual(self.bot.settings.get(self.c, "asset_root"), "Assets/Art")
        # 作れなかったときは、カテゴリは残り、理由が出る
        from app.github import GitHubError
        self.gh.repo_error = GitHubError(422, "権限が足りません")
        done = await (await self.cmd("project new", self.boss, None, "失敗", "bad")).click("作る")
        self.assertIn("リポジトリは作れませんでした", done.said)
        self.assertIn("権限が足りません", done.said)
        self.assertEqual(len(self.store.projects()), 4)

    async def test_repo_renamed_or_published(self):
        """GitHubの画面で名前や公開範囲を変えても、続けて使える。"""
        await self.start()
        self.gh.renamed, self.gh.private = "o/new-name", False
        for _ in range(2):
            await self.go_poll()
        self.assertEqual((self.p()["repo"], self.p()["public"], self.p()["push_docs"]), ("o/new-name", 1, 0))
        text = self.ch("progress_ch").text()
        self.assertEqual((text.count("名前が `o/r` から"), text.count("公開されました")), (1, 1))

    async def test_rename_from_discord(self):
        self.bot.cfg = dataclasses.replace(self.bot.cfg, github_org="team")
        await (await self.cmd("project new", self.boss, None, "旧名", "old")).click("作る")
        self.c = self.store.projects()[0]["category_id"]
        plan = self.ch("plan_ch")
        await self.cmd("invite", self.boss, plan, self.taro)
        self.assertIn("まとめ役か管理者", (await self.cmd("project rename", self.taro, plan, "新名")).said)
        self.assertIn("どちらか", (await self.cmd("project rename", self.boss, plan)).said)
        i = await self.cmd("project rename", self.boss, plan, "新名", "New Game")
        self.assertIn("**team/old** → **team/new-game**", i.said)
        self.assertEqual(self.p()["name"], "旧名")
        done = await i.click("変える")
        self.assertIn("変えました", done.said)
        self.assertEqual((self.p()["name"], self.p()["repo"]), ("新名", "team/new-game"))
        self.assertEqual(self.g.channels[self.c].name, "新名")
        self.assertIn("新名-まとめ役", [r.name for r in self.g.roles.values()])
        # まとめ役は企画の名前だけ変えられ、リポジトリは管理者だけ
        self.taro.roles.append(self.g.get_role(self.p()["lead_role"]))
        self.assertIn("管理者だけ", (await self.cmd("project rename", self.taro, plan, repo="x")).said)
        await (await self.cmd("project rename", self.taro, plan, "三つ目")).click("変える")
        self.assertEqual((self.p()["name"], self.p()["repo"]), ("三つ目", "team/new-game"))
        # 企画用のOrganizationの外にあるリポジトリは変えない
        self.store.set_project(self.c, repo="someone/else")
        self.assertIn("GitHubの画面で", (await self.cmd("project rename", self.boss, plan, repo="x")).said)

    async def test_renamed_notice_once(self):
        await self.start()
        await tracker.renamed(self.bot, self.c, "o/next")
        self.gh.renamed = "o/next"
        await self.go_poll()
        self.assertEqual(self.ch("progress_ch").text().count("名前が `o/r` から"), 1)
        self.assertIn("git remote set-url origin https://github.com/o/next.git", self.ch("progress_ch").text())

    async def test_channels_without_forum(self):
        self.g.forum = False
        await self.start(link=False)
        m = Msg(self.ch("bug_ch"), "落ちる", self.hana)
        await self.bot.on_message(m)
        self.assertEqual(self.store.one("SELECT kind FROM topics")["kind"], "bug")
        i = await self.press("topic_issue", self.hana, 1, self.ch("bug_ch"))
        self.assertIn("つながっていません", i.said)

    async def test_overwrites(self):
        await self.start(link=False)
        look, talk = self.ch("progress_ch").overwrites, self.ch("plan_ch").overwrites
        member, viewer = (self.g.get_role(self.p()[k]) for k in ("member_role", "viewer_role"))
        self.assertFalse(look[member].send_messages or talk[viewer].send_messages or look[self.g.default_role].view_channel)
        self.assertTrue(talk[member].send_messages)

    # ---- Issue ----
    async def test_bug_to_result(self):
        """報告 → Issue → 着手 → PR → マージ → まだ → もう一度 → 完了。"""
        await self.start()
        n, thread = await self.make_issue()
        self.assertIn("毎回起きますか", thread.text())
        self.assertIn("担当の候補: 太郎、花子", thread.text())
        self.assertIn("https://discord.com/channels/", self.gh.items[n]["body"])
        self.assertNotIn("花子", self.gh.items[n]["body"])
        i = await self.press("claim", self.taro, n, thread)
        self.assertIn("担当になりました", (await i.fill("Assets/Scripts/Player")).said)
        self.assertEqual(self.gh.items[n]["assignees"], [{"login": "taro"}])
        self.assertIn("対応中です", (await self.press("claim", self.hana, n, thread)).said)
        self.assertIn("別の人", (await self.press("checker", self.taro, n, thread)).said)
        pr = self.gh.new_pull("直した", "taro", f"{n}-fix", f"Closes #{n}\n<!-- x -->\n確認方法: 飛ぶ <@1>", draft=True)
        await self.go_poll()
        self.assertEqual(self.issue(n)["status"], tracker.WORKING)
        pr["draft"] = False
        await self.go_poll()
        self.assertEqual(self.issue(n)["status"], tracker.REVIEW)
        self.gh.merge(pr, closes=n)
        await self.go_poll()
        self.assertEqual(self.issue(n)["status"], tracker.CHECK)
        self.assertIn(f"<@{self.hana.id}> **対応が入りました", thread.text())
        self.assertIn("確認方法: 飛ぶ", thread.text())
        self.assertNotIn("<@1>", thread.text())
        i = await self.press("not_fixed", self.hana, n, thread)
        await i.fill("2回目ですり抜ける")
        self.assertEqual((self.gh.items[n]["state"], self.issue(n)["status"]), ("open", tracker.WORKING))
        await self.go_poll()
        self.assertEqual(self.issue(n)["status"], tracker.WORKING)
        # 見回りの間に、作成からマージまで終わったPR
        self.gh.merge(self.gh.new_pull("直した2", "taro", "x", f"Fixes #{n}"), closes=n)
        await self.go_poll()
        self.assertEqual(self.issue(n)["status"], tracker.CHECK)
        await self.press("fixed", self.hana, n, thread)
        self.assertEqual(self.issue(n)["status"], tracker.DONE)
        before = len(thread.messages)
        await self.go_poll()
        self.assertEqual(len(thread.messages), before)

    async def test_without_claude(self):
        """APIキーがなくても、報告からIssue、着手までできる。"""
        await self.start()
        self.bot.cfg = dataclasses.replace(self.bot.cfg, ai=False)
        self.asked.clear()
        thread = await self.topic()
        self.assertNotIn("Claude", thread.text())
        i = await self.press("topic_issue", self.hana, thread.id, thread)
        self.assertIn("APIキーがまだ", i.said)
        self.assertIn("壁をすり抜ける", i.said)
        self.assertIn("【バグ】", i.said)
        shown = await (await i.click("直す")).fill("壁を抜ける", "内容を手で書いた", "Player")
        self.assertNotIn("APIキーがまだ", shown.said)
        await shown.click("登録する")
        n = max(self.gh.items)
        self.assertIn("内容を手で書いた", self.gh.items[n]["body"])
        self.assertIn("担当になりました", (await (await self.press("claim", self.taro, n, thread)).fill("Player")).said)
        plan = self.ch("plan_ch")
        await self.bot.chat(self.c, plan, Msg(plan, "どう？", self.hana))
        self.assertIn("APIキーがまだ", plan.text())
        for act in ("role_draft", "explain"):
            self.gh.prs.setdefault(n, {"title": "x", "body": ""})
            self.store.run("UPDATE members SET can='x'")
            self.store.set_project(self.c, sheet="")
            self.assertIn("APIキーがまだ", (await self.press(act, self.taro, n)).said, act)
        self.assertEqual(self.asked, [])

    async def test_similar_and_public(self):
        self.gh.private = False
        await self.cmd("project new", self.boss, None, "公開")
        self.c = self.store.projects()[0]["category_id"]
        self.assertIn("管理者だけ", (await self.cmd("project link", self.taro, self.ch("plan_ch"), "o/r")).said)
        i = await self.cmd("project link", self.boss, self.ch("plan_ch"), "o/r")
        self.assertIn("公開リポジトリ", i.said)
        await i.click("文書は送らず")
        self.assertEqual((self.p()["public"], self.p()["push_docs"]), (1, 0))
        self.store.run("INSERT INTO issues(category_id,number,title,url) VALUES(?,?,?,?)", self.c, 50, "ジャンプすると壁をすり抜ける", "u")
        thread = self.g.add(Thread(self.ch("plan_ch"), "x"))
        self.replies.append(json.dumps(DRAFT, ensure_ascii=False))
        i = await self.press("topic_issue", self.boss, thread.id, thread)
        self.assertIn("似たIssue", i.said)
        self.assertIn("誰でも見られます", i.said)
        edit = await i.click("直す")
        shown = await edit.fill("別の題名", "本文", "a、b")
        self.assertIn("別の題名", shown.said)
        self.assertNotIn("似たIssue", shown.said)

    async def test_limits_and_overlap(self):
        await self.start()
        numbers = [(await self.make_issue(title=t, areas=[a]))[0] for t, a in (
            ("敵の動き", "Assets/Enemy"), ("得点の表示", "Assets/UI/Score.cs"), ("音量の設定", "Assets/UI"), ("題名画面", "Title"))]
        for n, area in zip(numbers[:2], ("Assets/Enemy", "Assets/UI/Score.cs")):
            await (await self.press("claim", self.taro, n)).fill(area)
        self.assertIn("2件まで", (await self.press("claim", self.taro, numbers[3])).said)
        await (await self.press("claim", self.hana, numbers[2])).fill("Assets/UI")
        thread = self.g.channels[self.issue(numbers[2])["thread_id"]]
        self.assertIn("場所が重なっています", thread.text())
        # GitHub側で先に担当が付いた場合
        self.gh.items[numbers[3]]["assignees"] = [{"login": "other"}]
        self.assertIn("GitHubで other", (await (await self.press("claim", self.hana, numbers[3])).fill("")).said)
        # 手放す
        self.assertIn("だけです", (await self.press("release", self.hana, numbers[0])).said)
        await self.press("release", self.taro, numbers[0])
        self.assertEqual((self.issue(numbers[0])["status"], self.gh.items[numbers[0]]["assignees"]), (tracker.OPEN, []))

    async def test_github_side_changes(self):
        await self.start()
        n, thread = await self.make_issue()
        self.gh.items[n]["assignees"] = [{"login": "Taro"}]
        await self.go_poll()
        self.assertEqual(self.issue(n)["assignee_id"], self.taro.id)
        await self.gh.comment("r", n, "始めます\n触る場所: a.cs, b.cs")
        await self.go_poll()
        self.assertEqual(self.issue(n)["areas"], "a.cs\nb.cs")
        self.gh.new_pull("別の人のPR", "hana", "y", f"Closes #{n}")
        await self.go_poll()
        self.assertIn("別のPRを出しています", thread.text())
        self.gh.items[n]["assignees"] = []
        await self.go_poll()
        self.assertIsNone(self.issue(n)["assignee_id"])
        self.gh.new_issue("GitHubで作った")
        await self.go_poll()
        self.assertIn("GitHubで作った", self.ch("progress_ch").text())
        self.gh.items[n]["state"] = "closed"
        await self.go_poll()
        self.assertEqual(self.issue(n)["status"], tracker.DONE)

    async def test_branches(self):
        await self.start()
        feed = self.ch("progress_ch")
        self.gh.push("1-a", "taro", "src/x.cs", "package-lock.json")
        self.gh.push("2-b", "hana", "src/x.cs", "package-lock.json", behind=25)
        self.gh.push("kikaku-room", "bot", "src/x.cs")
        await self.go_poll()
        self.assertEqual(feed.text().count("同じファイルを変えています"), 1)
        self.assertNotIn("package-lock", feed.text())
        self.assertIn("25件遅れています", feed.text())
        await self.go_poll()
        self.assertEqual(feed.text().count("同じファイルを変えています"), 1)
        i = await self.cmd("use", self.hana, self.ch("plan_ch"), "src")
        self.assertIn("作業中のブランチでも変わっています", i.said)
        self.assertIn("使用中です", (await self.cmd("use", self.taro, self.ch("plan_ch"), "src/x.cs")).said)
        await self.go_poll()
        self.assertIn("が使用中の `src`", feed.text())
        self.assertIn("だけです", (await self.cmd("done", self.taro, self.ch("plan_ch"), "src")).said)
        self.assertIn("返しました", (await self.cmd("done", self.hana, self.ch("plan_ch"), "src")).said)
        self.assertIn("作業の状況", self.bot.space(self.c).read("status/作業状況.md"))

    async def test_nudge(self):
        await self.start()
        n, thread = await self.make_issue()
        await (await self.press("claim", self.taro, n)).fill("a")
        self.store.set_issue(self.c, n, active_at=now() - 4 * 86400)
        await tracker.nudge(self.bot, self.c)
        await tracker.nudge(self.bot, self.c)
        self.assertEqual(thread.text().count("続けますか"), 1)
        await self.press("keep", self.taro, n, thread)
        self.assertIsNone(self.issue(n)["nudged_at"])
        self.store.set_issue(self.c, n, nudged_at=now() - 3 * 86400)
        await tracker.nudge(self.bot, self.c)
        self.assertEqual(self.issue(n)["status"], tracker.OPEN)

    async def test_releases_board_report(self):
        await self.start()
        n, _ = await self.make_issue()
        plan = self.ch("plan_ch")
        self.assertIn("形で", (await self.cmd("release set", self.boss, plan, "展示会", "2月")).said)
        self.assertIn("まとめ役か", (await self.cmd("release set", self.taro, plan, "展示会", "2099-02-10")).said)
        self.assertIn("ありません", (await self.cmd("release mark", self.taro, plan, n, "展示会")).said)
        for name, day in (("マスターアップ", "2099-06-01"), ("展示会", "2099-02-10"), ("仮公開", "2099-04-01")):
            await self.cmd("release set", self.boss, plan, name, day)
        await self.cmd("release mark", self.taro, plan, n, "展示会")
        await self.go_poll()
        self.assertEqual(self.issue(n)["release"], "展示会")

        def goals():
            f = self.ch("progress_ch").get_partial_message(self.p()["board_msg"]).kw["embed"].fields[0]
            return f.value.strip().splitlines()
        self.assertEqual([x.split("**")[1] for x in goals()], ["展示会", "仮公開", "マスターアップ"])
        self.assertIn("残り1件 / 全1件", goals()[0])
        self.bot.settings.set(self.c, "release_view", "next")
        await self.go_poll()
        self.assertEqual(len(goals()), 1)
        # 下書きの画面で選ぶ
        m, _ = await self.make_issue(title="得点の保存", release="仮公開")
        self.assertEqual((self.issue(m)["release"], self.gh.items[m]["milestone"]["title"]), ("仮公開", "仮公開"))
        # GitHubの画面で名前と日付を変え、新しい予定も作った
        next(g for g in self.gh.goals.values() if g["title"] == "仮公開").update(title="体験版", due_on="2099-01-05T08:00:00Z")
        self.gh.goals[900] = {"number": 900, "title": "日付なし", "due_on": None, "state": "open"}
        await self.go_poll()
        self.assertEqual([r["name"] for r in tracker.releases(self.store, self.c)], ["体験版", "展示会", "マスターアップ", "日付なし"])
        self.assertEqual(self.issue(m)["release"], "体験版")
        self.assertIn("残っているIssueが1件", (await self.cmd("release done", self.boss, plan, "展示会")).said)
        await self.go_poll()
        said = "\n".join(tracker.release_lines(self.store, self.c))
        self.assertIn("日付は未定", said)
        self.assertNotIn("展示会", said)
        await self.cmd("release mark", self.taro, plan, n)
        self.assertIsNone(self.gh.items[n]["milestone"])
        for k in range(100, 200):
            self.store.run("INSERT INTO issues(category_id,number,title,url) VALUES(?,?,?,?)", self.c, k, "長" * 200, "https://github.com/o/r/issues/1")
            self.store.run("INSERT INTO branches VALUES(?,?,?,?,?,?,?,?,?)", self.c, f"b{k}", "s", "m", "x", 1, 0, "[]", now())
        e = tracker.board_embed(self.store, self.p())
        self.assertTrue(len(e) <= 6000 and all(len(f.value) <= 1024 for f in e.fields))
        self.replies.append("順調です")
        self.assertIn("順調です", (await self.cmd("report", self.taro, self.ch("plan_ch"))).said)
        pr = self.gh.new_pull("x", "taro", "z")
        self.replies.append("説明です")
        self.assertIn("説明です", (await self.press("explain", self.taro, pr["number"])).said)
        self.assertEqual(self.asked[-1][0], "claude-sonnet-5-6")

    async def test_server_setup(self):
        """参加したときに1度だけ共通の場所を作り、消されても勝手に作り直さない。"""
        self.g.owner_id = self.boss.id
        self.g.add(Chan(self.g, "もとからある"))
        for _ in range(2):
            await self.bot.on_guild_join(self.g)
        ch = {c.name: c for c in self.g.channels.values()}
        self.assertEqual(set(ch), {"もとからある", "はじめに", "共通", "お知らせ", "雑談", "質問", "共通資料", "作業通話", "掲示板", "アイデア箱", "参考資料", "企画ルーム管理", "参加申請", "設定", "変更履歴", "共通ルール"})
        self.assertIsNone(ch["もとからある"].overwrites)
        role = {r.name: r for r in self.g.roles.values()}
        self.assertEqual({r.name for r in self.boss.roles}, {"メンバー", "企画ルーム管理者"})
        everyone, member, manager = self.g.default_role, role["メンバー"], role["企画ルーム管理者"]

        def can(name, who):
            o = ch[name].overwrites.get(who)
            return (o.view_channel, o.send_messages) if o else (None, None)
        self.assertEqual(can("はじめに", everyone), (True, False))
        self.assertEqual([can(n, everyone)[0] for n in ("お知らせ", "雑談", "作業通話", "共通資料", "設定")], [False] * 5)
        self.assertEqual([can(n, member) for n in ("お知らせ", "雑談", "共通資料", "設定")], [(True, False), (True, True), (True, False), (None, None)])
        self.assertEqual([can(n, manager) for n in ("お知らせ", "設定")], [(True, True), (True, False)])
        self.assertEqual([can(n, member) for n in ("掲示板", "アイデア箱")], [(True, False), (True, True)])
        self.assertEqual([len(ch[n].messages) for n in ("設定", "掲示板", "アイデア箱", "参考資料")], [1] * 4)
        first = ch["はじめに"]
        self.assertEqual(len(first.messages), 1)
        self.assertIn("# 企画開発室へようこそ", first.text())
        self.assertIn("管理者が承認すると", first.text())
        self.assertIn("権限がありません", (await self.cmd("welcome", self.taro, first)).said)
        i = await self.cmd("welcome", self.boss, first)
        await i.fill("{server}の案内")
        self.assertIn("企画開発室の案内", first.text())
        # ボタンだけで参加できる方式にも変えられる
        from app import admin
        i = Press(self.boss, self.g, ch["設定"], self.bot)
        await admin.open_setting(self.bot, i, 0, "join")
        with patch.object(discord.ui.Select, "values", ["button"]):
            await i.view.children[0].callback(Press(self.boss, self.g, ch["設定"], self.bot))
        self.assertIn("「メンバーになる」を押すと", first.text())
        self.c = 0
        self.assertIn("メンバーになりました", (await self.press("join", self.taro, 0, first)).said)
        self.assertIn(member, self.taro.roles)
        # 消されたものは /setup のときだけ作り直す
        del self.g.channels[ch["雑談"].id]
        await self.bot.on_guild_join(self.g)
        self.assertNotIn("雑談", [c.name for c in self.g.channels.values()])
        await self.cmd("setup", self.boss, first)
        self.assertIn("雑談", [c.name for c in self.g.channels.values()])
        self.assertEqual(sum(c.name == "お知らせ" for c in self.g.channels.values()), 1)

    async def test_new_member_must_be_approved(self):
        self.g.owner_id, self.c = self.boss.id, 0
        self.g.users = {self.boss.id: self.boss}
        await self.bot.on_guild_join(self.g)
        everyone = self.g.default_role
        # 持ち主だけの新しいサーバーでは、全体の権限も自動で絞る。通話などは変えない
        self.assertFalse(everyone.permissions.view_channel or everyone.permissions.create_instant_invite or everyone.permissions.mention_everyone)
        self.assertTrue(everyone.permissions.connect)
        ask, first = (next(c for c in self.g.channels.values() if c.name == n) for n in ("参加申請", "はじめに"))
        self.assertIn("権限を厳しくしました", ask.text())
        self.taro.guild, self.taro.created_at = self.g, datetime.now(timezone.utc)
        self.g.users[self.taro.id] = self.taro
        await self.bot.on_member_join(self.taro)
        self.assertEqual(self.taro.roles, [])
        self.assertIn("30日たっていない", ask.text())
        i = await self.press("join", self.taro, 0, first)
        await i.fill("たろう", "花子の紹介")
        self.assertEqual(ask.text().count("参加の申請"), 1)
        self.assertIn("花子の紹介", ask.text())
        self.assertIn("管理者だけ", (await self.press("approve", self.taro, self.taro.id, ask)).said)
        await self.press("hold", self.boss, self.taro.id, ask)
        self.assertIn("承認されていません", (await self.press("join", self.taro, 0, first)).said)
        await self.press("approve", self.boss, self.taro.id, ask)
        self.assertEqual([r.name for r in self.taro.roles], ["メンバー"])
        self.assertIn("もう承認", (await self.press("approve", self.boss, self.taro.id, ask)).said)
        # 出て行って入り直すと、もう一度承認が必要
        self.taro.roles = []
        await self.bot.on_member_remove(self.taro)
        self.assertIn("もうサーバーにいません", (await self.press("approve", self.boss, self.taro.id, ask)).said)
        await self.bot.on_member_join(self.taro)
        self.assertEqual(self.taro.roles, [])
        # 承認前の人は、企画にも追加できない
        await self.cmd("project new", self.boss, None, "ゲーム")
        self.c = self.store.projects()[0]["category_id"]
        self.assertIn("承認されていません", (await self.cmd("invite", self.boss, self.ch("plan_ch"), self.taro)).said)
        self.assertEqual(self.taro.roles, [])
        # ボットが止まっている間に入った人
        self.hana.guild, self.hana.joined_at = self.g, datetime.now(timezone.utc) + timedelta(hours=1)
        self.g.users[self.hana.id] = self.hana
        for _ in range(2):
            await server.catch_up(self.bot, self.g)
        self.assertEqual(ask.text().count("（花子）"), 1)
        # 元に戻す
        await self.press("unlock", self.boss, 0, ask)
        self.assertTrue(everyone.permissions.view_channel and everyone.permissions.mention_everyone)

    async def test_existing_server_is_not_locked(self):
        """すでに人がいるサーバーでは、ボタンを押すまで全体の権限を変えない。"""
        self.g.owner_id, self.c = self.boss.id, 0
        await self.bot.on_guild_join(self.g)
        ask = next(c for c in self.g.channels.values() if c.name == "参加申請")
        self.assertTrue(self.g.default_role.permissions.view_channel)
        self.assertIn("すでに3人", ask.text())
        self.assertIn("管理者だけ", (await self.press("lock", self.taro, 0, ask)).said)
        i = await self.press("lock", self.boss, 0, ask)
        self.assertIn("太郎", i.said)
        await i.click("厳しくする")
        self.assertFalse(self.g.default_role.permissions.view_channel)

    async def test_server_setup_without_permission(self):
        """途中で権限が足りなくても止まらず、/setup で続きから作れる。"""
        self.g.owner_id = self.boss.id
        with patch.object(self.g, "create_category", AsyncMock(side_effect=discord.Forbidden(MagicMock(status=403), "x"))):
            await self.bot.on_guild_join(self.g)
        self.assertIsNone(self.store.meta("prepared"))
        await self.cmd("setup", self.boss, None)
        names = [c.name for c in self.g.channels.values()]
        self.assertEqual((names.count("はじめに"), names.count("設定"), len(self.g.roles)), (1, 1, 2))

    # ---- 素材 ----
    async def submit(self, thread, user, *files, text=""):
        m = Msg(thread, text, user)
        m.attachments = list(files)
        thread.messages.append(m)
        await self.bot.on_message(m)
        return await self.press("asset_submit", user, m.id, thread)

    async def info(self, i, origin, *values):
        return await (await i.click(origin)).fill(*values)

    async def test_asset_flow(self):
        """依頼 → 提出 → 直し → 採用 → PR → マージ → 確認。"""
        await self.start()
        thread = await self.topic(kind="asset_ch")
        self.assertIn("素材のスレッド", thread.text())
        i = await self.press("asset_order", self.boss, thread.id, thread)
        shown = await i.fill("敵の絵", "丸い敵", "512×512のPNG", "1月末", "")
        await shown.click("登録する")
        n = max(self.gh.items)
        self.assertIn("512×512", self.gh.items[n]["body"])
        await (await self.press("claim", self.hana, n, thread)).fill("")
        self.assertIn("元データです", (await self.submit(thread, self.hana, File("a.psd"))).said)
        self.assertIn("取り込めない種類", (await self.submit(thread, self.hana, File("a.exe"))).said)
        i = await self.submit(thread, self.hana, File("てき.png", b"v1", 512), File("てき.psd"))
        self.assertIn("第1版", i.said)
        self.assertIn("512×512", i.said)
        self.assertEqual(self.issue(n)["status"], tracker.REVIEW)
        first = self.store.one("SELECT MAX(id) AS n FROM asset_versions")["n"]
        await (await self.press("asset_fix", self.taro, first, thread)).fill("輪郭を太く")
        self.assertEqual(self.issue(n)["status"], tracker.WORKING)
        await self.submit(thread, self.hana, File("てき2.png", b"v2", 512))
        self.assertIn("新しい版", (await self.press("asset_adopt", self.taro, first, thread)).said)
        self.assertIn("別の人", (await self.press("asset_adopt", self.hana, first + 1, thread)).said)
        self.assertIn("出どころと利用条件が未記入", (await self.cmd("asset check", self.taro, self.ch("plan_ch"))).said)
        i = await self.press("asset_adopt", self.taro, first + 1, thread)
        self.assertIn("半角", (await self.info(i, "自作", "てき", "花子", "自由")).said)
        self.assertIn("採用しました", (await self.info(i, "自作", "enemy_slime", "花子", "このゲームだけ")).said)
        self.assertEqual(self.gh.files, {"assets/images/enemy_slime.png": b"v2"})
        self.assertIn("もう採用", (await self.press("asset_adopt", self.taro, first + 1, thread)).said)
        await self.go_poll()
        self.assertNotIn("別のPR", thread.text())
        pr = next(p for p in self.gh.prs.values() if p["head"]["ref"] == "sozai/enemy_slime")
        self.assertIn(f"Closes #{n}", pr["body"])
        self.assertIn("取り込み待ち", str(tracker.board_embed(self.store, self.p()).to_dict()))
        self.gh.merge(pr, closes=n)
        await self.go_poll()
        self.assertEqual(assets.get(self.store, thread.id)["status"], assets.MERGED)
        self.assertEqual(self.issue(n)["status"], tracker.CHECK)
        doc = self.bot.space(self.c).read("docs/素材一覧.md")
        for text in ("enemy_slime", "このゲームだけ", "クレジットに載せる候補", "取り込み済み"):
            self.assertIn(text, doc)
        self.assertIn("見つかりません", (await self.cmd("asset check", self.taro, self.ch("plan_ch"))).said)

    async def test_asset_3d_and_link(self):
        await self.start()
        self.bot.settings.set(self.c, "asset_root", "Assets/Art")
        thread = await self.topic(kind="asset_ch")
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            for name in ("tree/tree.fbx", "tree/葉.png", "tree/memo.txt", "tree/tree.blend"):
                z.writestr(name, name)
        await self.submit(thread, self.hana, File("tree.zip", data.getvalue()))
        i = await self.press("asset_adopt", self.taro, 1, thread)
        self.assertIn("URL", (await self.info(i, "外部", "tree", "Someone", "CC BY 4.0", "なし")).said)
        await self.info(i, "外部", "tree", "Someone", "CC BY 4.0", "https://example.com/tree")
        self.assertEqual(sorted(self.gh.files), ["Assets/Art/models/tree/tree.fbx", "Assets/Art/models/tree/葉.png"])
        # リンクでの提出は、手で取り込む
        other = await self.topic(kind="asset_ch")
        await self.submit(other, self.hana, text="大きいです https://drive.google.com/file/d/abc")
        i = await self.press("asset_adopt", self.taro, 2, other)
        self.assertIn("ほかの素材", (await self.info(i, "AI生成", "tree", "ツール", "商用可")).said)
        await self.info(i, "AI生成", "bgm", "ツール", "商用可")
        self.assertIn("手で取り込む素材", self.ch("progress_ch").text())
        self.assertIn("AI生成です", (await self.cmd("asset check", self.taro, self.ch("plan_ch"))).said)
        await self.press("asset_done", self.taro, other.id, other)
        self.assertEqual(assets.get(self.store, other.id)["status"], assets.MERGED)

    def test_asset_places(self):
        plan = assets.plan_files
        self.assertEqual(list(plan("se", "音", "a", {"x.WAV": b""})), ["a/audio/se.wav"])
        self.assertEqual(list(plan("walk", "絵", "a", {"1.png": b"", "2.png": b""})), ["a/images/walk_1.png", "a/images/walk_2.png"])
        self.assertEqual(assets.kind_of(["a.png", "b.fbx"]), "3D")

    async def test_digest_ci_and_errors(self):
        await self.start()
        self.store.run("INSERT OR REPLACE INTO settings VALUES(?,?,?)", self.c, "digest_hour", "0")
        self.store.set_project(self.c, digest_day=None)
        self.gh.push("1-a", "taro", "x")
        self.gh.new_pull("失敗", "taro", "1-a")
        self.gh.ci_result = "failure"
        await self.go_poll()
        text = self.ch("progress_ch").text()
        self.assertIn("今日のコミット", text)
        self.assertEqual(text.count("テストに失敗"), 1)
        from app.github import GitHubError
        with patch.object(self.gh, "issues", AsyncMock(side_effect=GitHubError(401))):
            await self.go_poll()
            await self.go_poll()
        self.assertEqual(self.ch("progress_ch").text().count("状況を取れません"), 1)

    async def test_permissions_and_budget(self):
        await self.start()
        n, thread = await self.make_issue()
        for act in ("claim", "area", "checker", "topic_issue", "role_edit", "explain"):
            self.assertIn("メンバーだけ", (await self.press(act, self.out, n)).said, act)
        self.assertIn("まとめ役か管理者", (await self.press("skills_pr", self.taro)).said)
        self.assertIn("99", (await self.press("skills_pr", self.boss)).said)
        self.assertEqual(len(self.gh.files), 5)
        self.store.add_usage(self.c, 100)
        self.assertIn("上限", (await self.press("topic_issue", self.hana, thread.id, thread)).said)
        await self.cmd("project archive", self.boss, self.ch("plan_ch"))
        self.assertIn("保管済み", (await self.press("claim", self.taro, n)).said)

    async def test_chat_and_deeper(self):
        await self.start(link=False)
        from app import bot as bot_module
        seen = []

        class T:
            def __init__(s, ws, ui, setup, **kw): s.ws, s.ui, s.setup, s.kw = ws, ui, setup, kw

            async def run(s, prompt):
                seen.append((s.setup.model, s.kw["session_id"], prompt))
                await s.ui.text("返事")
                s.ws._put("docs/企画書.md", f"変更{len(seen)}")
                return types.SimpleNamespace(session_id="S", cost=0.1, error=None)
        plan = self.ch("plan_ch")
        plan.messages += [Msg(plan, "前の話", self.taro)]
        m = Msg(plan, "どう？", self.hana)
        with patch.object(bot_module, "Turn", T):
            await self.bot.chat(self.c, plan, m)
            self.assertIn("[太郎] 前の話", seen[0][2])
            self.assertIn("view", next(x for x in plan.messages if x.content == "返事").kw)
            await self.bot.chat(self.c, plan, deep=True)
        self.assertEqual(seen[1][:2], ("claude-sonnet-5-6", "S"))
        self.assertIn("資料を更新", plan.text())
        self.assertAlmostEqual(self.store.used(self.c), 0.2)


class TextTest(unittest.TestCase):
    def test_text(self):
        text = "前\n```py\n" + "\n".join(f"line {n} " + "あ" * 50 for n in range(200)) + "\n```\n後\n" + "長" * 5000
        parts = split(text)
        self.assertTrue(all(len(p) <= 1900 and p.count("```") % 2 == 0 for p in parts))
        self.assertEqual("".join(parts).count("長"), 5000)
        self.assertEqual(areas_of("`a/b/`、c, c\n d"), ["a/b", "c", "d"])
        self.assertTrue(same_place("Assets/UI", "assets/ui/a.cs") and same_place("Player.cs", "x/Player.cs"))
        self.assertFalse(same_place("UI", "UIX") or same_place("a/b", "a/c"))
        self.assertGreater(similarity("ジャンプで壁をすり抜ける", "ジャンプすると壁をすり抜ける"), 0.45)
        self.assertLess(similarity("敵の動きを直す", "音量の設定画面"), 0.45)
        self.assertEqual(roles.people("絵: 山田 花子、太郎\n音：募集中"), {"絵": ["山田 花子", "太郎"], "音": []})
        self.assertTrue(topics.body_of(DRAFT).startswith("## 内容"))


if __name__ == "__main__":
    unittest.main()
