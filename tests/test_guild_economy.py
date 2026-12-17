import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bot.config import Settings
from bot.services.economy_service import EconomyService


GUILD_A = 123456789012345678
GUILD_B = 223456789012345678
USER = 543216789012345678
RECIPIENT = 643216789012345678


class GuildEconomyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.settings = Settings(
            "test-token", levels_database_path=str(root / "economy.sqlite3"),
            economy_write_gate_state_path=str(root / "gate.json"),
        )
        self.legacy = EconomyService(self.settings)
        self.legacy.add_balance(USER, 123)
        self.a = EconomyService.for_guild(self.settings, GUILD_A)
        self.b = EconomyService.for_guild(self.settings, GUILD_B)

    def test_balances_claims_and_transfers_are_independent(self):
        self.assertEqual(self.a.get_profile(USER).balance, 0)
        self.assertEqual(self.b.get_profile(USER).balance, 0)
        first = self.a.claim_daily(USER)
        self.assertIsNone(first.remaining_seconds)
        self.assertIsNotNone(self.a.claim_daily(USER).remaining_seconds)
        self.a.transfer(USER, RECIPIENT, 100)
        self.assertEqual(self.a.get_profile(USER).balance, first.amount - 100)
        self.assertEqual(self.a.get_profile(RECIPIENT).balance, 100)
        self.assertEqual(self.b.get_profile(USER).balance, 0)
        self.assertEqual(self.b.get_profile(RECIPIENT).balance, 0)
        self.assertIsNone(self.b.claim_daily(USER).remaining_seconds)
        self.assertEqual(self.legacy.get_profile(USER).balance, 123)

    def test_settings_and_reopen_stay_local(self):
        self.legacy.set_setting("modes", "old")
        self.a.set_setting("modes", "only-a")
        self.b.set_setting("modes", "only-b")
        self.a.set_setting("modes", "changed")
        self.assertEqual(self.legacy.get_setting("modes"), "old")
        self.assertEqual(self.b.get_setting("modes"), "only-b")
        self.assertEqual(EconomyService.for_guild(self.settings, GUILD_A).get_setting("modes"), "changed")

    def test_missing_and_invalid_guild_never_open_legacy(self):
        for invalid in (None, 0, -1, True, "MSN Afterlife", str(GUILD_A), 2**64):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                EconomyService.for_guild(self.settings, invalid)

    def test_concurrent_daily_has_one_credit(self):
        barrier = threading.Barrier(2)

        def claim(service):
            barrier.wait(timeout=5)
            return service.claim_daily(USER)

        other_worker = EconomyService.for_guild(self.settings, GUILD_A)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(claim, service) for service in (self.a, other_worker)]
            claims = [f.result(timeout=8) for f in futures]
        credits = [claim for claim in claims if claim.remaining_seconds is None]
        self.assertEqual(len(credits), 1)
        self.assertEqual(self.a.get_profile(USER).balance, credits[0].amount)
        self.assertEqual(self.b.get_profile(USER).balance, 0)
