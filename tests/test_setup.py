"""設定まわりを確かめる。"""
import base64
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestServer

from app import check, config, github
from app.bot import Bot
from app.store import Store
from app.workspace import Workspace


def cfg(guild=None):
    return config.Config("tok", Path(tempfile.mkdtemp()), guild, "gh", "", "a", "b", 30, 10, 0.5, 1)


class SetupTest(unittest.IsolatedAsyncioTestCase):
    def test_config(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(SystemExit, "DISCORD_TOKEN"):
                config.load()
        base = {"DISCORD_TOKEN": "x", "ANTHROPIC_API_KEY": "y", "GUILD_ID": "", "GITHUB_TOKEN": "g"}
        with patch.dict(os.environ, base, clear=True):
            loaded = config.load()
            self.assertIsNone(loaded.guild_id)
            self.assertTrue(loaded.ai)
            self.assertFalse({"DISCORD_TOKEN", "GITHUB_TOKEN"} & set(os.environ))
        with patch.dict(os.environ, {**base, "ANTHROPIC_API_KEY": ""}, clear=True):
            self.assertFalse(config.load().ai)
        for key in ("DISCORD_TOKEN", "GITHUB_TOKEN"):   # 貼り付けの失敗で混ざる文字
            with patch.dict(os.environ, {**base, key: "abc\x16def"}, clear=True):
                with self.assertRaisesRegex(SystemExit, key):
                    config.load()
        with patch.dict(os.environ, {**base, "WAIT_MINUTES": "abc"}, clear=True):
            with self.assertRaisesRegex(SystemExit, "WAIT_MINUTES"):
                config.load()

    async def results(self, guilds, flags=1 << 19 | 1 << 15, guild=None, claude=200, token=200, github=200, key="key"):
        async def get(session, url, headers):
            if "anthropic" in url:
                return claude, {}
            if "github" in url:
                return github, {"login": "me"}
            return token, guilds if url.endswith("guilds") else {"id": "42", "name": "n", "flags": flags}
        with patch.object(check, "get", get):
            return await check.check(cfg(guild), key, None)

    async def test_check(self):
        one, two = [{"id": "1", "name": "A"}], [{"id": "1", "name": "A"}, {"id": "2", "name": "B"}]
        self.assertTrue(all(ok for ok, _ in await self.results(one)))
        self.assertTrue(all(ok for ok, _ in await self.results(one, claude=401, key="")))
        self.assertIn("client_id=42", str(await self.results([])))
        for bad in (dict(guilds=two), dict(guilds=one, guild=9), dict(guilds=one, flags=0), dict(guilds=one, flags=1 << 19),
                    dict(guilds=one, claude=401), dict(guilds=one, token=401), dict(guilds=one, github=401)):
            self.assertFalse(all(ok for ok, _ in await self.results(**bad)))

    def test_key_by_owner(self):
        """Organizationの外のリポジトリには、個人用の鍵だけを使う。"""
        both = github.GitHub("ORG", "team", "ME")
        self.assertEqual([both.key(x) for x in ("team/a", "Team/a", "me/a")], ["ORG", "ORG", "ME"])
        self.assertEqual(github.GitHub("ORG", "team").key("me/a"), "ORG")
        self.assertEqual(github.GitHub("", "", "ME").key("me/a"), "ME")
        self.assertEqual(github.GitHub("ORG", "", "ME").key("x/a"), "ORG")

    async def test_first_server_is_used(self):
        import types
        bot = Bot(cfg(), Store(":memory:"))
        bot.sync_commands = AsyncMock()
        bot.store.meta("prepared", 1)
        await bot.on_guild_join(types.SimpleNamespace(id=5, name="s"))
        await bot.on_guild_join(types.SimpleNamespace(id=6, name="t"))
        self.assertEqual(bot.guild_id, 5)
        bot.sync_commands.assert_awaited_once()

    async def test_push_documents(self):
        """文書は専用のブランチだけに送られ、鍵はフォルダに残らない。"""
        root = Path(tempfile.mkdtemp())
        remote = root / "r.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        (root / "conf").write_text(f'[url "file://{remote}"]\n insteadOf = https://github.com/o/r.git\n')
        with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(root / "conf")}):
            ws = Workspace(root / "p")
            await ws.create("企画")
            await ws.decide("改行\n# 見出し", "太郎")
            await ws.push("o/r", "SECRET")
            self.assertFalse(await ws.commit("変更なし"))
        refs = subprocess.run(["git", "-C", str(remote), "for-each-ref", "--format=%(refname)"], capture_output=True, text=True).stdout
        self.assertEqual(refs.strip(), "refs/heads/kikaku-room")
        self.assertIn("改行 # 見出し（太郎）", ws.documents()["docs/決定事項.md"])
        self.assertEqual(subprocess.run(["grep", "-r", "SECRET", str(root / "p")], capture_output=True).stdout, b"")

    async def test_github_client(self):
        """実際のHTTPで、変更なし(304)の扱い、エラー、PR作成を確かめる。"""
        seen = []

        async def handle(r):
            seen.append((r.method, r.path, await r.text()))
            if r.path.endswith("/issues"):
                if r.headers.get("If-None-Match") == '"1"':
                    return web.Response(status=304)
                return web.json_response([{"number": 1}], headers={"ETag": '"1"'})
            if "missing" in r.path:
                return web.json_response({"message": "Not Found"}, status=404)
            if r.path.endswith("/git/refs"):
                return web.json_response({"message": "Reference already exists"}, status=422)
            if r.path.endswith("/actions/runs"):
                return web.json_response({"workflow_runs": [{"workflow_id": 1, "conclusion": "success", "status": "completed"},
                                                            {"workflow_id": 1, "conclusion": "failure", "status": "completed"}]})
            if r.path.endswith("/contents/.gitattributes"):
                return web.json_response({"content": base64.b64encode(b"# x\n*.fbx filter=lfs diff=lfs merge=lfs -text\n").decode()})
            if r.path.endswith("/objects/batch"):
                o = json.loads(await r.text())["objects"][0]
                url = str(server.make_url("/store"))
                return web.json_response({"objects": [{**o, "actions": {"upload": {"href": url}, "verify": {"href": url}}}]})
            if r.path.endswith("/pulls") and r.method == "GET":
                return web.json_response([])
            return web.json_response({"object": {"sha": "a"}, "tree": {"sha": "b"}, "sha": "c", "html_url": "u"})
        app = web.Application()
        app.router.add_route("*", "/{x:.*}", handle)
        server = TestServer(app)
        await server.start_server()
        gh = github.GitHub("t")
        base = str(server.make_url("")).rstrip("/")
        with patch.object(github, "API", base), patch.object(github, "WEB", base):
            for _ in range(2):
                self.assertEqual(await gh.issues("o/r", None), [{"number": 1}])
            with self.assertRaisesRegex(github.GitHubError, "見つかりません"):
                await gh.repo("o/missing")
            self.assertEqual(await gh.ci("o/r", "s"), "success")
            self.assertEqual((await gh.propose_files("o/r", "main", "b", {"a": "x"}, "t", "b"))["html_url"], "u")
            self.assertTrue(await gh.start_repo("o/r", "main", {"a": "x"}, "t"))
            with self.assertRaisesRegex(github.GitHubError, "Administration"):
                await gh.create_repo("missing", "x", "d")
            self.assertEqual((await gh.create_repo("o", "x", "d"))["html_url"], "u")
            self.assertTrue(json.loads([b for m, p, b in seen if p == "/orgs/o/repos"][0])["private"])
            await gh.propose_files("o/r", "main", "b", {"m/a.fbx": b"model", "m/b.png": b"pic"}, "t", "b")
        tree = json.loads([body for m, p, body in seen if p.endswith("/git/trees")][-1])["tree"]
        self.assertIn("git-lfs.github.com/spec/v1", tree[0]["content"])
        self.assertIn("sha", tree[1])
        self.assertIn(("PUT", "/store", "model"), seen)
        self.assertIn("PATCH", [m for m, *_ in seen])
        await gh.session.close()
        await server.close()

    def test_issue_numbers(self):
        def pr(body, ref):
            return github.linked_issue({"title": "", "body": body, "head": {"ref": ref}})
        self.assertEqual([pr("Closes #12", "x"), pr("", "7-fix"), pr("", "taro/issue-8"), pr("#3 を参考に", "v2-ui"), pr(None, "main")],
                         [12, 7, 8, None, None])


if __name__ == "__main__":
    unittest.main()
