import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from bot.services.christmas import CHRISTMAS, setup_christmas_store
from bot.services.seasonal import SeasonalError
from bot.services.seasonal_secret_santa import SeasonalSecretSanta


def moment(day, hour=6):
    return datetime(2026, 12, day, hour, tzinfo=timezone.utc)


class SecretSantaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = setup_christmas_store(SimpleNamespace(
            seasonal_database_path=Path(tmp.name) / "santa.sqlite",
            christmas_start="2026-12-15", christmas_end="2027-01-06",
        ))
        self.santa = SeasonalSecretSanta(self.store)
        self.santa.initialize()
        self.santa.initialize()
        self.santa.configure(CHRISTMAS, "staff", "2026-12-19", "2026-12-25", moment(15))

    def add(self, items):
        with self.store.transaction() as c:
            for member, sku in items:
                self.store._add_item(c, CHRISTMAS, member, sku)

    def qty(self, member, sku):
        with self.store.transaction(write=False) as c:
            row = c.execute("SELECT quantity FROM seasonal_inventory WHERE event=? AND member=? AND sku=?",
                            (CHRISTMAS, member, sku)).fetchone()
            return row[0] if row else 0

    def enroll(self, *members):
        for member in members:
            self.santa.enroll(CHRISTMAS, member, True, moment(16))

    def test_draw_is_bijective_and_private(self):
        members = ["1", "2", "3", "4", "5"]
        self.enroll(*members)
        self.assertEqual(self.santa.advance(CHRISTMAS, moment(19, 2)), "enrolling")  # still Dec 18 in Brasília
        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(list(pool.map(lambda _:self.santa.advance(CHRISTMAS, moment(19)), range(3))), ["drawn"]*3)
        targets = []
        for a in members:
            p = self.santa.status(CHRISTMAS, a, moment(19))
            self.assertNotEqual(p["recipient"], a)
            self.assertNotIn("received", p)
            self.assertNotIn("giver", p)
            targets.append(p["recipient"])
        self.assertEqual(sorted(targets), members)
        self.assertNotIn("recipient", self.santa.status(CHRISTMAS, "outsider", moment(20)))

    def test_reservation_and_delivery_only_once(self):
        self.enroll("1", "2", "3")
        self.add([("1", "bola")])
        self.santa.advance(CHRISTMAS, moment(19))
        target = self.santa.status(CHRISTMAS, "1", moment(19))["recipient"]
        def reserve(_):
            return self.santa.reserve(CHRISTMAS, "1", "bola", "neve", "request-001", moment(20))["already_reserved"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(reserve, range(2))), [False, True])
        self.assertEqual(self.qty("1","bola"), 0)
        self.assertEqual(self.qty(target,"bola"), 0)
        self.assertNotIn("received", self.santa.status(CHRISTMAS, target, moment(25, 2)))
        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(list(pool.map(lambda _: self.santa.advance(CHRISTMAS, moment(25)), range(3))), ["complete"]*3)
        self.assertEqual(self.qty(target,"bola"), 1)
        self.assertEqual(self.santa.status(CHRISTMAS, target, moment(25))["received"]["giver"], "1")

    def test_cancel_refunds_and_hides_partners(self):
        self.enroll("1", "2", "3")
        self.add([("1", "bola")])
        self.santa.advance(CHRISTMAS, moment(19))
        self.santa.reserve(CHRISTMAS, "1", "bola", None, "request-001", moment(20))
        self.assertTrue(self.santa.cancel(CHRISTMAS, "staff", moment(20)))
        self.assertFalse(self.santa.cancel(CHRISTMAS, "staff", moment(20)))
        self.assertEqual(self.qty("1","bola"), 1)
        self.assertNotIn("recipient", self.santa.status(CHRISTMAS, "1", moment(20)))
        self.assertEqual(self.santa.advance(CHRISTMAS, moment(25)), "cancelled")

    def test_withdraw_before_draw_and_calendar_cannot_move_after_opt_in(self):
        self.enroll("1", "2")
        with self.assertRaisesRegex(SeasonalError, "santa_calendar_locked"):
            self.santa.configure(CHRISTMAS, "staff", "2026-12-20", "2026-12-25", moment(16))
        self.santa.enroll(CHRISTMAS, "2", False, moment(18))
        self.assertEqual(self.santa.advance(CHRISTMAS, moment(19)), "cancelled")
        with self.assertRaisesRegex(SeasonalError, "santa_enrollment_closed"):
            self.santa.enroll(CHRISTMAS, "1", False, moment(19))
