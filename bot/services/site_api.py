import asyncio
import hmac
import json
import mimetypes
import re
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path

import discord
from aiohttp import web

from bot.config import Settings
from bot.services.economy_service import DAILY_AMOUNT
from bot.services.economy_service import EconomyService
from bot.services.economy_write_gate import EconomyWriteGate
from bot.services.economy_write_gate import EconomyWriteRejected
from bot.services.lastfm_service import LastFmError, LastFmService, safe_page
from bot.services.minecraft_identity import MinecraftIdentityStore, MinecraftLinkError, valid_internal_token
from bot.services.moderation_embed_config import MODERATION_ACTIONS, ModerationEmbedConfigStore
from bot.services.moderation_service import ModerationService
from bot.commands.uno import CHAOS_CHARACTERS
from bot.services.christmas import CHRISTMAS
from bot.services.seasonal import SeasonalError, SeasonalStore
from bot.services.seasonal_trees import GLOBAL, SeasonalTrees
from bot.services.seasonal_social import SeasonalSocial
from bot.services.seasonal_gift_schedule import SeasonalGiftSchedule
from bot.services.seasonal_history import SeasonalHistory
from bot.services.seasonal_admin import SeasonalAdmin
from bot.services.seasonal_mail import SeasonalMail
from bot.services.seasonal_secret_santa import SeasonalSecretSanta
from bot.services.seasonal_missions import SeasonalMissions
from bot.services.seasonal_trades import SeasonalTrades
from bot.services.site_directory import SiteDirectory


class SiteApiServer:
    def __init__(
        self,
        settings: Settings,
        readiness_check: Callable[[], bool],
        lastfm: LastFmService | None = None,
        minecraft_store: MinecraftIdentityStore | None = None,
        write_gate: EconomyWriteGate | None = None,
        moderation_embeds: ModerationEmbedConfigStore | None = None,
        moderation_service: ModerationService | None = None,
        bot_info_provider: Callable[[], dict] | None = None,
        guild_provider: Callable[[], discord.Guild | None] | None = None,
        bot_user_id_provider: Callable[[], int | None] | None = None,
        seasonal: SeasonalStore | None = None,
        seasonal_guild_provider: Callable[[], discord.Guild | None] | None = None,
        directory_invite_lookup: Callable[[str], Awaitable[discord.Invite]] | None = None,
    ) -> None:
        self._settings = settings
        self._seasonal = seasonal
        self._seasonal_guild_provider = seasonal_guild_provider
        self._readiness_check = readiness_check
        self._economy = EconomyService(settings, write_gate=write_gate)
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._lastfm = lastfm
        self._minecraft = minecraft_store or MinecraftIdentityStore(settings)
        self._moderation_embeds = moderation_embeds or ModerationEmbedConfigStore(
            settings.moderation_embeds_path,
            settings.moderation_assets_dir,
        )
        self._moderation_service = moderation_service or ModerationService(settings.moderation_database_path)
        self._bot_info_provider = bot_info_provider
        self._guild_provider = guild_provider
        self._bot_user_id_provider = bot_user_id_provider
        self._directory = (
            SiteDirectory(
                guild_id=settings.site_directory_guild_id,
                channels=settings.site_directory_channel_ids,
                entry=settings.site_directory_entry_id,
                path=Path(settings.site_directory_invites_path),
                guild_provider=guild_provider,
                fetch_invite=directory_invite_lookup,
            )
            if guild_provider and directory_invite_lookup and settings.site_api_key
            else None
        )
        self._directory_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._runner:
            return

        app = web.Application(middlewares=[_cors_middleware(self._settings.site_api_cors_origin)])
        app.router.add_get("/health", self._health)
        app.router.add_get("/api/site", self._site_info)
        app.router.add_get("/api/site/directory", self._site_directory)
        # These routes are consumed by the UNO Monsters admin page.  Keep the
        # admin aliases here because the public site proxies /api/* to the bot.
        app.router.add_get("/api/uno/monsters", self._monsters)
        app.router.add_get("/api/uno/monsters/schema", self._monsters_schema)
        app.router.add_get("/api/admin/uno/monsters", self._monsters)
        app.router.add_get("/api/admin/uno/monsters/schema", self._monsters_schema)
        app.router.add_post("/api/admin/uno/monsters", self._create_monster)
        app.router.add_put("/api/admin/uno/monsters/{monster_id}", self._update_monster)
        app.router.add_delete("/api/admin/uno/monsters/{monster_id}", self._delete_monster)
        app.router.add_post("/api/admin/uno/monsters/{monster_id}/image", self._upload_monster_image)
        app.router.add_get("/api/uno/monsters/assets/{filename}", self._monster_asset)
        app.router.add_get("/api/admin/uno/monsters/assets/{filename}", self._monster_asset)
        app.router.add_get("/api/moderation/embeds", self._moderation_embeds_list)
        app.router.add_get("/api/moderation/embeds/schema", self._moderation_embeds_schema)
        app.router.add_get("/api/admin/moderation/embeds", self._moderation_embeds_list)
        app.router.add_get("/api/admin/moderation/embeds/schema", self._moderation_embeds_schema)
        app.router.add_get("/api/admin/moderation/stats", self._moderation_stats)
        app.router.add_put("/api/admin/moderation/embeds/{action}", self._update_moderation_embed)
        app.router.add_post("/api/admin/moderation/embeds/{action}/reset", self._reset_moderation_embed)
        app.router.add_post("/api/admin/moderation/embeds/{action}/image", self._upload_moderation_embed_image)
        app.router.add_get("/api/moderation/embeds/assets/{filename}", self._moderation_embed_asset)
        app.router.add_get("/api/admin/moderation/embeds/assets/{filename}", self._moderation_embed_asset)
        app.router.add_post("/api/daily-ayla", self._daily)
        app.router.add_post("/api/seasonal/christmas/{action}", self._christmas)
        app.router.add_post("/api/seasonal/christmas-admin", self._christmas_admin)
        app.router.add_options("/api/daily-ayla", self._options)
        app.router.add_get("/auth/lastfm/callback", self._lastfm_callback)
        app.router.add_post("/internal/minecraft/link/request", self._minecraft_link_request)
        app.router.add_post("/internal/minecraft/moderation/reverse", self._minecraft_moderation_reverse)
        app.router.add_get("/internal/minecraft/account/{platform}/{external_id}", self._minecraft_account_lookup)
        app.router.add_get("/internal/minecraft/account/java/{external_id}", self._minecraft_java_lookup)

        self._runner = web.AppRunner(app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, self._settings.site_api_host, self._settings.site_api_port)
        await self._site.start()
        if self._directory and self._directory.enabled:
            self._directory_task = asyncio.create_task(self._directory.run(self._readiness_check))
        print(f"API do site ativa em {self._settings.site_api_host}:{self._settings.site_api_port}")

    async def stop(self) -> None:
        if self._directory_task:
            self._directory_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._directory_task
            self._directory_task = None
        if self._runner:
            await self._runner.cleanup()
            self._runner = None
            self._site = None
        if self._lastfm:
            await self._lastfm.close()

    async def _lastfm_callback(self, request: web.Request) -> web.Response:
        if not self._lastfm or not self._lastfm.available:
            return web.Response(text=safe_page("Last.fm indisponível", "A integração não está configurada."), content_type="text/html", status=503)
        state = request.query.get("state", "")
        token = request.query.get("token", "")
        if len(state) > 256 or len(token) > 512:
            return web.Response(text=safe_page("Falha na vinculação", "Os parâmetros recebidos são inválidos."), content_type="text/html", status=400)
        if not state or not token:
            return web.Response(text=safe_page("Falha na vinculação", "O Last.fm não forneceu os dados necessários."), content_type="text/html", status=400)
        user_id = self._lastfm.repository.consume_state(state)
        if user_id is None:
            return web.Response(text=safe_page("Falha na vinculação", "O link expirou ou já foi utilizado."), content_type="text/html", status=400)
        try:
            username, session_key = await self._lastfm.exchange_token(token)
            self._lastfm.repository.save_account(user_id, username, session_key)
        except LastFmError:
            return web.Response(text=safe_page("Falha na vinculação", "Não foi possível concluir a autorização. Tente gerar um novo link."), content_type="text/html", status=502)
        return web.Response(text=safe_page("Last.fm conectado", "Sua conta foi vinculada com sucesso. Você pode fechar esta janela."), content_type="text/html")

    async def _site_info(self, request: web.Request) -> web.Response:
        info = self._bot_info_provider() if self._bot_info_provider else {}
        payload = {
            "ok": True,
            "service": "ayla-bot",
            "dailyRoute": "/api/daily-ayla",
        }
        if info:
            payload["server"] = {
                "name": info.get("guildName"),
                "iconUrl": info.get("guildIconUrl"),
            }
            payload["bot"] = {
                "avatarUrl": info.get("botAvatarUrl"),
            }
        return web.json_response(payload)

    async def _site_directory(self, request: web.Request) -> web.Response:
        no_store = {"Cache-Control": "no-store"}
        expected = self._settings.site_api_key
        scheme, separator, token = request.headers.get("Authorization", "").partition(" ")
        if not expected or not separator or scheme.lower() != "bearer" or not hmac.compare_digest(
            token.strip().encode("utf-8"), expected.encode("utf-8"),
        ):
            return web.json_response(
                {"ok": False, "error": "not_authorized"},
                status=401,
                headers={**no_store, "WWW-Authenticate": "Bearer"},
            )
        # A GET cannot read caller-chosen channels, create invites, or call Discord.
        payload = self._directory.payload() if (
            self._directory and self._directory.enabled and self._readiness_check()
        ) else None
        if payload is None:
            return web.json_response(
                {"ok": False, "error": "directory_unavailable"}, status=503, headers=no_store,
            )
        return web.json_response(payload, headers=no_store)

    async def _monsters(self, request: web.Request) -> web.Response:
        """Return the canonical UNO Caos monster catalog as JSON.

        The website must never receive the SPA fallback for this endpoint.  The
        catalog is derived from the same character table used by the game, so
        the panel and the bot cannot silently drift apart.
        """
        monsters = self._load_monsters()
        return web.json_response({"monsters": monsters})

    def _monster_catalog_path(self) -> Path:
        return Path(self._settings.uno_monsters_path)

    def _load_monsters(self) -> list[dict]:
        path = self._monster_catalog_path()
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, list) and all(isinstance(item, dict) for item in payload):
                return payload
        except (OSError, json.JSONDecodeError):
            pass
        monsters = [
            {
                "id": monster_id,
                "name": values["name"],
                "image": f"/api/uno/monsters/assets/{monster_id}.png",
                "exists": True,
                "appearanceChance": 100,
                "behavior": "mixed",
                "trigger": "on_appear",
                "actions": [{"type": "chaos_effect", "target": "random_player", "params": {"effects": values["effects"]}}],
                "metadata": {"effects": values["effects"]},
            }
            for monster_id, values in CHAOS_CHARACTERS.items()
        ]
        self._save_monsters(monsters)
        return monsters

    def _save_monsters(self, monsters: list[dict]) -> None:
        path = self._monster_catalog_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(monsters, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)

    def _admin_auth_failure(self, request: web.Request) -> web.Response | None:
        expected_token = self._settings.site_admin_api_key
        authorization = request.headers.get("Authorization", "")
        scheme, separator, token = authorization.partition(" ")
        if (
            not expected_token
            or not separator
            or scheme.lower() != "bearer"
            or not hmac.compare_digest(token.strip().encode("utf-8"), expected_token.encode("utf-8"))
        ):
            return web.json_response(
                {"ok": False, "error": "unauthorized"},
                status=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        return None

    async def _create_monster(self, request: web.Request) -> web.Response:
        auth_failure = self._admin_auth_failure(request)
        if auth_failure:
            return auth_failure
        try:
            monster = _validate_monster(await request.json())
        except (json.JSONDecodeError, ValueError, TypeError, web.HTTPException) as error:
            return web.json_response({"ok": False, "message": str(error)}, status=400)
        monsters = self._load_monsters()
        if any(item.get("id") == monster["id"] for item in monsters):
            return web.json_response({"ok": False, "message": "Monstro ja existe."}, status=409)
        monsters.append(monster)
        self._save_monsters(monsters)
        return web.json_response(monster, status=201)

    async def _update_monster(self, request: web.Request) -> web.Response:
        auth_failure = self._admin_auth_failure(request)
        if auth_failure:
            return auth_failure
        monster_id = request.match_info["monster_id"]
        try:
            monster = _validate_monster(await request.json(), expected_id=monster_id)
        except (json.JSONDecodeError, ValueError, TypeError, web.HTTPException) as error:
            return web.json_response({"ok": False, "message": str(error)}, status=400)
        monsters = self._load_monsters()
        for index, current in enumerate(monsters):
            if current.get("id") == monster_id:
                monsters[index] = monster
                self._save_monsters(monsters)
                return web.json_response(monster)
        return web.json_response({"ok": False, "message": "Monstro nao encontrado."}, status=404)

    async def _delete_monster(self, request: web.Request) -> web.Response:
        auth_failure = self._admin_auth_failure(request)
        if auth_failure:
            return auth_failure
        monster_id = request.match_info["monster_id"]
        monsters = self._load_monsters()
        remaining = [item for item in monsters if item.get("id") != monster_id]
        if len(remaining) == len(monsters):
            return web.json_response({"ok": False, "message": "Monstro nao encontrado."}, status=404)
        self._save_monsters(remaining)
        return web.json_response({"ok": True, "id": monster_id})

    async def _upload_monster_image(self, request: web.Request) -> web.Response:
        auth_failure = self._admin_auth_failure(request)
        if auth_failure:
            return auth_failure
        monster_id = request.match_info["monster_id"]
        monsters = self._load_monsters()
        if not any(item.get("id") == monster_id for item in monsters):
            return web.json_response({"ok": False, "message": "Monstro nao encontrado."}, status=404)
        try:
            reader = await request.multipart()
            field = await reader.next()
            if field is None or field.name != "file":
                raise ValueError("Envie o arquivo no campo 'file'.")
            filename = Path(field.filename or "").name
            extension = Path(filename).suffix.lower()
            if extension not in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4", ".webm", ".mov"}:
                raise ValueError("Formato de mídia não permitido.")
            data = await field.read(decode=False)
            if not data or len(data) > 10 * 1024 * 1024:
                raise ValueError("O arquivo deve ter entre 1 byte e 10 MB.")
        except (ValueError, web.HTTPException) as error:
            return web.json_response({"ok": False, "message": str(error)}, status=400)
        asset_dir = self._monster_catalog_path().parent / "uno_monsters"
        asset_dir.mkdir(parents=True, exist_ok=True)
        target = asset_dir / f"{monster_id}{extension}"
        target.write_bytes(data)
        for old in asset_dir.glob(f"{monster_id}.*"):
            if old != target:
                old.unlink(missing_ok=True)
        for item in monsters:
            if item.get("id") == monster_id:
                item["image"] = f"/api/uno/monsters/assets/{target.name}"
        self._save_monsters(monsters)
        return web.json_response({"ok": True, "image": f"/api/uno/monsters/assets/{target.name}"})

    async def _monster_asset(self, request: web.Request) -> web.StreamResponse:
        filename = Path(request.match_info["filename"]).name
        if filename != request.match_info["filename"] or not re.fullmatch(r"[a-zA-Z0-9_-]+\.(png|jpg|jpeg|gif|webp|mp4|webm|mov)", filename):
            raise web.HTTPNotFound()
        path = self._monster_catalog_path().parent / "uno_monsters" / filename
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Content-Type": mimetypes.guess_type(filename)[0] or "application/octet-stream"})

    async def _monsters_schema(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "actionTypes": ["chaos_effect", "draw", "skip", "set_color", "transform", "custom"],
                "targets": ["current_player", "random_player", "all_players", "player_with_most_cards"],
                "behaviors": ["mixed", "aggressive", "supportive", "chaotic"],
                "triggers": ["on_appear", "on_turn", "on_draw", "on_play"],
                "actionFields": {
                    "chaos_effect": ["target", "params"],
                    "draw": ["target", "amount"],
                    "skip": ["target"],
                    "set_color": ["target", "color"],
                    "transform": ["target", "amount"],
                    "custom": ["target", "params"],
                },
            }
        )

    async def _moderation_embeds_list(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "actions": self._moderation_embeds.get_all(),
                "schema": self._moderation_embeds.schema(),
            }
        )

    async def _moderation_embeds_schema(self, request: web.Request) -> web.Response:
        return web.json_response(self._moderation_embeds.schema())

    async def _moderation_stats(self, request: web.Request) -> web.Response:
        auth_failure = self._admin_auth_failure(request)
        if auth_failure:
            return auth_failure
        info = self._bot_info_provider() if self._bot_info_provider else {}
        guild_id = info.get("guildId")
        if self._settings.guild_onboard_ids and (
            not self._settings.primary_guild_id or guild_id != self._settings.primary_guild_id
        ):
            return web.json_response({"ok": False, "error": "guild_unavailable"}, status=503)
        stats = self._moderation_service.get_stats(guild_id=guild_id)
        return web.json_response(
            {
                "ok": True,
                "counts": stats["counts"],
                "lastCaseId": stats["lastCaseId"],
                "guildName": info.get("guildName") or "MSN Afterlife",
                "botAvatarUrl": info.get("botAvatarUrl"),
            }
        )

    async def _update_moderation_embed(self, request: web.Request) -> web.Response:
        auth_failure = self._admin_auth_failure(request)
        if auth_failure:
            return auth_failure
        action = request.match_info["action"]
        if action not in MODERATION_ACTIONS:
            return web.json_response({"ok": False, "message": "Acao de moderacao nao encontrada."}, status=404)
        try:
            payload = await request.json()
            updated = self._moderation_embeds.update_action(action, payload)
        except (json.JSONDecodeError, ValueError, TypeError, web.HTTPException) as error:
            return web.json_response({"ok": False, "message": str(error)}, status=400)
        return web.json_response({"ok": True, "action": action, "config": updated})

    async def _reset_moderation_embed(self, request: web.Request) -> web.Response:
        auth_failure = self._admin_auth_failure(request)
        if auth_failure:
            return auth_failure
        action = request.match_info["action"]
        if action not in MODERATION_ACTIONS:
            return web.json_response({"ok": False, "message": "Acao de moderacao nao encontrada."}, status=404)
        reset = self._moderation_embeds.reset_action(action)
        return web.json_response({"ok": True, "action": action, "config": reset})

    async def _upload_moderation_embed_image(self, request: web.Request) -> web.Response:
        auth_failure = self._admin_auth_failure(request)
        if auth_failure:
            return auth_failure
        action = request.match_info["action"]
        if action not in MODERATION_ACTIONS:
            return web.json_response({"ok": False, "message": "Acao de moderacao nao encontrada."}, status=404)
        try:
            reader = await request.multipart()
            field = await reader.next()
            if field is None or field.name != "file":
                raise ValueError("Envie o arquivo no campo 'file'.")
            filename = Path(field.filename or "").name
            data = await field.read(decode=False)
            asset_url = self._moderation_embeds.save_asset(action, filename, data)
        except (ValueError, web.HTTPException) as error:
            return web.json_response({"ok": False, "message": str(error)}, status=400)
        return web.json_response({"ok": True, "action": action, "imageUrl": asset_url})

    async def _moderation_embed_asset(self, request: web.Request) -> web.StreamResponse:
        path = self._moderation_embeds.resolve_asset_path(request.match_info["filename"])
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Content-Type": mimetypes.guess_type(path.name)[0] or "application/octet-stream"})

    async def _health(self, request: web.Request) -> web.Response:
        if not self._readiness_check():
            return web.json_response({"ok": False, "status": "starting"}, status=503)
        return web.json_response({"ok": True, "status": "ready"})

    async def _christmas_admin(self, request: web.Request) -> web.Response:
        def error(code, status):
            return web.json_response({"ok": False, "error": code}, status=status,
                                     headers={"Cache-Control": "no-store"})

        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        expected = self._settings.christmas_admin_api_key
        if not expected or self._seasonal is None:
            return error("event_admin_disabled", 503)
        if scheme.lower() != "bearer" or not hmac.compare_digest(token.encode(), expected.encode()):
            return error("unauthorized", 401)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            return error("invalid_json", 400)
        actor = body.get("discordUserId") if isinstance(body, dict) else None
        if not isinstance(actor, str) or not re.fullmatch(r"[1-9][0-9]{16,19}", actor):
            return error("invalid_discord_user", 400)
        guild = self._seasonal_guild_provider() if self._seasonal_guild_provider else None
        if guild is None:
            return error("guild_unavailable", 503)
        try:
            member = await guild.fetch_member(int(actor))
        except discord.NotFound:
            return error("guild_admin_required", 403)
        except discord.HTTPException:
            return error("guild_unavailable", 503)
        if member.bot or not member.guild_permissions.manage_guild:
            return error("guild_admin_required", 403)
        admin = SeasonalAdmin(self._seasonal)
        try:
            operation = body.get("operation")
            if operation == "overview":
                result = await asyncio.to_thread(admin.overview, CHRISTMAS)
            elif operation == "decorations":
                result = await asyncio.to_thread(admin.decoration_overview, CHRISTMAS)
            elif operation in ("santa-overview", "santa-configure", "santa-cancel"):
                santa = SeasonalSecretSanta(self._seasonal)
                data = body.get("data")
                if operation == "santa-configure":
                    if not isinstance(data, dict):
                        return error("invalid_santa_dates", 400)
                    await asyncio.to_thread(santa.configure, CHRISTMAS, actor,
                                            data.get("drawDay"), data.get("revealDay"))
                elif operation == "santa-cancel":
                    if not isinstance(data, dict) or data.get("confirm") is not True:
                        return error("confirmation_required", 400)
                    await asyncio.to_thread(santa.cancel, CHRISTMAS, actor)
                result = await asyncio.to_thread(santa.overview, CHRISTMAS)
            elif operation == "mail-reports":
                result = await asyncio.to_thread(SeasonalMail(self._seasonal).reports, CHRISTMAS)
            elif operation == "mail-resolve":
                data = body.get("data")
                if not isinstance(data, dict):
                    return error("invalid_resolution", 400)
                result = await asyncio.to_thread(SeasonalMail(self._seasonal).resolve, CHRISTMAS, actor,
                                                 data.get("card"), data.get("resolution"))
            else:
                data = body.get("data")
                if operation == "adjust" and isinstance(data, dict):
                    recipient = data.get("member")
                    if not isinstance(recipient, str) or not re.fullmatch(r"[1-9][0-9]{16,19}", recipient):
                        return error("invalid_recipient", 400)
                    try:
                        target = await guild.fetch_member(int(recipient))
                    except discord.NotFound:
                        return error("guild_membership_required", 403)
                    except discord.HTTPException:
                        return error("guild_unavailable", 503)
                    if target.bot:
                        return error("invalid_recipient", 400)
                result = await asyncio.to_thread(admin.apply, CHRISTMAS, actor, operation, body.get("revision"), data)
        except SeasonalError as exc:
            return error(exc.code, 409)
        return web.json_response({"ok": True, **result}, headers={"Cache-Control": "no-store"})

    async def _christmas(self, request: web.Request) -> web.Response:
        def error(code, status):
            return web.json_response({"ok": False, "error": code}, status=status)

        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        expected = self._settings.christmas_site_api_key or self._settings.site_api_key
        if not expected or self._seasonal is None:
            return error("event_disabled", 503)
        if scheme.lower() != "bearer" or not hmac.compare_digest(token.encode(), expected.encode()):
            return error("unauthorized", 401)
        try:
            data = await request.json()
        except (ValueError, TypeError):
            return error("invalid_json", 400)
        member = data.get("discordUserId") if isinstance(data, dict) else None
        if not isinstance(member, str) or not re.fullmatch(r"[1-9][0-9]{16,19}", member):
            return error("invalid_discord_user", 400)
        guild = self._seasonal_guild_provider() if self._seasonal_guild_provider else None
        if guild is None:
            return error("guild_unavailable", 503)
        if guild.get_member(int(member)) is None:
            try:
                await guild.fetch_member(int(member))
            except discord.NotFound:
                return error("guild_membership_required", 403)
            except discord.HTTPException:
                return error("guild_unavailable", 503)
        action = request.match_info["action"]
        if action == "purchase":
            sku = data.get("sku")
            if not isinstance(sku, str) or not re.fullmatch(r"[a-z0-9-]{1,40}", sku):
                return error("invalid_item", 400)
            fn, args = self._seasonal.buy, (member, sku, data.get("requestId"))
        elif action == "shop":
            fn, args = self._seasonal.shop, ()
        elif action in ("profile", "daily"):
            fn, args = getattr(self._seasonal, action), (member,)
        elif action == "wallet-history":
            fn, args = SeasonalHistory(self._seasonal).read, (member,)
        elif action not in ("tree", "tree-change", "vote", "gift", "inbox", "ranking", "mail-send",
                            "mail-inbox", "mail-report", "mail-settings", "santa-status",
                            "santa-enroll", "santa-reserve", "mission-status", "mission-claim",
                            "trade-list", "trade-propose", "trade-decide", "gift-schedule", "gift-outgoing", "gift-cancel"):
            return error("unknown_action", 404)
        def display_name(member_id):
            if member_id is None:
                return None
            discord_member = guild.get_member(int(member_id))
            return discord_member.display_name[:80] if discord_member else "Membro do MSN"

        try:
            if action in ("tree", "tree-change"):
                tree = SeasonalTrees(self._seasonal)
                scope = data.get("scope")
                if scope not in ("personal", "global"):
                    return error("invalid_tree_scope", 400)
                owner = GLOBAL if scope == "global" else data.get("owner", member)
                if scope == "personal" and (not isinstance(owner, str) or not re.fullmatch(r"[1-9][0-9]{16,19}", owner)):
                    return error("invalid_tree_owner", 400)
                if action == "tree":
                    result = await asyncio.to_thread(tree.read, CHRISTMAS, member, owner)
                else:
                    sku = data.get("sku")
                    if sku is not None and (not isinstance(sku, str) or not re.fullmatch(r"[a-z0-9-]{1,40}", sku)):
                        return error("invalid_item", 400)
                    result = await asyncio.to_thread(
                        tree.change, CHRISTMAS, member, owner, data.get("operation"), data.get("revision"),
                        row=data.get("row"), col=data.get("col"), sku=sku, zone=data.get("zone"), color=data.get("color"),
                        name=data.get("name"),
                    )
            elif action in ("vote", "gift", "inbox", "ranking", "gift-schedule", "gift-outgoing", "gift-cancel"):
                social = SeasonalSocial(self._seasonal)
                scheduled = SeasonalGiftSchedule(self._seasonal)
                if action in ("vote", "gift", "gift-schedule"):
                    recipient = data.get("recipient")
                    if not isinstance(recipient, str) or not re.fullmatch(r"[1-9][0-9]{16,19}", recipient):
                        return error("invalid_recipient", 400)
                    recipient_obj = None if action == "gift-schedule" else guild.get_member(int(recipient))
                    if recipient_obj is None:
                        try:
                            recipient_obj = await guild.fetch_member(int(recipient))
                        except discord.NotFound:
                            return error("guild_membership_required", 403)
                        except discord.HTTPException:
                            return error("guild_unavailable", 503)
                    if recipient_obj.bot:
                        return error("invalid_recipient", 400)
                    if action in ("gift","gift-schedule"):
                        sku = data.get("sku")
                        if not isinstance(sku, str) or not re.fullmatch(r"[a-z0-9-]{1,40}", sku):
                            return error("invalid_item", 400)
                        if action == "gift-schedule":
                            result = await asyncio.to_thread(scheduled.reserve, CHRISTMAS, member, recipient, sku,
                                                             data.get("requestId"),data.get("deliverDay"),data.get("anonymous") is True)
                        else:
                            result = await asyncio.to_thread(social.gift, CHRISTMAS, member, recipient, sku,
                                                             data.get("requestId"), data.get("anonymous") is True)
                    else:
                        result = await asyncio.to_thread(social.vote, CHRISTMAS, member, recipient)
                elif action == "gift-outgoing":
                    outgoing = await asyncio.to_thread(scheduled.outgoing, CHRISTMAS, member)
                    result = {"scheduled":[{**row,"recipient":display_name(row["recipient"])} for row in outgoing]}
                elif action == "gift-cancel":
                    request_id=data.get("requestId")
                    if not isinstance(request_id,str) or not 8 <= len(request_id) <= 100:
                        return error("invalid_request_id",400)
                    result = await asyncio.to_thread(scheduled.cancel, CHRISTMAS, member, request_id)
                elif action == "inbox":
                    result = await asyncio.to_thread(social.inbox, CHRISTMAS, member)
                    for gift in result["gifts"]:
                        gift["sender"] = display_name(gift["sender"])
                else:
                    result = await asyncio.to_thread(social.ranking, CHRISTMAS)
                    for board in ("collector", "decorator", "spirit"):
                        for entry in result[board]:
                            entry["name"] = display_name(entry.pop("member"))
            elif action in ("trade-list", "trade-propose", "trade-decide", "gift-schedule", "gift-outgoing", "gift-cancel"):
                # Verify both current parties for a proposed or accepted trade. No stage/prod fallback.
                async def confirmed(identity):
                    try:
                        return not (await guild.fetch_member(int(identity))).bot
                    except discord.NotFound:
                        return False
                async def consent_members(*ids):
                    try:
                        for ident in ids:
                            if not await confirmed(ident):
                                return error("guild_membership_required", 403)
                    except discord.HTTPException:
                        return error("guild_unavailable", 503)
                    return None
                bad = await consent_members(member)
                if bad is not None:
                    return bad
                trades = SeasonalTrades(self._seasonal)
                if action == "trade-list":
                    result = await asyncio.to_thread(trades.view, CHRISTMAS, member)
                    rows = result["incoming"] + result["outgoing"]
                elif action == "trade-propose":
                    recipient = data.get("recipient")
                    if not isinstance(recipient, str) or not re.fullmatch(r"[1-9][0-9]{16,19}", recipient):
                        return error("invalid_recipient", 400)
                    peer_error = await consent_members(recipient)
                    if peer_error is not None:
                        return peer_error
                    result = await asyncio.to_thread(trades.propose, CHRISTMAS, member, recipient,
                        data.get("offered"), data.get("requested"), data.get("requestId"))
                    rows = [result]
                else:
                    offer, choice = data.get("offer"), data.get("choice")
                    if choice == "accept":
                        sender = await asyncio.to_thread(trades.sender_for_accept, CHRISTMAS, member, offer)
                        peer_error = await consent_members(sender)
                        if peer_error is not None:
                            return peer_error
                    result = await asyncio.to_thread(trades.decide, CHRISTMAS, member, offer, choice)
                    rows = [result]
                for row in rows:
                    peer = row["recipient"] if row["sender"] == member else row["sender"]
                    row["peer"] = display_name(peer)
                    row.pop("sender")
                    row.pop("recipient")
            elif action in ("mission-status", "mission-claim"):
                try:
                    fresh_member = await guild.fetch_member(int(member))
                except discord.NotFound:
                    return error("guild_membership_required", 403)
                except discord.HTTPException:
                    return error("guild_unavailable", 503)
                if fresh_member.bot:
                    return error("guild_membership_required", 403)
                missions = SeasonalMissions(self._seasonal)
                if action == "mission-status":
                    result = await asyncio.to_thread(missions.status, CHRISTMAS, member)
                else:
                    day = data.get("day")
                    if not isinstance(day, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
                        return error("invalid_mission_day", 400)
                    result = await asyncio.to_thread(missions.claim, CHRISTMAS, member, data.get("mission"), day)
            elif action.startswith("santa-"):
                try:
                    fresh_member = await guild.fetch_member(int(member))
                except discord.NotFound:
                    return error("guild_membership_required", 403)
                except discord.HTTPException:
                    return error("guild_unavailable", 503)
                if fresh_member.bot:
                    return error("guild_membership_required", 403)
                santa = SeasonalSecretSanta(self._seasonal)
                if action == "santa-enroll":
                    await asyncio.to_thread(santa.enroll, CHRISTMAS, member, data.get("joining"))
                elif action == "santa-reserve":
                    await asyncio.to_thread(santa.reserve, CHRISTMAS, member, data.get("sku"),
                                            data.get("template"), data.get("requestId"))
                result = await asyncio.to_thread(santa.status, CHRISTMAS, member)
                if result.get("recipient") is not None:
                    result["recipient"] = display_name(result["recipient"])
                if result.get("received") is not None:
                    result["received"]["giver"] = display_name(result["received"]["giver"])
            elif action.startswith("mail-"):
                mail = SeasonalMail(self._seasonal)
                if action == "mail-send":
                    recipient = data.get("recipient")
                    if not isinstance(recipient, str) or not re.fullmatch(r"[1-9][0-9]{16,19}", recipient):
                        return error("invalid_recipient", 400)
                    target = guild.get_member(int(recipient))
                    if target is None:
                        try:
                            target = await guild.fetch_member(int(recipient))
                        except discord.NotFound:
                            return error("guild_membership_required", 403)
                        except discord.HTTPException:
                            return error("guild_unavailable", 503)
                    if target.bot:
                        return error("invalid_recipient", 400)
                    result = await asyncio.to_thread(mail.send, CHRISTMAS, member, recipient, data.get("template"),
                        data.get("message"), data.get("delivery"), data.get("anonymous"), data.get("requestId"))
                elif action == "mail-inbox":
                    result = await asyncio.to_thread(mail.inbox, CHRISTMAS, member)
                    for card in result["cards"]:
                        if card["sender"] is not None:
                            source = guild.get_member(int(card["sender"]))
                            card["sender"] = source.display_name[:80] if source else "Membro do MSN"
                elif action == "mail-report":
                    result = await asyncio.to_thread(mail.report, CHRISTMAS, member, data.get("card"))
                else:
                    result = await asyncio.to_thread(mail.preferences, CHRISTMAS, member, data.get("enabled"))
            else:
                result = await asyncio.to_thread(fn, CHRISTMAS, *args)
        except SeasonalError as exc:
            return error(exc.code, 409)
        return web.json_response({"ok": True, **result}, headers={"Cache-Control": "no-store"})

    async def _daily(self, request: web.Request) -> web.Response:
        expected_token = self._settings.site_api_key
        authorization = request.headers.get("Authorization", "")
        scheme, separator, token = authorization.partition(" ")
        if not expected_token:
            return web.json_response({"ok": False, "error": "daily_api_disabled"}, status=503)
        if (
            not separator
            or scheme.lower() != "bearer"
            or not hmac.compare_digest(token.strip().encode("utf-8"), expected_token.encode("utf-8"))
        ):
            return web.json_response(
                {"ok": False, "message": "Nao autorizado."},
                status=401,
                headers={"WWW-Authenticate": "Bearer"},
            )

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"ok": False, "message": "JSON invalido."}, status=400)

        raw_user_id = payload.get("discordUserId") or payload.get("userId") or payload.get("discord_user_id")
        try:
            user_id = int(raw_user_id)
        except (TypeError, ValueError):
            return web.json_response({"ok": False, "message": "discordUserId invalido."}, status=400)

        bypass_cooldown = (
            payload.get("bypassCooldown") is True
            and payload.get("source") == "site"
            and bool(self._settings.site_api_key)
        )
        try:
            claim = self._economy.claim_daily(user_id, bypass_cooldown=bypass_cooldown)
        except EconomyWriteRejected:
            return web.json_response(
                {"ok": False, "message": "A economia da Ayla está temporariamente em manutenção. Tente novamente em alguns minutos."},
                status=503,
            )
        profile = claim.profile
        remaining = claim.remaining_seconds
        if remaining:
            return web.json_response(
                {
                    "ok": False,
                    "message": f"Voce ja pegou o daily hoje. Tente de novo em {_format_remaining(remaining)}.",
                    "balance": profile.balance,
                    "dailyStreak": profile.daily_streak,
                    "remainingSeconds": remaining,
                    # Preview do valor do daily; o bloqueio nao altera o saldo.
                    "amount": claim.amount or DAILY_AMOUNT,
                    "bonus": claim.bonus,
                },
                status=200,
            )

        return web.json_response(
                {
                    "ok": True,
                    "message": "Daily resgatado com sucesso.",
                    "amount": claim.amount or DAILY_AMOUNT,
                    "bonus": claim.bonus,
                    "balance": profile.balance,
                    "dailyStreak": profile.daily_streak,
                }
        )

    async def _options(self, request: web.Request) -> web.Response:
        return web.Response(status=204)

    def _internal_authorized(self, request: web.Request) -> bool:
        supplied = request.headers.get("authorization", "")
        if supplied.lower().startswith("bearer "):
            supplied = supplied[7:].strip()
        return valid_internal_token(self._settings.ayla_minecraft_internal_token, supplied)

    async def _minecraft_moderation_reverse(self, request: web.Request) -> web.Response:
        if not self._internal_authorized(request):
            return web.json_response({"ok": False, "message": "Nao autorizado."}, status=401)
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError
            raw_id = payload.get("discord_user_id")
            if isinstance(raw_id, bool) or not str(raw_id).isascii() or not str(raw_id).isdigit():
                raise ValueError
            user_id = int(raw_id)
            if not 0 < user_id < 2**63:
                raise ValueError
            action = payload.get("action")
            if action not in ("unban", "unmute"):
                raise ValueError
            actor = payload.get("actor") or "Minecraft"
            reason = payload.get("reason") or "Sem motivo informado"
            if not isinstance(actor, str) or not isinstance(reason, str):
                raise ValueError
            audit_reason = f"Minecraft ({actor[:100]}): {reason}"[:500]
        except (ValueError, TypeError, json.JSONDecodeError):
            return web.json_response({"ok": False, "message": "Dados invalidos."}, status=400)

        guild = self._guild_provider() if self._guild_provider else None
        moderator_id = self._bot_user_id_provider() if self._bot_user_id_provider else None
        if not self._readiness_check() or guild is None or moderator_id is None:
            return web.json_response({"ok": False, "message": "Discord indisponivel."}, status=503)
        try:
            if action == "unban":
                await guild.unban(discord.Object(id=user_id), reason=audit_reason)
            else:
                member = guild.get_member(user_id) or await guild.fetch_member(user_id)
                await member.timeout(None, reason=audit_reason)
        except discord.NotFound:
            return web.json_response({"ok": False, "message": "Usuario ou banimento nao encontrado."}, status=404)
        except discord.Forbidden:
            return web.json_response({"ok": False, "message": "Ayla sem permissao no Discord."}, status=403)
        except discord.HTTPException:
            return web.json_response({"ok": False, "message": "Falha na API do Discord."}, status=502)

        case = self._moderation_service.record_case(
            guild_id=guild.id, user_id=user_id, moderator_id=moderator_id,
            action=action, reason=audit_reason, duration_seconds=None,
        )
        return web.json_response({"ok": True, "case_id": case.id})

    async def _minecraft_link_request(self, request: web.Request) -> web.Response:
        if not self._internal_authorized(request):
            return web.json_response({"ok": False, "message": "Nao autorizado."}, status=401)
        try:
            payload = await request.json()
            result = self._minecraft.request_link_code(
                payload.get("platform"), payload.get("external_id"), payload.get("username"),
                requested_ip=request.remote,
            )
            return web.json_response(result)
        except (MinecraftLinkError, AttributeError, TypeError, json.JSONDecodeError) as error:
            return web.json_response({"ok": False, "message": str(error)}, status=400)

    async def _minecraft_java_lookup(self, request: web.Request) -> web.Response:
        return await self._minecraft_account_lookup(request, forced_platform="java")

    async def _minecraft_account_lookup(self, request: web.Request, forced_platform: str | None = None) -> web.Response:
        if not self._internal_authorized(request):
            return web.json_response({"ok": False, "message": "Nao autorizado."}, status=401)
        try:
            platform = forced_platform or request.match_info["platform"]
            return web.json_response(self._minecraft.lookup_account(platform, request.match_info["external_id"]))
        except MinecraftLinkError as error:
            return web.json_response({"ok": False, "message": str(error)}, status=400)


def _cors_middleware(origin: str):
    @web.middleware
    async def middleware(request: web.Request, handler):
        response = await handler(request)
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Headers"] = "content-type, authorization, x-api-key"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        return response

    return middleware


def _format_remaining(seconds: int) -> str:
    hours, remainder = divmod(seconds, 3600)
    minutes, _ = divmod(remainder, 60)
    return f"{hours}h {minutes}m"


def _validate_monster(payload: object, *, expected_id: str | None = None) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("O corpo deve ser um objeto JSON.")
    monster_id = str(payload.get("id", "")).strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", monster_id):
        raise ValueError("ID de monstro inválido.")
    if expected_id is not None and monster_id != expected_id:
        raise ValueError("O ID não pode ser alterado.")
    name = str(payload.get("name", "")).strip()
    if not name or len(name) > 100:
        raise ValueError("Nome de monstro inválido.")
    chance = payload.get("appearanceChance", 100)
    if isinstance(chance, bool) or not isinstance(chance, (int, float)) or not 0 <= chance <= 100:
        raise ValueError("appearanceChance deve ficar entre 0 e 100.")
    actions = payload.get("actions", [])
    if not isinstance(actions, list) or not all(isinstance(action, dict) for action in actions):
        raise ValueError("actions deve ser uma lista de objetos.")
    return {
        "id": monster_id,
        "name": name,
        "image": str(payload.get("image") or f"/api/uno/monsters/assets/{monster_id}.png"),
        "exists": payload.get("exists") is not False,
        "appearanceChance": int(chance),
        "behavior": str(payload.get("behavior") or "mixed"),
        "trigger": str(payload.get("trigger") or "on_appear"),
        "actions": actions,
        "metadata": payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {},
    }
