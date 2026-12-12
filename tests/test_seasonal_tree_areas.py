from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from PIL import Image, ImageChops

from bot.services.christmas import CHRISTMAS, setup_christmas_store
from bot.services.seasonal import SeasonalError
from bot.services.seasonal_mural import ChristmasMural
from bot.services.seasonal_tree_image import render_tree
from bot.services.seasonal_trees import GLOBAL, SeasonalTrees

A = "123456789012345678"
B = "123456789012345679"
NOW = datetime(2026, 12, 19, 18, tzinfo=timezone.utc)
AFTER = datetime(2027, 1, 7, 18, tzinfo=timezone.utc)


class TreeAreaTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = setup_christmas_store(SimpleNamespace(
            seasonal_database_path=Path(tmp.name)/"natal.sqlite3",
            christmas_start="2026-12-15", christmas_end="2027-01-06"))
        self.trees = SeasonalTrees(self.store)
        for member in (A,B):
            with self.store.transaction() as c:
                for sku, qty in (("estrela",1),("neve",2),("luz",20)):
                    c.execute("INSERT INTO seasonal_inventory VALUES(?,?,?,?)",
                              (CHRISTMAS,member,sku,qty))

    def put(self, owner, member, revision, row, col, sku="luz"):
        return self.trees.change(CHRISTMAS,member,owner,"place",revision,row=row,col=col,sku=sku,now=NOW)

    def test_compatibility_empty_crown_and_shared_renderer(self):
        before = self.trees.read(CHRISTMAS,A,A,NOW)
        self.assertEqual(sum(len(x["points"]) for x in before["areas"]),12)
        self.assertFalse(before["scene"])
        old = self.put(A,A,0,0,0,"neve")
        baseline = render_tree(old)
        with_star = self.put(A,A,1,103,0,"estrela")
        x = Image.open(baseline).convert("RGB")
        y = Image.open(render_tree(with_star)).convert("RGB")
        self.assertNotEqual(x.getpixel((480,184)),y.getpixel((480,184)))
        self.assertEqual(y.getpixel((480,184)),(255,201,77))
        self.assertEqual(ImageChops.difference(x,y).getbbox()[1],145)
        self.assertEqual(with_star["placements"],old["placements"])
        self.assertEqual(with_star["scene"][0]["sku"],"estrela")
        gone = self.trees.change(CHRISTMAS,A,A,"remove",2,row=103,col=0,now=NOW)
        self.assertEqual(render_tree(gone).getvalue(),baseline.getvalue())
        other = self.trees.read(CHRISTMAS,B,A,AFTER)
        self.assertFalse(other["placements"][0]["mine"])
        self.assertEqual(other["height"],12)

    def test_owner_footer_uses_avatar_and_does_not_mark_collective_tree(self):
        face=BytesIO()
        Image.new("RGB",(128,128),(90,18,214)).save(face,"PNG")
        personal=self.trees.read(CHRISTMAS,A,A,NOW)
        parsed=Image.open(render_tree(personal,owner_name="Nick de teste",owner_avatar=face.getvalue()))
        self.assertEqual(parsed.getpixel((87,890)),(90,18,214))
        fallback=render_tree(personal,owner_name="Nick de teste",owner_avatar=b"broken")
        self.assertNotEqual(fallback.getvalue(),render_tree(personal,owner_name="Outro nick").getvalue())
        collective=self.trees.read(CHRISTMAS,A,GLOBAL,NOW)
        blank=render_tree(collective).getvalue()
        self.assertEqual(blank,render_tree(collective,owner_name="Outro nick",owner_avatar=face.getvalue()).getvalue())
        self.assertLess(len(fallback.getbuffer()),500_000)

    def test_personal_name_is_optional_owned_and_available_after_close(self):
        before=self.trees.read(CHRISTMAS,A,A,NOW)
        self.assertIsNone(before["name"])
        change=lambda member,owner,name,revision,day=NOW: self.trees.change(
            CHRISTMAS,member,owner,"rename",revision,name=name,now=day)
        for bad in ("@everyone","https://example.invalid"," ","&"*32,"neve\nvitória","x"*33,23):
            with self.assertRaisesRegex(SeasonalError,"invalid_tree_name"):
                change(A,A,bad,0)
        with self.assertRaisesRegex(SeasonalError,"invalid_tree_name"):
            change(A,GLOBAL,"Mais neve",0)
        with self.assertRaisesRegex(SeasonalError,"not_tree_owner"):
            change(B,A,"Mais neve",0)
        after=change(A,A,"  Inverno Mágico!  ",0)
        self.assertEqual(after["name"],"Inverno Mágico!")
        self.assertEqual(after["revision"],1)
        self.assertNotEqual(render_tree(before).getvalue(),render_tree(after).getvalue())
        self.assertEqual(self.trees.read(CHRISTMAS,B,A,AFTER)["name"],"Inverno Mágico!")
        with self.assertRaisesRegex(SeasonalError,"event_not_active"):
            change(A,A,"Neve",1,AFTER)

    def test_global_extras_share_limits_inventory_ownership_and_revision(self):
        value = self.put(A,A,0,100,0,"estrela")
        with self.assertRaisesRegex(SeasonalError,"ornament_unavailable"):
            self.put(GLOBAL,A,0,103,0,"estrela")
        glob = self.put(GLOBAL,A,0,102,0)
        self.assertEqual(sum(len(x["points"]) for x in glob["areas"]),21)
        self.assertEqual(glob["scene"][0]["row"],102)
        self.assertFalse(self.trees.read(CHRISTMAS,B,GLOBAL,NOW)["scene"][0]["mine"])
        with self.assertRaisesRegex(SeasonalError,"tree_changed"):
            self.put(GLOBAL,B,0,101,0)
        with self.assertRaisesRegex(SeasonalError,"slot_occupied"):
            self.put(GLOBAL,B,1,102,0)
        with self.assertRaisesRegex(SeasonalError,"decoration_not_owned"):
            self.trees.change(CHRISTMAS,B,GLOBAL,"remove",1,row=102,col=0,now=NOW)
        with self.assertRaisesRegex(SeasonalError,"invalid_tree_position"):
            self.put(GLOBAL,B,1,103,1)
        self.put(GLOBAL,A,1,101,2)
        self.put(GLOBAL,A,2,100,8)
        for i in range(9):
            self.put(GLOBAL,A,3+i,4,i)
        with self.assertRaisesRegex(SeasonalError,"global_tree_limit"):
            self.put(GLOBAL,A,12,102,7)
        with self.assertRaisesRegex(SeasonalError,"event_not_active"):
            self.trees.change(CHRISTMAS,A,GLOBAL,"remove",12,row=102,col=0,now=AFTER)
        archived=self.trees.read(CHRISTMAS,A,GLOBAL,AFTER)
        self.assertEqual(len(archived["scene"]),3)
        self.assertTrue(all("member" not in row for row in archived["scene"]))
        mural=ChristmasMural(None,self.store,CHRISTMAS,"https://msnafterlife.online/natal/")
        self.assertIn("12/921",mural._embed(archived).description)
