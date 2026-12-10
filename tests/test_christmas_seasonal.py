from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase

from bot.services.christmas import CATALOG, CHRISTMAS
from bot.services.seasonal import SeasonalStore, SeasonalError

UTC = timezone.utc
DAY = datetime(2026, 12, 20, 12, tzinfo=UTC)
MEMBER = "123456789012345678"
OTHER = "123456789012345679"


class ChristmasSeasonalTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "seasonal.sqlite3"
        self.store = SeasonalStore(self.db)
        self.store.initialize()
        self.store.seed(CHRISTMAS, "2026-12-15", "2027-01-06", CATALOG, state="scheduled")

    def test_duplicate_daily_across_sessions(self):
        def daily(_):
            return SeasonalStore(self.db).daily(CHRISTMAS, MEMBER, DAY)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(daily, range(16)))
        self.assertEqual(sum(not r["already_claimed"] for r in results), 1)
        self.assertEqual(len({r["item"]["sku"] for r in results}), 1)
        self.assertEqual(self.store.profile(CHRISTMAS, MEMBER, DAY)["balance"], 100)
        self.assertEqual(self.store.profile(CHRISTMAS, OTHER, DAY)["balance"], 0)

    def test_brasilia_midnight_and_christmas_bonus(self):
        before = datetime(2026, 12, 25, 2, 59, tzinfo=UTC)
        after = datetime(2026, 12, 25, 3, 0, tzinfo=UTC)
        self.assertFalse(self.store.daily(CHRISTMAS, MEMBER, before)["special"])
        gift = self.store.daily(CHRISTMAS, MEMBER, after)
        self.assertTrue(gift["special"])
        self.assertIn(gift["item"]["rarity"], ("épico", "lendário", "mítico"))
        self.assertEqual(gift["balance"], 350)

    def test_buy_retry_does_not_charge_twice(self):
        self.store.daily(CHRISTMAS, MEMBER, DAY)
        first = self.store.buy(CHRISTMAS, MEMBER, "neve", "request-1", DAY)
        retry = self.store.buy(CHRISTMAS, MEMBER, "neve", "request-1", DAY)
        self.assertFalse(first["already_purchased"])
        self.assertTrue(retry["already_purchased"])
        self.assertEqual(self.store.profile(CHRISTMAS, MEMBER, DAY)["balance"], 70)
        with self.assertRaisesRegex(SeasonalError, "request_conflict"):
            self.store.buy(CHRISTMAS, MEMBER, "laco", "request-1", DAY)

    def test_stock_and_money_rolled_back_on_failure(self):
        self.store.daily(CHRISTMAS, MEMBER, DAY)
        with sqlite3.connect(self.db) as c:
            c.execute("UPDATE seasonal_catalog SET stock=1 WHERE event=? AND sku='neve'", (CHRISTMAS,))
        with self.assertRaisesRegex(SeasonalError, "insufficient_flakes"):
            self.store.buy(CHRISTMAS, OTHER, "neve", "request-0", DAY)
        with ThreadPoolExecutor(max_workers=2) as pool:
            def buy(n):
                try:
                    return self.store.buy(CHRISTMAS, MEMBER, "neve", f"request-{n}", DAY)["paid"]
                except SeasonalError as exc:
                    return exc.code
            result = list(pool.map(buy, range(2)))
        self.assertCountEqual(result, [30, "out_of_stock"])
        self.assertEqual(self.store.profile(CHRISTMAS, MEMBER, DAY)["balance"], 70)

    def test_event_window_and_readable_after_end(self):
        before = datetime(2026, 12, 14, 12, tzinfo=UTC)
        after = datetime(2027, 1, 7, 12, tzinfo=UTC)
        with self.assertRaisesRegex(SeasonalError, "event_not_active"):
            self.store.daily(CHRISTMAS, MEMBER, before)
        self.store.daily(CHRISTMAS, MEMBER, DAY)
        with self.assertRaisesRegex(SeasonalError, "event_not_active"):
            self.store.buy(CHRISTMAS, MEMBER, "neve", "request-1", after)
        self.assertEqual(self.store.profile(CHRISTMAS, MEMBER, after)["state"], "settlement")
        self.assertTrue(self.store.profile(CHRISTMAS, MEMBER, after)["inventory"])


class ChristmasSiteApiTests(IsolatedAsyncioTestCase):
    async def test_http_and_discord_store_share_daily_claim(self):
        from unittest.mock import Mock, patch
        from bot.config import Settings
        from bot.services.site_api import SiteApiServer

        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "event.sqlite3"
            store = SeasonalStore(db)
            store.initialize()
            store.seed(CHRISTMAS, "2026-12-15", "2027-01-06", CATALOG, state="scheduled")
            guild = Mock()
            api = SiteApiServer(
                Settings("fake", site_api_key="test-only-token"),
                lambda: True,
                seasonal=store,
                seasonal_guild_provider=lambda: guild,
            )

            class Request:
                match_info = {"action": "daily"}
                parsed = False
                headers = {}

                async def json(self):
                    self.parsed = True
                    return {"discordUserId": MEMBER}

            request = Request()
            reply = await api._christmas(request)
            self.assertEqual(reply.status, 401)
            self.assertFalse(request.parsed)
            request.headers = {"Authorization": "Bearer test-only-token"}
            with patch.object(SeasonalStore, "_local_date", return_value="2026-12-20"):
                result = await api._christmas(request)
            self.assertEqual(result.status, 200)
            self.assertEqual(result.headers["Cache-Control"], "no-store")
            self.assertTrue(store.daily(CHRISTMAS, MEMBER, DAY)["already_claimed"])
            self.assertEqual(store.profile(CHRISTMAS, MEMBER, DAY)["balance"], 100)
            guild.get_member.assert_called_once_with(int(MEMBER))
