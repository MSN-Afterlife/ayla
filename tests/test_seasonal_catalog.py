import base64
from datetime import datetime,timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image
from bot.services.christmas import CHRISTMAS, setup_christmas_store
from bot.services.seasonal import SeasonalError
from bot.services.seasonal_admin import SeasonalAdmin
from bot.services.seasonal_trees import SeasonalTrees, GLOBAL
from bot.services.seasonal_tree_image import render_tree

class ManualShop(unittest.TestCase):
    def setUp(self):
        scratch=TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        from types import SimpleNamespace
        self.store=setup_christmas_store(SimpleNamespace(seasonal_database_path=Path(scratch.name)/"test.sqlite",
                                         christmas_start="2026-12-15",christmas_end="2027-01-06"))
        self.admin=SeasonalAdmin(self.store)
        self.start=datetime(2026,12,14,20,tzinfo=timezone.utc)
        self.active=datetime(2026,12,16,20,tzinfo=timezone.utc)
        self.data=dict(sku="miku-no-ceu",name="Miku no céu",description="Brilha no céu",
                       rarity="raro",price=15,stock=2,areas=["sky"],glyph="✨")
    def action(self, action, data, rev=None):
        if rev is None: rev=self.admin.decoration_overview(CHRISTMAS,self.start)["revision"]
        return self.admin.apply(CHRISTMAS,"987654321012345678",action,rev,data,self.start)
    def items(self):
        return self.store.shop(CHRISTMAS,self.active)["items"]
    def publish(self, value=True):
        return self.action("decoration-publish",{"sku":self.data["sku"],"published":value})
    def buy(self, sku=None, req="request-one"):
        return self.store.buy(CHRISTMAS,"player",sku or self.data["sku"],req,self.active)
    def test_manual_publication_and_inventory_survive_unpublish(self):
        self.assertEqual(self.items(),[])
        self.store.daily(CHRISTMAS,"player",self.active)
        with self.assertRaisesRegex(SeasonalError,"item_not_found"): self.buy("neve")
        self.action("decoration-save",self.data)
        self.assertEqual(self.items(),[])
        with self.assertRaisesRegex(SeasonalError,"item_not_found"): self.buy()
        self.publish()
        self.assertEqual([self.data["sku"]],[i["sku"] for i in self.items()])
        with self.assertRaisesRegex(SeasonalError,"event_not_active"):
            self.store.buy(CHRISTMAS,"player",self.data["sku"],"request-early",self.start)
        self.assertEqual(15,self.buy()["paid"])
        self.publish(False)
        self.assertEqual([],self.items())
        self.assertTrue(self.buy()["already_purchased"])
        with self.assertRaisesRegex(SeasonalError,"item_not_found"): self.buy(req="request-two")
        self.assertIn(self.data["sku"],[i["sku"] for i in self.store.profile(CHRISTMAS,"player",self.active)["inventory"]])
        self.assertIn(self.data["sku"],[i["sku"] for i in self.store.shop(CHRISTMAS,self.active)["tradeItems"]])
    def test_upload_scope_area_rule_and_visible_existing_ornament(self):
        image=BytesIO()
        Image.new("RGBA",(320,200),"purple").save(image,"PNG")
        with self.assertRaisesRegex(SeasonalError,"invalid_image"):
            self.action("decoration-save",self.data|{"image":base64.b64encode(b"<svg/>").decode()})
        self.action("decoration-save",self.data|{"image":base64.b64encode(image.getvalue()).decode()})
        self.publish()
        self.store.daily(CHRISTMAS,"player",self.active)
        self.buy()
        tree=SeasonalTrees(self.store)
        with self.assertRaisesRegex(SeasonalError,"ornament_wrong_area"):
            tree.change(CHRISTMAS,"player","player","place",0,row=0,col=0,sku=self.data["sku"],now=self.active)
        self.action("tree-area",{"scope":"global","area":"sky","enabled":False})
        with self.assertRaisesRegex(SeasonalError,"tree_area_disabled"):
            tree.change(CHRISTMAS,"player",GLOBAL,"place",0,row=102,col=0,sku=self.data["sku"],now=self.active)
        placed=tree.change(CHRISTMAS,"player","player","place",0,row=102,col=0,sku=self.data["sku"],now=self.active)
        self.assertFalse(SeasonalTrees(self.store).read(CHRISTMAS,"player",GLOBAL,self.active)["areaSettings"]["sky"])
        self.assertIn(self.data["sku"],placed["assets"])
        artwork=render_tree(placed)
        self.assertEqual(Image.open(artwork).size,(960,960))
        self.action("tree-area",{"scope":"personal","area":"sky","enabled":False})
        self.assertEqual(len(tree.read(CHRISTMAS,"player","player",self.active)["scene"]),1)
        removed=tree.change(CHRISTMAS,"player","player","remove",1,row=102,col=0,now=self.active)
        self.assertEqual(removed["scene"],[])
    def test_conflicts_audited_and_stock_does_not_regress(self):
        self.action("decoration-save",self.data)
        self.publish()
        with self.assertRaisesRegex(SeasonalError,"settings_changed"):
            self.action("decoration-save",self.data,rev=0)
        self.store.daily(CHRISTMAS,"player",self.active)
        self.buy()
        with self.assertRaisesRegex(SeasonalError,"catalog_stock_changed"):
            self.action("decoration-save",self.data|{"expectedStock":2})
        self.action("decoration-save",self.data|{"expectedStock":1,"stock":5})
        self.assertEqual(self.items()[0]["stock"],5)
        trail=self.admin.overview(CHRISTMAS,self.start)["audit"]
        self.assertEqual(len(trail),3)
        self.assertNotIn("image",trail[0]["body"])
