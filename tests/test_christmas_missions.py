from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from bot.services.seasonal import SeasonalError, SeasonalStore
from bot.services.seasonal_missions import SeasonalMissions
from bot.services.seasonal_trees import GLOBAL, SeasonalTrees


class MissionsTest(unittest.TestCase):
    event = "test"
    member = "member-a"
    now = datetime(2026,12,16,2,59,tzinfo=timezone.utc)

    def setUp(self):
        sandbox = TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.store = SeasonalStore(Path(sandbox.name)/"mission.sqlite3")
        self.store.initialize()
        self.trees=SeasonalTrees(self.store)
        self.trees.initialize()
        self.store.seed(self.event,"2026-12-15","2026-12-25",
                        [("bola","Bola","comum","🔵",20,None)],state="scheduled")
        self.missions=SeasonalMissions(self.store)

    def test_replay_and_race_between_surfaces_credits_once(self):
        self.store.daily(self.event,self.member,self.now)
        with ThreadPoolExecutor(max_workers=8) as pool:
            claims=list(pool.map(lambda _:self.missions.claim(self.event,self.member,"presente",now=self.now),range(8)))
        self.assertEqual(sum(c["awarded"] for c in claims),10)
        self.assertEqual(self.store.profile(self.event,self.member,self.now)["balance"],110)
        self.assertEqual(sum(not c["already_claimed"] for c in claims),1)
        with self.store.transaction(write=False) as c:
            self.assertEqual(c.execute("SELECT delta,request FROM seasonal_ledger WHERE source='mission:presente'").fetchall()[0][:],(10,"2026-12-15"))

    def test_personal_placement_not_repeated_and_does_not_count_for_other_user(self):
        self.store.daily(self.event,self.member,self.now)
        self.trees.change(self.event,self.member,GLOBAL,"place",0,row=0,col=0,sku="bola",now=self.now)
        with self.assertRaisesRegex(SeasonalError,"mission_incomplete"):
            self.missions.claim(self.event,self.member,"decorar",now=self.now)
        self.trees.change(self.event,self.member,GLOBAL,"remove",1,row=0,col=0,now=self.now)
        self.trees.change(self.event,self.member,self.member,"paint",0,zone="topo",color="rosa",now=self.now)
        with self.assertRaisesRegex(SeasonalError,"mission_incomplete"):
            self.missions.claim(self.event,self.member,"decorar",now=self.now)
        self.trees.change(self.event,self.member,self.member,"place",1,row=0,col=0,sku="bola",now=self.now)
        with self.assertRaisesRegex(SeasonalError,"mission_incomplete"):
            self.missions.claim(self.event,"member-b","decorar",now=self.now)
        r=self.missions.claim(self.event,self.member,"decorar","2026-12-15",self.now)
        self.assertEqual(r["awarded"],30)
        self.trees.change(self.event,self.member,self.member,"remove",2,row=0,col=0,now=self.now)
        self.trees.change(self.event,self.member,self.member,"place",3,row=0,col=0,sku="bola",now=self.now)
        self.assertEqual(self.missions.claim(self.event,self.member,"decorar",now=self.now)["awarded"],0)
        with self.store.transaction(write=False) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM seasonal_ledger WHERE source='activity:decorate'").fetchone()[0],1)

    def test_brasilia_midnight_reset_and_nonactive_denial(self):
        self.store.daily(self.event,self.member,self.now)
        self.missions.claim(self.event,self.member,"presente",now=self.now)
        tomorrow=self.now+timedelta(minutes=2)
        with self.assertRaisesRegex(SeasonalError,"mission_day_changed"):
            self.missions.claim(self.event,self.member,"presente","2026-12-15",tomorrow)
        r=self.missions.status(self.event,self.member,tomorrow)
        self.assertEqual(r["day"],"2026-12-16")
        self.assertTrue(all(not m["complete"] and not m["claimed"] for m in r["missions"]))
        with self.assertRaisesRegex(SeasonalError,"event_not_active"):
            self.missions.claim(self.event,self.member,"presente",now=self.now+timedelta(days=20))
        with self.assertRaisesRegex(SeasonalError,"invalid_mission"):
            self.missions.claim(self.event,self.member,{"award":9000},now=self.now)
