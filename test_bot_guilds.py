"""The bot on several servers: allowed-guild list, per-server scout role (ID or name), commands in every server,
one shared queue, a clear denial and the server name in the request log. No network, no Discord."""
import test_support  # noqa: F401  (stdin guard)
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

import bot
from bot import NOT_AUTHORISED, ScoutBot, ScoutService, explain_denial, guild_label, member_role_ids
from bot_config import ROLE_MATCH, BotConfig, ConfigError, denial_message, is_authorised, load_config
from test_bot_handler import ENTRIES, FakeResponder, FakeRunner, FakeUploader, make_result

HOME, NEW = 111, 222
ENV = {"SCOUT_BOT_TOKEN": "TOKEN-SECRET", "SCOUT_GUILD_ID": str(HOME), "SCOUT_ALLOWED_USER_IDS": "42"}
CFG = BotConfig(token="TOKEN-SECRET", guild_id=HOME, allowed_user_ids=frozenset({42}), extra_guild_ids=frozenset({NEW}),
                guild_roles={NEW: "Scouter"})


def roles(*pairs):
    return [SimpleNamespace(id=i, name=n) for i, n in pairs]


class Config(unittest.TestCase):
    def load(self, **extra):
        return load_config(env_path="/nonexistent/bot.env", environ={**ENV, **extra})

    def test_the_current_server_stays_the_default(self):
        c = self.load()
        self.assertEqual((c.guild_ids, dict(c.guild_roles)), (frozenset({HOME}), {}))

    def test_more_servers_and_a_role_per_server(self):
        c = self.load(SCOUT_GUILD_IDS=f"{NEW}, 333", SCOUT_GUILD_ROLES=f"{NEW}=Scout Team;333=444")
        self.assertEqual(c.guild_ids, frozenset({HOME, NEW, 333}))
        self.assertEqual(dict(c.guild_roles), {NEW: "Scout Team", 333: "444"})

    def test_bad_values_are_refused_without_the_token(self):
        for extra in ({"SCOUT_GUILD_IDS": "x"}, {"SCOUT_GUILD_ROLES": f"{NEW}=Scouter"},   # server not in the list
                      {"SCOUT_GUILD_IDS": str(NEW), "SCOUT_GUILD_ROLES": f"{NEW}"}):
            with self.assertRaises(ConfigError, msg=extra) as cm:
                self.load(**extra)
            self.assertNotIn("TOKEN-SECRET", str(cm.exception))


class Roles(unittest.TestCase):
    def interaction(self, guild_id, member_roles):
        return SimpleNamespace(guild_id=guild_id, user=SimpleNamespace(id=7, roles=member_roles))

    def test_the_role_of_a_server_matches_by_name_or_id(self):
        i = self.interaction(NEW, roles((5, "everyone"), (9, "scouter")))          # name, any case
        self.assertIn(ROLE_MATCH, member_role_ids(i, CFG))
        self.assertTrue(is_authorised(7, CFG, member_role_ids(i, CFG)))
        by_id = BotConfig(token="t", guild_id=HOME, allowed_user_ids=frozenset({42}), extra_guild_ids=frozenset({NEW}),
                          guild_roles={NEW: "9"})
        self.assertIn(ROLE_MATCH, member_role_ids(i, by_id))

    def test_a_role_of_another_server_or_without_the_role_does_not_count(self):
        self.assertNotIn(ROLE_MATCH, member_role_ids(self.interaction(NEW, roles((5, "everyone"))), CFG))
        self.assertNotIn(ROLE_MATCH, member_role_ids(self.interaction(HOME, roles((9, "Scouter"))), CFG))
        self.assertFalse(is_authorised(7, CFG, member_role_ids(self.interaction(NEW, roles((5, "x"))), CFG)))

    def test_the_denial_names_the_role(self):
        self.assertIn("**Scouter** role", explain_denial(NOT_AUTHORISED, CFG, NEW))
        self.assertIn("only the bot owners", explain_denial(NOT_AUTHORISED, CFG, HOME))
        self.assertEqual(explain_denial("Invalid input: x", CFG, NEW), "Invalid input: x")
        self.assertTrue(denial_message(CFG, NEW, NOT_AUTHORISED).startswith(NOT_AUTHORISED))


class Service(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.runner = FakeRunner()
        self.service = ScoutService(CFG, ENTRIES, run_fn=self.runner, upload_fn=FakeUploader(),
                                    summarize_fn=lambda r, db: "summary", backup_fn=lambda db: None)

    async def test_the_request_log_names_the_server_and_a_stranger_is_told_the_role(self):
        r = FakeResponder()
        with self.assertLogs("scout.bot", level="INFO") as cm:
            await self.service.handle(7, r, player="Alice", guild_id=NEW, guild_name="Other Server")
        self.assertTrue(any("scout request guild=Other Server user_id=7 accepted=False" in m for m in cm.output))
        self.assertEqual(len(r.events), 1)
        self.assertIn("**Scouter** role", r.events[0][1])

    async def test_one_queue_serves_every_server(self):
        from test_bot_extras import PingResponder as Responder
        running, peak, order = 0, 0, []

        async def run_fn(request, *, timeout, **kw):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            order.append(request.player)
            await asyncio.sleep(0.05)
            running -= 1
            return make_result()
        service = ScoutService(CFG, ENTRIES, run_fn=run_fn, upload_fn=FakeUploader(),
                               summarize_fn=lambda r, db: "summary", backup_fn=lambda db: None)
        a = asyncio.create_task(service.handle(42, Responder(), player="Alice", guild_id=HOME, guild_name="Home"))
        b = asyncio.create_task(service.handle(42, Responder(), player="Bob", guild_id=NEW, guild_name="Other"))
        await asyncio.gather(a, b)
        self.assertEqual((peak, sorted(order)), (1, ["Alice", "Bob"]))        # never two scouts at once


class Commands(unittest.IsolatedAsyncioTestCase):
    def test_the_commands_are_registered_in_every_allowed_server(self):
        client = ScoutBot(CFG, [])
        for gid in (HOME, NEW):
            names = sorted(c.name for c in client.tree.get_commands(guild=discord.Object(id=gid)))
            self.assertEqual(names, ["scout", "scout-alt-remove", "scout-status", "scout-stop", "teams"], gid)

    async def test_every_server_is_synced_and_one_that_fails_does_not_stop_the_others(self):
        client = ScoutBot(CFG, [])
        calls = []

        async def sync(guild=None):
            calls.append(guild.id)
            if guild.id == HOME:
                raise discord.HTTPException(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")
            return [1, 2, 3, 4, 5]
        client.tree.sync = sync
        with self.assertLogs("scout.bot", level="INFO") as cm:
            await client.setup_hook()
        self.assertEqual(sorted(calls), [HOME, NEW])
        self.assertTrue(any(f"synced 5 command(s) for guild {NEW}" in m for m in cm.output))
        self.assertTrue(any("could not sync" in m for m in cm.output))
        self.assertFalse(any("TOKEN-SECRET" in m for m in cm.output))

    async def test_a_command_from_a_server_that_is_not_listed_is_refused(self):
        client = ScoutBot(CFG, [])
        replies = []
        interaction = SimpleNamespace(guild_id=999, guild=SimpleNamespace(name="Stranger Server"))
        with patch.object(bot.InteractionResponder, "reject", new=AsyncMock(side_effect=lambda t: replies.append(t))):
            self.assertTrue(await client._wrong_server(interaction))
            self.assertFalse(await client._wrong_server(SimpleNamespace(guild_id=NEW)))
        self.assertEqual(replies, ["This bot is not enabled in this server."])
        self.assertEqual(guild_label(interaction), "Stranger Server")


if __name__ == "__main__":
    unittest.main()
