from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from bot.commands.christmas import setup_christmas_commands
from bot.services.christmas import CHRISTMAS, setup_christmas_store
from bot.services.seasonal import SeasonalError
from bot.services.seasonal_mural import ChristmasMural, MuralLocation


class ChristmasMuralTests(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=setup_christmas_store(SimpleNamespace(
            seasonal_database_path=Path(tmp.name)/"event.sqlite",
            christmas_start="2026-12-15",christmas_end="2027-01-06"))
        self.bot=SimpleNamespace(user=SimpleNamespace(id=9),_seasonal_guild=lambda: SimpleNamespace(id=17),tree=Mock())
        self.service=ChristmasMural(self.bot,self.store,CHRISTMAS,"https://staging.msnafterlife.com/natal/")
        self.location=MuralLocation(17,18,19,0,"scheduled")

    async def test_mural_link_opens_community_tree_with_phase_appropriate_label(self):
        for phase,label in (("scheduled","Ver a árvore do MSN"),("active","Decorar a árvore do MSN")):
            embed=self.service._embed({"state":phase,"height":30,"placements":[]})
            expected="https://staging.msnafterlife.com/natal/?arvore=msn"
            self.assertEqual(embed.url,expected)
            self.assertIn(f"[{label}]({expected})",embed.description)

    async def test_mural_persists_one_anchor_and_rejects_stale_edit(self):
        cfg=self.service.cfg
        cfg.enable(CHRISTMAS,77,self.location)
        with self.assertRaisesRegex(SeasonalError,"mural_already_configured"):
            cfg.enable(CHRISTMAS,77,MuralLocation(17,18,20,0,"scheduled"))
        self.assertEqual(cfg.find(CHRISTMAS),self.location)
        with ThreadPoolExecutor(max_workers=2) as pool:
            updated=list(pool.map(lambda _:cfg.update(CHRISTMAS,self.location,1,"active"),range(2)))
        self.assertEqual(sorted(updated),[False,True])
        self.assertTrue(cfg.disable(CHRISTMAS,77,self.location))
        self.assertFalse(cfg.update(CHRISTMAS,self.location,2,"active"))
        with self.store.transaction(write=False) as c:
            rows=c.execute("SELECT operation,actor FROM seasonal_mural_audit ORDER BY id").fetchall()
            self.assertEqual([tuple(r) for r in rows],[("publish",77),("stop",77)])

    async def test_only_own_pinned_message_is_edited_on_actual_change(self):
        self.service.cfg.enable(CHRISTMAS,77,self.location)
        pinned=SimpleNamespace(author=SimpleNamespace(id=29),pinned=True,edit=AsyncMock())
        channel=SimpleNamespace(fetch_message=AsyncMock(return_value=pinned))
        self.service._channel=AsyncMock(return_value=channel)
        with patch.object(type(self.store),"_local_date",return_value="2026-12-15"):
            self.assertFalse(await self.service.refresh())
            pinned.edit.assert_not_awaited()
            pinned.author.id=9
            self.assertTrue(await self.service.refresh())
            self.assertFalse(await self.service.refresh())
        pinned.edit.assert_awaited_once()
        attachment=pinned.edit.call_args.kwargs["attachments"][0]
        self.assertEqual(attachment.filename,"arvore-msn.png")
        self.assertIn("staging.msnafterlife.com",pinned.edit.call_args.kwargs["embed"].url)
        self.assertEqual(self.service.cfg.find(CHRISTMAS).phase,"active")

    async def test_publication_is_staff_only_and_not_triggered_by_setup(self):
        self.bot._christmas_mural=self.service
        self.service.publish=AsyncMock(return_value="https://discord.com/channels/test")
        setup_christmas_commands(self.bot,self.store)
        self.service.publish.assert_not_awaited()
        group=self.bot.tree.add_command.call_args.args[0].get_command("mural")
        interaction=SimpleNamespace(
            permissions=SimpleNamespace(manage_guild=False),user=SimpleNamespace(id=15),
            response=SimpleNamespace(send_message=AsyncMock(),defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        await group.get_command("publicar").callback(interaction,Mock())
        self.service.publish.assert_not_awaited()
        self.assertTrue(interaction.response.send_message.call_args.kwargs["ephemeral"])
