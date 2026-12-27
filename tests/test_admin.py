"""設定・スキル・管理画面を確かめる。"""
import io
import json
import types
import unittest
import zipfile
from unittest.mock import AsyncMock, MagicMock

import discord

from app import admin
from app.bot import Bot
from app.common import Common, parse_skill, read_upload
from app.settings import COMMON, clean
from app.store import Store
from tests.test_discord import Chan, guild
from tests.test_setup import cfg

SKILL = "---\nname: Code Review\ndescription: 見るとき\nallowed-tools: Bash\nhooks: {}\n---\n本文"


def press(admin_=False, roles=()):
    i = MagicMock()
    i.user.display_name = "花子"
    i.user.guild_permissions.manage_guild = admin_
    i.user.roles = [types.SimpleNamespace(id=r) for r in roles]
    i.response.is_done = lambda: False
    for name in ("send_message", "edit_message", "send_modal", "defer"):
        setattr(i.response, name, AsyncMock())
    i.followup.send = AsyncMock()
    return i


def make_zip(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return data.getvalue()


class AdminTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = Bot(cfg(1), Store(":memory:"))
        self.g = guild()
        self.ch = {k: Chan(self.g) for k in ("settings_ch", "shared_ch", "history_ch")}
        self.bot.get_channel = {c.id: c for c in self.ch.values()}.get
        for k, c in self.ch.items():
            self.bot.store.meta(k, c.id)
            c.get_partial_message = self.partial(c)
        self.bot.store.run("INSERT INTO projects(category_id,name,member_role,dev_role) VALUES(7,'企画',1,2)")
        await self.bot.space(7).create("企画")

    @staticmethod
    def partial(channel):
        def get(i):
            for m in channel.messages:
                if m.id == i:
                    return m
            missing = MagicMock()
            missing.edit = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "x"))
            return missing
        return get

    def test_values(self):
        self.assertEqual(clean("monthly_limit", " 5.50 "), "5.5")
        self.assertEqual(clean("commands", "npm  test\nnpm test\npython -m pytest"), "npm test\npython -m pytest")
        for key, bad in (("monthly_limit", "nan"), ("monthly_limit", "-1"), ("wait_minutes", "abc"), ("web", "maybe"), ("commands", "rm x"),
                         ("commands", "python"), ("commands", "bash -c"), ("commands", "ls; rm"), ("commands", "/usr/bin/sudo ls"), ("commands", "a*")):
            with self.assertRaises(ValueError, msg=(key, bad)):
                clean(key, bad)

    def test_inheritance_and_budget(self):
        s, p = self.bot.settings, self.bot.store.project(7)
        self.assertEqual(s.get(7, "model_work"), "b")
        s.set(COMMON, "monthly_limit", "8"); self.assertEqual(s.number(7, "monthly_limit"), 8)
        s.set(7, "monthly_limit", "3"); self.assertEqual(s.number(7, "monthly_limit"), 3)
        self.bot.store.add_usage(7, 2.5); self.assertEqual(self.bot.budget(p), 0.5)
        s.set(COMMON, "total_limit", "2.6"); self.assertAlmostEqual(self.bot.budget(p), 0.1)
        s.set(7, "monthly_limit", None); self.assertEqual(s.number(7, "monthly_limit"), 8)

    def test_skill_import(self):
        skill = parse_skill(SKILL)
        self.assertEqual(skill.name, "code-review")
        self.assertNotIn("allowed-tools", skill.text())
        self.assertNotIn("hooks", skill.text())
        self.assertIn("allowed-tools", skill.notes[0])
        z = read_upload("a.skill", make_zip({"x/SKILL.md": SKILL, "x/scripts/a.py": "1"}))
        self.assertEqual(list(z.files), ["scripts/a.py"])
        self.assertEqual(len(z.notes), 2)
        self.bot.common.install(z)
        self.assertIn("scripts/a.py", self.bot.common.documents()["スキル：code-review"])
        for bad in ({"../SKILL.md": SKILL}, {"/etc/SKILL.md": SKILL}, {"a.txt": "x"}, {"SKILL.md": SKILL, "../../x": "1"}):
            with self.assertRaises(ValueError):
                read_upload("a.zip", make_zip(bad))
        for bad in ("本文だけ", "---\nname: ../x\ndescription: d\n---\nb", "---\n: [\n---\nb", "---\nname: a\n---\nb", "---\nname: 見直し\ndescription: d\n---\nb"):
            with self.assertRaises(ValueError):
                parse_skill(bad)
        with self.assertRaises(ValueError):
            read_upload("a.zip", b"broken")
        self.assertFalse(self.bot.common.remove("../../common"))

    async def test_permissions(self):
        for who, scope, key, opens in ((press(), 7, "web", False), (press(roles=[1]), 7, "web", False), (press(roles=[2]), 7, "web", True),
                                       (press(roles=[2]), 7, "monthly_limit", False), (press(roles=[2]), COMMON, "web", False),
                                       (press(True), COMMON, "web", True)):
            await admin.open_setting(self.bot, who, scope, key)
            self.assertEqual("view" in (who.response.send_message.await_args.kwargs), opens, (scope, key))

    async def test_change_updates_panel_and_history(self):
        i = press(True)
        await admin.open_setting(self.bot, i, COMMON, "monthly_limit")
        modal = i.response.send_modal.await_args.args[0]
        for text in ("20", "たくさん"):
            j = press(True)
            modal.fields[0]._value = text
            await modal.on_submit(j)
        self.assertIn("数字で", j.response.send_message.await_args.args[0])
        self.assertEqual(self.bot.settings.get(7, "monthly_limit"), "20")
        self.assertIn("10 → 20", self.ch["history_ch"].messages[0].content)
        self.assertEqual(len(self.ch["settings_ch"].messages), 1)
        self.assertLessEqual(len(admin.panel_embed(self.bot, 7).fields), 25)

    async def test_rules_and_skill_screens(self):
        i = press(True)
        await admin.open_rules(self.bot, i, COMMON)
        modal = i.response.send_modal.await_args.args[0]
        modal.fields[0]._value = "敬語で"
        await modal.on_submit(press(True))
        self.assertEqual(self.bot.setup_for(7, planning=True).rules.strip(), "敬語で")
        i = press(roles=[2])
        await admin.open_rules(self.bot, i, 7)
        modal = i.response.send_modal.await_args.args[0]
        modal.fields[0]._value = "短く"
        await modal.on_submit(press(roles=[2]))
        self.assertIn("短く", self.bot.space(7).documents()["docs/ルール.md"])
        i = press(True)
        await admin.open_skill(self.bot, i)
        modal = i.response.send_modal.await_args.args[0]
        for f, v in zip(modal.fields, ("Plan Review", "頼まれたとき", "手順")):
            f._value = v
        await modal.on_submit(press(True))
        self.assertEqual(self.bot.setup_for(7, planning=False).skills, ("plan-review",))
        self.assertEqual(len(self.ch["shared_ch"].messages), 2)
        self.bot.settings.set(7, "skills_off", json.dumps(["plan-review"]))
        self.assertEqual(self.bot.setup_for(7, planning=False).skills, ())

    async def test_setup_twice(self):
        """/setup は何度実行しても、チャンネルを重複して作らない。"""
        self.bot.store.run("DELETE FROM meta")
        made = {}
        role = MagicMock(id=900, mention="@管理者")
        category = MagicMock(id=901)

        async def create(name, **kw):
            c = Chan(self.g)
            c.get_partial_message = self.partial(c)
            made[c.id] = c
            return c
        category.create_text_channel = AsyncMock(side_effect=create)
        self.bot.get_channel = lambda n: made.get(n) or (category if n == 901 else None)
        i = press(True)
        i.guild.get_role = lambda n: role if n == 900 else None
        i.guild.create_role = AsyncMock(return_value=role)
        i.guild.create_category = AsyncMock(return_value=category)
        i.user.add_roles = AsyncMock()
        setup = self.bot.tree.get_command("setup")
        await setup.callback(i)
        await setup.callback(i)
        self.assertEqual(len(made), 3)
        i.guild.create_role.assert_awaited_once()
        self.assertEqual([len(c.messages) for c in made.values()], [1, 1, 0])

    def test_commands_and_panel(self):
        for c in self.bot.tree.get_commands():
            c.to_dict(self.bot.tree)
        self.assertTrue(admin.PanelView(self.bot, COMMON).is_persistent())


if __name__ == "__main__":
    unittest.main()
