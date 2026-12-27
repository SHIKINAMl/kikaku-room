"""設定まわりを確かめる。"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app import check, config
from app.bot import Bot
from app.store import Store


def cfg(guild=None):
    return config.Config("tok", guild, Path(tempfile.mkdtemp()), "a", "b", 10, 30, 2, 1)


class SetupTest(unittest.IsolatedAsyncioTestCase):
    def test_config(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(SystemExit, "DISCORD_TOKEN と ANTHROPIC_API_KEY"):
                config.load()
        base = {"DISCORD_TOKEN": "x", "ANTHROPIC_API_KEY": "y", "GUILD_ID": ""}
        with patch.dict(os.environ, base, clear=True):
            self.assertIsNone(config.load().guild_id)
            self.assertNotIn("DISCORD_TOKEN", os.environ)
        with patch.dict(os.environ, {**base, "WAIT_MINUTES": "abc"}, clear=True):
            with self.assertRaisesRegex(SystemExit, "WAIT_MINUTES"):
                config.load()

    async def results(self, guilds, flags=1 << 19, guild=None, claude=200, token=200):
        async def get(session, url, headers):
            if "anthropic" in url:
                return claude, {}
            return token, guilds if url.endswith("guilds") else {"id": "42", "name": "n", "flags": flags}
        with patch.object(check, "get", get):
            return await check.check(cfg(guild), "key", None)

    async def test_check(self):
        one, two = [{"id": "1", "name": "A"}], [{"id": "1", "name": "A"}, {"id": "2", "name": "B"}]
        self.assertTrue(all(ok for ok, _ in await self.results(one)))
        self.assertIn("client_id=42", str(await self.results([])))
        for bad in (dict(guilds=two), dict(guilds=one, guild=9), dict(guilds=one, flags=0),
                    dict(guilds=one, claude=401), dict(guilds=one, token=401)):
            self.assertFalse(all(ok for ok, _ in await self.results(**bad)))

    async def test_first_server_is_used(self):
        import types
        bot = Bot(cfg(), Store(":memory:"))
        bot.sync_commands = AsyncMock()
        await bot.on_guild_join(types.SimpleNamespace(id=5, name="s"))
        await bot.on_guild_join(types.SimpleNamespace(id=6, name="t"))
        self.assertEqual(bot.guild_id, 5)
        bot.sync_commands.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
