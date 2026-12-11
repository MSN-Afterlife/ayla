import json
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
                Settings("fake", site_api_key="shared-other-endpoints", christmas_site_api_key="test-only-token"),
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
            request.headers = {"Authorization": "Bearer shared-other-endpoints"}
            self.assertEqual((await api._christmas(request)).status, 401)
            request.headers = {"Authorization": "Bearer test-only-token"}
            with patch.object(SeasonalStore, "_local_date", return_value="2026-12-20"):
                result = await api._christmas(request)
            self.assertEqual(result.status, 200)
            self.assertEqual(result.headers["Cache-Control"], "no-store")
            self.assertTrue(store.daily(CHRISTMAS, MEMBER, DAY)["already_claimed"])
            self.assertEqual(store.profile(CHRISTMAS, MEMBER, DAY)["balance"], 100)
            guild.get_member.assert_called_once_with(int(MEMBER))


class ChristmasTreesTests(TestCase):
    def setUp(self):
        from bot.services.seasonal_trees import SeasonalTrees
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = SeasonalStore(Path(temp.name) / "seasonal.sqlite3")
        self.store.initialize()
        self.store.seed(CHRISTMAS, "2026-12-15", "2027-01-06", CATALOG, state="scheduled")
        self.trees = SeasonalTrees(self.store)
        self.trees.initialize()
        self.trees.initialize()
        self.store.daily(CHRISTMAS, MEMBER, DAY)
        self.store.daily(CHRISTMAS, OTHER, DAY)
        self.store.buy(CHRISTMAS, MEMBER, "neve", "fixture-member", DAY)
        self.store.buy(CHRISTMAS, OTHER, "neve", "fixture-other", DAY)

    def test_personal_revision_paint_and_read_only_visitors(self):
        p = self.trees.change(CHRISTMAS, MEMBER, MEMBER, "paint", 0, zone="meio", color="azul", now=DAY)
        self.assertEqual(p["revision"], 1)
        self.assertEqual(p["colors"]["meio"], "azul")
        with self.assertRaisesRegex(SeasonalError, "not_tree_owner"):
            self.trees.change(CHRISTMAS, OTHER, MEMBER, "paint", 1, zone="meio", color="azul", now=DAY)
        with self.assertRaisesRegex(SeasonalError, "tree_changed"):
            self.trees.change(CHRISTMAS, MEMBER, MEMBER, "paint", 0, zone="meio", color="rosa", now=DAY)
        guest = self.trees.read(CHRISTMAS, OTHER, MEMBER, DAY)
        self.assertEqual(guest["colors"]["meio"], "azul")

    def test_global_slot_race_does_not_replace_existing_ornament(self):
        def place(member):
            try:
                self.trees.change(CHRISTMAS, member, "global", "place", 0, row=8, col=3, sku="neve", now=DAY)
                return member
            except SeasonalError as exc:
                return exc.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(place, (MEMBER, OTHER)))
        self.assertIn("tree_changed", results)
        winner = next(r for r in results if r != "tree_changed")
        loser = OTHER if winner == MEMBER else MEMBER
        p = self.trees.read(CHRISTMAS, loser, "global", DAY)
        self.assertEqual(len(p["placements"]), 1)
        self.assertFalse(p["placements"][0]["mine"])
        self.assertNotIn("member", p["placements"][0])
        with self.assertRaisesRegex(SeasonalError, "decoration_not_owned"):
            self.trees.change(CHRISTMAS, loser, "global", "remove", 1, row=8, col=3, now=DAY)

    def test_inventory_shared_across_the_two_trees(self):
        with sqlite3.connect(self.store.path) as c:
            c.execute("UPDATE seasonal_inventory SET quantity=1 WHERE member=? AND sku='neve'", (MEMBER,))
        self.trees.change(CHRISTMAS, MEMBER, MEMBER, "place", 0, row=1, col=1, sku="neve", now=DAY)
        with self.assertRaisesRegex(SeasonalError, "ornament_unavailable"):
            self.trees.change(CHRISTMAS, MEMBER, "global", "place", 0, row=1, col=1, sku="neve", now=DAY)
        self.trees.change(CHRISTMAS, MEMBER, MEMBER, "remove", 1, row=1, col=1, now=DAY)
        p = self.trees.change(CHRISTMAS, MEMBER, "global", "place", 0, row=1, col=1, sku="neve", now=DAY)
        self.assertTrue(p["placements"][0]["mine"])

    def test_renderer_returns_png(self):
        from bot.services.seasonal_tree_image import render_tree
        p = self.trees.read(CHRISTMAS, MEMBER, "global", DAY)
        self.assertEqual(render_tree(p).read(8), b"\x89PNG\r\n\x1a\n")


class ChristmasSocialTests(TestCase):
    def setUp(self):
        from bot.services.seasonal_social import SeasonalSocial
        from bot.services.seasonal_trees import SeasonalTrees
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = SeasonalStore(Path(temp.name) / "seasonal.sqlite3")
        self.store.initialize()
        self.store.seed(CHRISTMAS, "2026-12-15", "2027-01-06", CATALOG, state="scheduled")
        self.trees = SeasonalTrees(self.store)
        self.trees.initialize()
        self.social = SeasonalSocial(self.store)
        self.social.initialize()
        self.store.daily(CHRISTMAS, MEMBER, DAY)
        self.store.daily(CHRISTMAS, OTHER, DAY)
        self.store.buy(CHRISTMAS, MEMBER, "neve", "fixture-member", DAY)
        self.store.buy(CHRISTMAS, OTHER, "neve", "fixture-other", DAY)

    def test_anonymous_gift_has_audit_but_never_discloses_sender(self):
        first = self.social.gift(CHRISTMAS, MEMBER, OTHER, "neve", "send-once", True, DAY)
        second = self.social.gift(CHRISTMAS, MEMBER, OTHER, "neve", "send-once", True, DAY)
        self.assertFalse(first["already_sent"])
        self.assertTrue(second["already_sent"])
        inbox = self.social.inbox(CHRISTMAS, OTHER, DAY)
        self.assertEqual(len(inbox["gifts"]), 1)
        self.assertIsNone(inbox["gifts"][0]["sender"])
        with sqlite3.connect(self.store.path) as c:
            self.assertEqual(c.execute("SELECT sender FROM seasonal_gift").fetchone()[0], MEMBER)
        with self.assertRaisesRegex(SeasonalError,"request_conflict"):
            self.social.gift(CHRISTMAS, MEMBER, OTHER, "neve", "send-once", False, DAY)

    def test_no_gifting_equipped_items_or_double_voting(self):
        with sqlite3.connect(self.store.path) as c:
            c.execute("UPDATE seasonal_inventory SET quantity=1 WHERE member=? AND sku='neve'", (MEMBER,))
        self.trees.change(CHRISTMAS, MEMBER, MEMBER, "place", 0, row=1, col=1, sku="neve", now=DAY)
        with self.assertRaisesRegex(SeasonalError, "ornament_unavailable"):
            self.social.gift(CHRISTMAS, MEMBER, OTHER, "neve", "send-equipped", False, DAY)
        with self.assertRaisesRegex(SeasonalError, "self_vote"):
            self.social.vote(CHRISTMAS, MEMBER, MEMBER, DAY)
        self.assertTrue(self.social.vote(CHRISTMAS, OTHER, MEMBER, DAY)["counted"])
        self.assertFalse(self.social.vote(CHRISTMAS, OTHER, MEMBER, DAY)["counted"])
        p = self.social.ranking(CHRISTMAS, DAY)
        self.assertEqual(p["decorator"], [{"member": MEMBER,"score":1}])

    def test_repeated_gift_to_one_member_is_not_farmable(self):
        with sqlite3.connect(self.store.path) as c:
            c.execute("UPDATE seasonal_inventory SET quantity=8 WHERE member=? AND sku='neve'", (MEMBER,))
        for i in range(5):
            self.social.gift(CHRISTMAS, MEMBER, OTHER, "neve", f"gift-{i}-repeat", False, DAY)
        with self.assertRaisesRegex(SeasonalError,"gift_daily_limit"):
            self.social.gift(CHRISTMAS, MEMBER, OTHER, "neve", "gift-rate-limit", False, DAY)
        rows = self.social.ranking(CHRISTMAS, DAY)["spirit"]
        self.assertEqual(next(r["score"] for r in rows if r["member"]==MEMBER), 2)


class ChristmasAdminTests(TestCase):
    def setUp(self):
        from bot.services.seasonal_admin import SeasonalAdmin
        from bot.services.seasonal_trees import SeasonalTrees
        t=TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.store=SeasonalStore(Path(t.name)/"event.sqlite3")
        self.store.initialize()
        self.store.seed(CHRISTMAS,"2026-12-15","2027-01-06",CATALOG,state="scheduled")
        SeasonalTrees(self.store).initialize()
        self.admin=SeasonalAdmin(self.store)
        self.admin.initialize()

    def test_audit_revision_and_exact_money(self):
        change=self.admin.apply(CHRISTMAS,OTHER,"adjust",0,{"member":MEMBER,"delta":100,"reason":"Correção de teste"},DAY)
        self.assertEqual(change["revision"],1)
        with self.assertRaisesRegex(SeasonalError,"settings_changed"):
            self.admin.apply(CHRISTMAS,OTHER,"adjust",0,{"member":MEMBER,"delta":100,"reason":"Replay de teste"},DAY)
        with self.assertRaisesRegex(SeasonalError,"insufficient_flakes"):
            self.admin.apply(CHRISTMAS,OTHER,"adjust",1,{"member":MEMBER,"delta":-101,"reason":"Prêmio duplicado"},DAY)
        self.assertEqual(self.store.profile(CHRISTMAS,MEMBER,DAY)["balance"],100)
        got=self.admin.overview(CHRISTMAS,DAY)
        self.assertEqual(len(got["audit"]),1)
        self.assertEqual(got["audit"][0]["actor"],OTHER)

    def test_daily_rules_apply_only_to_new_claims_and_audit_configuration(self):
        from unittest.mock import patch
        original = self.store.daily(CHRISTMAS,MEMBER,DAY)
        weights = {"comum":1,"incomum":1,"raro":1,"épico":1,"lendário":1,"mítico":95}
        data = {"weights":weights,"dailyCoins":120,"christmasCoins":450}
        self.assertEqual(self.admin.apply(CHRISTMAS,OTHER,"daily-rules",0,data,DAY)["revision"],1)
        self.assertEqual(self.store.daily(CHRISTMAS,MEMBER,DAY)["item"],original["item"])
        self.assertEqual(self.store.profile(CHRISTMAS,MEMBER,DAY)["balance"],100)
        with patch("bot.services.seasonal.secrets.randbelow",return_value=5) as draw:
            gift = self.store.daily(CHRISTMAS,OTHER,DAY)
            draw.assert_called_once_with(100)
        self.assertEqual((gift["coins"],gift["item"]["rarity"]),(120,"mítico"))
        special=datetime(2026,12,25,12,tzinfo=UTC)
        with patch("bot.services.seasonal.secrets.randbelow",return_value=2) as draw:
            special_gift=self.store.daily(CHRISTMAS,OTHER,special)
            draw.assert_called_once_with(97)
        self.assertEqual((special_gift["coins"],special_gift["item"]["rarity"]),(450,"mítico"))
        view=self.admin.overview(CHRISTMAS,DAY)
        self.assertEqual(view["dailyRules"],data)
        self.assertEqual(view["audit"][0]["body"]["to"],data)
        with self.assertRaisesRegex(SeasonalError,"settings_changed"):
            self.admin.apply(CHRISTMAS,OTHER,"daily-rules",0,data,DAY)

    def test_daily_rules_reject_invalid_totals_boolean_and_lower_christmas_reward(self):
        valid = self.admin.overview(CHRISTMAS,DAY)["dailyRules"]
        for data in [
            {**valid, "weights":{**valid["weights"],"mítico":0}},
            {**valid, "weights":{**valid["weights"],"mítico":True}},
            {**valid, "christmasCoins":99},
            {**valid, "dailyCoins":10001},
        ]:
            with self.subTest(data=data), self.assertRaisesRegex(SeasonalError,"invalid_daily_rules"):
                self.admin.apply(CHRISTMAS,OTHER,"daily-rules",0,data,DAY)
        self.assertEqual(self.admin.overview(CHRISTMAS,DAY)["revision"],0)

    def test_catalog_patches_only_explicit_changes_with_audit(self):
        self.store.daily(CHRISTMAS,MEMBER,DAY)
        self.store.buy(CHRISTMAS,MEMBER,"neve","existing-purchase",DAY)
        before = self.store.profile(CHRISTMAS,MEMBER,DAY)
        old = next(i for i in self.admin.overview(CHRISTMAS,DAY)["catalog"] if i["sku"]=="neve")
        patch = {"sku":"neve", "name":"  Floco de estimação  ", "rarity":"épico", "glyph":"☄️"}
        self.assertEqual(self.admin.apply(CHRISTMAS,OTHER,"catalog",0,patch,DAY)["revision"],1)
        snapshot = self.admin.overview(CHRISTMAS,DAY)
        item = next(i for i in snapshot["catalog"] if i["sku"]=="neve")
        self.assertEqual((item["name"],item["rarity"],item["glyph"]),("Floco de estimação","épico","☄️"))
        self.assertEqual((item["price"],item["stock"]),(old["price"],old["stock"]))
        self.assertEqual(snapshot["audit"][0]["body"]["to"],{k:item[k] for k in ("name","rarity","glyph")})
        after = self.store.profile(CHRISTMAS,MEMBER,DAY)
        self.assertEqual(before["balance"],after["balance"])
        self.assertEqual(self.admin.apply(CHRISTMAS,OTHER,"catalog",1,patch,DAY)["revision"],1)

    def test_catalog_rejects_unsafe_values_and_stale_stock(self):
        for patch in [
            {"name":"@everyone"}, {"name":"Texto\u202e"}, {"glyph":"<@123>"},
            {"rarity":"nova"}, {"price":True}, {"stock":True}, {"invented":123},
        ]:
            with self.subTest(patch=patch), self.assertRaisesRegex(SeasonalError,"invalid_catalog_item"):
                self.admin.apply(CHRISTMAS,OTHER,"catalog",0,{"sku":"neve",**patch},DAY)
        self.admin.apply(CHRISTMAS,OTHER,"catalog",0,{"sku":"neve","stock":3},DAY)
        self.store.daily(CHRISTMAS,MEMBER,DAY)
        self.store.buy(CHRISTMAS,MEMBER,"neve","concurrent-stock-purchase",DAY)
        with self.assertRaisesRegex(SeasonalError,"catalog_stock_changed"):
            self.admin.apply(CHRISTMAS,OTHER,"catalog",1,{"sku":"neve","stock":10,"expected_stock":3},DAY)
        snapshot = self.admin.overview(CHRISTMAS,DAY)
        self.assertEqual(snapshot["revision"],1)
        self.assertEqual(next(i for i in snapshot["catalog"] if i["sku"]=="neve")["stock"],2)

    def test_freeze_and_archive_keep_history_readable(self):
        self.store.daily(CHRISTMAS,MEMBER,DAY)
        state=self.admin.apply(CHRISTMAS,OTHER,"transition",0,{"state":"settlement"},DAY)
        self.assertEqual(state["state"],"settlement")
        archived=self.admin.apply(CHRISTMAS,OTHER,"transition",1,{"state":"archived"},DAY)
        self.assertEqual(archived["state"],"archived")
        with self.assertRaisesRegex(SeasonalError,"event_not_active"):
            self.store.buy(CHRISTMAS,MEMBER,"neve","frozen-shop",DAY)
        self.assertEqual(self.store.profile(CHRISTMAS,MEMBER,DAY)["balance"],100)

    def test_calendar_can_be_changed_before_opening(self):
        before=datetime(2026,12,10,12,tzinfo=UTC)
        with self.assertRaisesRegex(SeasonalError,"invalid_date_range"):
            self.admin.apply(CHRISTMAS,OTHER,"calendar",0,{"start":"2026-12-19","end":"2026-12-10"},before)
        result=self.admin.apply(CHRISTMAS,OTHER,"calendar",0,{"start":"2026-12-14","end":"2027-01-03"},before)
        self.assertEqual((result["start"],result["state"]),("2026-12-14","scheduled"))


class ChristmasAdminApiTests(IsolatedAsyncioTestCase):
    async def test_requires_independent_key_and_live_admin_permission(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from bot.config import Settings
        from bot.services.christmas import setup_christmas_store
        from bot.services.site_api import SiteApiServer

        with TemporaryDirectory() as tmp:
            settings=Settings("fake",christmas_site_api_key="player-key",christmas_admin_api_key="admin-key",
                              seasonal_database_path=str(Path(tmp)/"event.sqlite3"))
            target=SimpleNamespace(bot=False,guild_permissions=SimpleNamespace(manage_guild=False))
            guild=SimpleNamespace(fetch_member=AsyncMock(return_value=target))
            api=SiteApiServer(settings,lambda:True,seasonal=setup_christmas_store(settings),seasonal_guild_provider=lambda:guild)
            req=SimpleNamespace(headers={"Authorization":"Bearer player-key"},
                                json=AsyncMock(return_value={"operation":"overview","discordUserId":MEMBER}))
            self.assertEqual((await api._christmas_admin(req)).status,401)
            guild.fetch_member.assert_not_called()
            req.headers={"Authorization":"Bearer admin-key"}
            self.assertEqual((await api._christmas_admin(req)).status,403)
            target.guild_permissions.manage_guild=True
            result=await api._christmas_admin(req)
            self.assertEqual(result.status,200)
            self.assertEqual(result.headers["Cache-Control"],"no-store")
            self.assertEqual(len(json.loads(result.text)["catalog"]),25)


class ChristmasMailTests(TestCase):
    def setUp(self):
        from bot.services.christmas import setup_christmas_store
        from bot.services.seasonal_mail import SeasonalMail
        from bot.config import Settings
        t=TemporaryDirectory();self.addCleanup(t.cleanup)
        s=Settings("fake",seasonal_database_path=str(Path(t.name)/"mail.sqlite3"))
        self.mail=SeasonalMail(setup_christmas_store(s))

    def test_scheduled_anonymous_mail_is_owned_and_reportable(self):
        day_later=datetime(2026,12,21,12,tzinfo=UTC)
        self.mail.send(CHRISTMAS,MEMBER,OTHER,"msn","Um cartão do MSN","2026-12-21",True,"mail-once",DAY)
        self.assertTrue(self.mail.send(CHRISTMAS,MEMBER,OTHER,"msn","Um cartão do MSN","2026-12-21",True,"mail-once",DAY)["already_sent"])
        self.assertEqual(self.mail.inbox(CHRISTMAS,OTHER,DAY)["cards"],[])
        cards=self.mail.inbox(CHRISTMAS,OTHER,day_later)["cards"]
        self.assertEqual(len(cards),1)
        self.assertIsNone(cards[0]["sender"])
        with self.assertRaisesRegex(SeasonalError,"card_not_found"):
            self.mail.report(CHRISTMAS,MEMBER,cards[0]["id"],day_later)
        self.mail.report(CHRISTMAS,OTHER,cards[0]["id"],day_later)
        self.assertEqual(self.mail.inbox(CHRISTMAS,OTHER,day_later)["cards"],[])
        found=self.mail.reports(CHRISTMAS,day_later)["reports"]
        self.assertEqual(found[0]["sender"],MEMBER)
        self.assertTrue(self.mail.resolve(CHRISTMAS,MEMBER,cards[0]["id"],"remove",day_later)["resolved"])
        self.assertEqual(self.mail.reports(CHRISTMAS,day_later)["reports"],[])

    def test_optout_text_filter_and_rate_limit(self):
        self.mail.preferences(CHRISTMAS,OTHER,False,DAY)
        with self.assertRaisesRegex(SeasonalError,"mail_unavailable"):
            self.mail.send(CHRISTMAS,MEMBER,OTHER,"neve",None,None,False,"blocked-mail",DAY)
        self.mail.preferences(CHRISTMAS,OTHER,True,DAY)
        with self.assertRaisesRegex(SeasonalError,"invalid_card_message"):
            self.mail.send(CHRISTMAS,MEMBER,OTHER,"neve","https://example.invalid",None,False,"link-message",DAY)
        for i in range(3):
            self.mail.send(CHRISTMAS,MEMBER,OTHER,"neve",None,None,False,f"mail-item-{i}",DAY)
        with self.assertRaisesRegex(SeasonalError,"card_daily_limit"):
            self.mail.send(CHRISTMAS,MEMBER,OTHER,"neve",None,None,False,"fourth-item",DAY)
