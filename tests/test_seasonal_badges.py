from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from bot.services.christmas import CATALOG, CHRISTMAS, setup_christmas_store
from bot.services.seasonal_trees import GLOBAL, SeasonalTrees

A = "123456789012345678"
B = "123456789012345679"
DAY = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
AFTER = datetime(2027, 1, 7, 12, tzinfo=timezone.utc)


class SeasonalBadgeTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = setup_christmas_store(SimpleNamespace(
            seasonal_database_path=Path(tmp.name) / "test.sqlite3",
            christmas_start="2026-12-15", christmas_end="2027-01-06"))
        self.trees = SeasonalTrees(self.store)

    def badges(self, member, at=DAY, event=CHRISTMAS):
        return [badge["id"] for badge in self.store.profile(event, member, at)["badges"]]

    def test_private_read_only_achievements_survive_removal_and_close(self):
        self.assertEqual(self.badges(A), [])
        original = self.store.daily(CHRISTMAS, A, DAY)
        self.store.daily(CHRISTMAS, A, DAY)
        self.assertEqual(self.badges(A), ["first-present"])
        sku = original["item"]["sku"]
        self.trees.change(CHRISTMAS, A, GLOBAL, "place", 0, row=0, col=0, sku=sku, now=DAY)
        self.assertEqual(self.badges(A), ["first-present"])
        self.trees.change(CHRISTMAS, A, GLOBAL, "remove", 1, row=0, col=0, now=DAY)
        self.trees.change(CHRISTMAS, A, A, "place", 0, row=0, col=0, sku=sku, now=DAY)
        self.trees.change(CHRISTMAS, A, A, "remove", 1, row=0, col=0, now=DAY)
        self.assertEqual(self.badges(A, AFTER), ["first-present", "first-decoration"])
        self.assertEqual(self.badges(B, AFTER), [])
        self.assertEqual(self.store.profile(CHRISTMAS, A, AFTER)["balance"], original["coins"])
        self.assertEqual(self.trees.read(CHRISTMAS, A, A, AFTER)["placements"], [])
        self.store.seed("different-event", "2026-12-15", "2027-01-06", CATALOG, state="scheduled")
        self.assertEqual(self.badges(A, AFTER, "different-event"), [])
