from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from bot.services.seasonal import SeasonalError, SeasonalStore
from bot.services.seasonal_trees import SeasonalTrees
from bot.services.seasonal_trades import SeasonalTrades


class TradesTest(unittest.TestCase):
    now=datetime(2026,12,20,17,tzinfo=timezone.utc)
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store=SeasonalStore(Path(folder.name)/"trades.sqlite")
        self.store.initialize()
        self.trees=SeasonalTrees(self.store)
        self.trees.initialize()
        self.trades=SeasonalTrades(self.store)
        self.trades.initialize()
        self.trades.initialize()
        self.store.seed("x","2026-12-15","2026-12-31",[
           ("bola","Bola","comum","🔵",30,None),("estrela","Estrela","raro","⭐",100,None)
        ],state="scheduled")
        with self.store.transaction() as c:
            self.store._add_item(c,"x","ana","bola")
            self.store._add_item(c,"x","beto","estrela")

    def qty(self,member,sku,qty):
        self.assertEqual(next((i["quantity"] for i in self.store.profile("x",member,self.now)["inventory"] if i["sku"]==sku),0),qty)

    def offer(self,person="beto",request="trade-example"):
        return self.trades.propose("x","ana",person,"bola","estrela",request,self.now)

    def test_atomic_exchange_recipient_only_racing_acknowledgements(self):
        offered=self.offer()
        self.qty("ana","bola",1)
        self.assertEqual(self.offer()["id"],offered["id"])
        self.assertFalse(self.trades.view("x","eve",self.now)["incoming"])
        for non_recipient in ("eve","ana"):
            with self.assertRaisesRegex(SeasonalError,"trade_not_found"):
                self.trades.decide("x",non_recipient,offered["id"],"accept",self.now)
        with ThreadPoolExecutor(max_workers=8) as pool:
            all_receipts=list(pool.map(lambda _:self.trades.decide("x","beto",offered["id"],"accept",self.now),range(8)))
        self.assertTrue(all(r["state"]=="accepted" for r in all_receipts))
        self.qty("ana","bola",0); self.qty("ana","estrela",1)
        self.qty("beto","bola",1); self.qty("beto","estrela",0)
        self.assertEqual(self.store.profile("x","ana",self.now)["balance"],0)

    def test_unavailable_recipient_item_rolls_back_sender_then_can_retry(self):
        oid=self.offer()["id"]
        self.trees.change("x","beto","beto","place",0,row=0,col=0,sku="estrela",now=self.now)
        with self.assertRaisesRegex(SeasonalError,"trade_item_unavailable"):
            self.trades.decide("x","beto",oid,"accept",self.now)
        self.qty("ana","bola",1); self.qty("beto","estrela",1)
        self.assertEqual(self.trades.view("x","ana",self.now)["outgoing"][0]["state"],"pending")
        self.trees.change("x","beto","beto","remove",1,row=0,col=0,now=self.now)
        self.assertEqual(self.trades.decide("x","beto",oid,"accept",self.now)["state"],"accepted")

    def test_expiry_cancellation_scope_duplicate_and_request_conflict(self):
        row=self.offer()
        oid=row["id"]
        with self.assertRaisesRegex(SeasonalError,"trade_request_conflict"):
            self.offer("other")
        with self.assertRaisesRegex(SeasonalError,"trade_already_proposed"):
            self.offer(request="trade-duplicate")
        with self.assertRaisesRegex(SeasonalError,"trade_not_found"):
            self.trades.decide("x","beto",oid,"cancel",self.now)
        self.assertEqual(self.trades.decide("x","ana",oid,"cancel",self.now)["state"],"cancelled")
        fresh=self.offer(request="trade-fresh")["id"]
        tomorrow=self.now+timedelta(hours=24)
        self.assertEqual(self.trades.view("x","beto",tomorrow)["incoming"][0]["state"],"expired")
        with self.assertRaisesRegex(SeasonalError,"trade_closed"):
            self.trades.decide("x","beto",fresh,"accept",tomorrow)
        self.qty("ana","bola",1); self.qty("beto","estrela",1)

    def test_offer_caps_and_same_item_or_self_never_move_inventory(self):
        with self.assertRaisesRegex(SeasonalError,"trade_self"):
            self.offer("ana")
        with self.assertRaisesRegex(SeasonalError,"invalid_trade"):
            self.trades.propose("x","ana","beto","bola","bola","same-item",self.now)
        for i in range(5):
            self.offer(f"friend-{i}",request=f"offer-number-{i}")
        with self.assertRaisesRegex(SeasonalError,"trade_open_limit"):
            self.offer("friend-new",request="offer-number-new")
        self.qty("ana","bola",1)

    def test_distinct_offers_race_for_same_inventory_unit(self):
        with self.store.transaction() as c:
            self.store._add_item(c,"x","carla","estrela")
        offers=[self.offer(),self.offer("carla","trade-second")]
        with self.assertRaisesRegex(SeasonalError,"trade_not_found"):
            self.trades.sender_for_accept("x","eve",offers[0]["id"])
        self.assertEqual(self.trades.sender_for_accept("x","beto",offers[0]["id"]),"ana")
        def accept(r):
            try:
                return self.trades.decide("x",r["recipient"],r["id"],"accept",self.now)["state"]
            except SeasonalError as exc:
                return exc.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(accept,offers),["accepted","trade_item_unavailable"])
        self.qty("ana","bola",0); self.qty("ana","estrela",1)
