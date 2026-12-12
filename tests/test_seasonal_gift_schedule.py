from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from bot.services.christmas import CHRISTMAS,setup_christmas_store
from bot.services.seasonal_admin import SeasonalAdmin
from bot.services.seasonal import SeasonalError
from bot.services.seasonal_gift_schedule import SeasonalGiftSchedule
from bot.services.seasonal_social import SeasonalSocial

SENDER="123456789012345678"
RECIPIENT="123456789012345679"
OTHER="123456789012345680"
UTC=timezone.utc
DAY=datetime(2026,12,20,12,tzinfo=UTC)
DUE=datetime(2026,12,21,3,tzinfo=UTC)

class ScheduledGiftTests(TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store=setup_christmas_store(SimpleNamespace(seasonal_database_path=Path(temp.name)/"season.sqlite3",
                                                         christmas_start="2026-12-15",christmas_end="2027-01-06"))
        admin=SeasonalAdmin(self.store)
        admin.apply(CHRISTMAS,"123456789012345678","decoration-save",0,
                    {"sku":"floco-teste","name":"Floco de teste","rarity":"comum","glyph":"❄️",
                     "price":30,"stock":None,"areas":["branch"]},DAY)
        admin.apply(CHRISTMAS,"123456789012345678","decoration-publish",1,
                    {"sku":"floco-teste","published":True},DAY)
        self.gifts=SeasonalGiftSchedule(self.store)
        self.social=SeasonalSocial(self.store)
        self.store.daily(CHRISTMAS,SENDER,DAY)
        self.store.buy(CHRISTMAS,SENDER,"floco-teste","test-buy-snowflake",DAY)
        with self.store.transaction() as c:
            c.execute("UPDATE seasonal_inventory SET quantity=1 WHERE event=? AND member=? AND sku='floco-teste'",(CHRISTMAS,SENDER))

    def reserve(self,req="item-book-01",target=RECIPIENT,day="2026-12-21"):
        return self.gifts.reserve(CHRISTMAS,SENDER,target,"floco-teste",req,day,True,DAY)

    def qty(self,member):
        return next((r["quantity"] for r in self.store.profile(CHRISTMAS,member,DAY)["inventory"] if r["sku"]=="floco-teste"),0)

    def test_escrow_replay_and_one_atomic_private_delivery(self):
        self.assertEqual(self.reserve()["state"],"scheduled")
        self.assertTrue(self.reserve()["already_scheduled"])
        self.assertEqual((self.qty(SENDER),self.qty(RECIPIENT)),(0,0))
        self.assertEqual(self.gifts.outgoing(CHRISTMAS,RECIPIENT,DAY),[])
        self.assertEqual(self.gifts.due(CHRISTMAS,DAY),[])
        self.assertFalse(self.gifts.settle(CHRISTMAS,SENDER,"item-book-01",eligible=True,now=DAY))
        before=datetime(2026,12,21,2,59,tzinfo=UTC)
        self.assertEqual(self.gifts.due(CHRISTMAS,before),[])
        self.assertEqual(len(self.gifts.due(CHRISTMAS,DUE)),1)
        with ThreadPoolExecutor(max_workers=4) as p:
            settled=list(p.map(lambda _:self.gifts.settle(CHRISTMAS,SENDER,"item-book-01",eligible=True,now=DUE),range(8)))
        self.assertEqual(settled.count(True),1)
        self.assertEqual((self.qty(SENDER),self.qty(RECIPIENT)),(0,1))
        delivered=self.social.inbox(CHRISTMAS,RECIPIENT,DUE)["gifts"]
        self.assertEqual(len(delivered),1)
        self.assertIsNone(delivered[0]["sender"])
        with self.assertRaisesRegex(SeasonalError,"request_conflict"):
            self.social.gift(CHRISTMAS,SENDER,RECIPIENT,"floco-teste","item-book-01",True,DUE)

    def test_transient_discord_failure_keeps_reserved_item_until_retry(self):
        import asyncio
        from unittest.mock import AsyncMock
        import discord
        self.reserve()
        reply=SimpleNamespace(status=503,reason="test only")
        guild=SimpleNamespace(fetch_member=AsyncMock(side_effect=discord.HTTPException(reply,"transient")))
        self.assertEqual(asyncio.run(self.gifts.deliver_due(CHRISTMAS,guild,DUE)),0)
        self.assertEqual(self.gifts.outgoing(CHRISTMAS,SENDER,DUE)[0]["state"],"scheduled")
        self.assertEqual((self.qty(SENDER),self.qty(RECIPIENT)),(0,0))
        guild.fetch_member.side_effect=None
        guild.fetch_member.return_value=SimpleNamespace(bot=False)
        self.assertEqual(asyncio.run(self.gifts.deliver_due(CHRISTMAS,guild,DUE)),1)
        self.assertEqual(self.qty(RECIPIENT),1)

    def test_cancellation_owner_only_and_refund_for_departed_player(self):
        self.reserve()
        with self.assertRaisesRegex(SeasonalError,"gift_not_found"):
            self.gifts.cancel(CHRISTMAS,OTHER,"item-book-01",DAY)
        self.assertFalse(self.gifts.cancel(CHRISTMAS,SENDER,"item-book-01",DAY)["already_cancelled"])
        self.assertTrue(self.gifts.cancel(CHRISTMAS,SENDER,"item-book-01",DAY)["already_cancelled"])
        self.assertEqual((self.qty(SENDER),self.qty(RECIPIENT)),(1,0))
        self.reserve("item-book-02")
        self.assertTrue(self.gifts.settle(CHRISTMAS,SENDER,"item-book-02",eligible=False,now=DUE))
        self.assertFalse(self.gifts.settle(CHRISTMAS,SENDER,"item-book-02",eligible=True,now=DUE))
        self.assertEqual((self.qty(SENDER),self.qty(RECIPIENT)),(1,0))
        self.assertEqual(self.social.inbox(CHRISTMAS,RECIPIENT,DUE)["gifts"],[])

    def test_existing_and_reserved_gifts_share_daily_cap(self):
        with self.store.transaction() as c:
            c.execute("UPDATE seasonal_inventory SET quantity=8 WHERE member=? AND sku='floco-teste'",(SENDER,))
        for i in range(4):
            self.social.gift(CHRISTMAS,SENDER,RECIPIENT,"floco-teste",f"same-day-{i}",True,DAY)
        self.reserve()
        with self.assertRaisesRegex(SeasonalError,"gift_daily_limit"):
            self.reserve("item-book-02")
        with self.assertRaisesRegex(SeasonalError,"gift_daily_limit"):
            self.social.gift(CHRISTMAS,SENDER,RECIPIENT,"floco-teste","item-direct",True,DAY)
        self.assertEqual(self.qty(SENDER),3)

    def test_early_closed_refund_and_invalid_dates(self):
        for day in ("2026-12-20","2027-01-07","2026-1221","invalid"):
            with self.assertRaisesRegex(SeasonalError,"invalid_delivery_day"):
                self.reserve(day=day)
        self.reserve(day="2026-12-24")
        with self.store.transaction() as c:
            c.execute("UPDATE seasonal_event SET state='settlement' WHERE id=?",(CHRISTMAS,))
        self.assertTrue(self.gifts.due(CHRISTMAS,DAY)[0]["must_refund"])
        self.assertTrue(self.gifts.settle(CHRISTMAS,SENDER,"item-book-01",eligible=True,now=DAY))
        self.assertEqual((self.qty(SENDER),self.qty(RECIPIENT)),(1,0))
