from datetime import datetime,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from bot.services.christmas import CHRISTMAS,setup_christmas_store
from bot.services.seasonal_admin import SeasonalAdmin
from bot.services.seasonal_history import SeasonalHistory

DAY=datetime(2026,12,20,12,tzinfo=timezone.utc)
A="123456789012345678"
B="123456789012345679"

class SeasonalHistoryTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=setup_christmas_store(SimpleNamespace(seasonal_database_path=Path(tmp.name)/"event.sqlite3",
                                                      christmas_start="2026-12-15",christmas_end="2027-01-06"))
        admin=SeasonalAdmin(self.store)
        admin.apply(CHRISTMAS,"123456789012345678","decoration-save",0,
                    {"sku":"floco-teste","name":"Floco de teste","rarity":"comum","glyph":"❄️",
                     "price":30,"stock":None,"areas":["branch"]},DAY)
        admin.apply(CHRISTMAS,"123456789012345678","decoration-publish",1,
                    {"sku":"floco-teste","published":True},DAY)
        self.history=SeasonalHistory(self.store)

    def test_read_only_view_omits_private_details_and_zero_markers(self):
        self.store.daily(CHRISTMAS,A,DAY)
        self.store.daily(CHRISTMAS,B,DAY)
        self.store.buy(CHRISTMAS,A,"floco-teste","snow-test-sku",DAY)
        with self.store.transaction() as c:
            self.store._record(c,CHRISTMAS,A,"activity:decorate","never-surface",0,{"hidden":B})
            self.store._record(c,CHRISTMAS,A,"admin","never-surface",1,{"actor":B,"reason":"sensitive"})
            c.execute("UPDATE seasonal_wallet SET balance=balance+1 WHERE event=? AND member=?",(CHRISTMAS,A))
            c.execute("UPDATE seasonal_ledger SET recorded=?", ("2026-12-20T02:59:59+00:00",))
        result=self.history.read(CHRISTMAS,A,DAY)
        self.assertEqual(result,{"entries":[
            {"label":"Ajuste da moderação","amount":1,"day":"2026-12-19"},
            {"label":"Compra na loja","amount":-30,"day":"2026-12-19"},
            {"label":"Presente diário","amount":100,"day":"2026-12-19"},
        ],"balance":71})
        self.assertEqual(len(self.history.read(CHRISTMAS,B,DAY)["entries"]),1)

    def test_only_twenty_newest_entries_and_stays_readable_after_close(self):
        with self.store.transaction() as c:
            for seq in range(25):
                self.store._record(c,CHRISTMAS,A,"mission:presente",str(seq),seq+1,{})
        after=datetime(2027,1,7,12,tzinfo=timezone.utc)
        entries=self.history.read(CHRISTMAS,A,after)["entries"]
        self.assertEqual([row["amount"] for row in entries],list(range(25,5,-1)))
        self.assertEqual(self.history.read(CHRISTMAS,B,after),{"entries":[],"balance":0})
