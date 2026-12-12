"""Shared, transactional storage for seasonal events. No regular economy writes."""
from __future__ import annotations

import json
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

BRASILIA = ZoneInfo("America/Sao_Paulo")
RARITY_WEIGHTS = {"comum": 50, "incomum": 26, "raro": 13, "épico": 7, "lendário": 3, "mítico": 1}

DEFAULT_DAILY_COINS = 100
DEFAULT_CHRISTMAS_COINS = 250

class SeasonalError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)

class SeasonalStore:
    def __init__(self, path: Path | str, *, managed_shop=False):
        self.path = Path(path)
        self.managed_shop = managed_shop

    @contextmanager
    def transaction(self, *, write=True):
        conn = sqlite3.connect(self.path, timeout=5)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.commit()
        finally:
            conn.close()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = self.path.open("ab")
        fd.close()
        self.path.chmod(0o600)
        with self.transaction() as c:
            for statement in (
                """CREATE TABLE IF NOT EXISTS seasonal_event(
                    id TEXT PRIMARY KEY, start TEXT NOT NULL, end TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('draft','scheduled','active','settlement','archived')))""",
                """CREATE TABLE IF NOT EXISTS seasonal_daily_rule(
                    event TEXT PRIMARY KEY REFERENCES seasonal_event(id),
                    weights TEXT NOT NULL, daily_coins INTEGER NOT NULL CHECK(daily_coins BETWEEN 1 AND 10000),
                    christmas_coins INTEGER NOT NULL CHECK(christmas_coins BETWEEN daily_coins AND 10000))""",
                """CREATE TABLE IF NOT EXISTS seasonal_catalog(
                    event TEXT NOT NULL REFERENCES seasonal_event(id), sku TEXT NOT NULL,
                    name TEXT NOT NULL, rarity TEXT NOT NULL, glyph TEXT NOT NULL,
                    price INTEGER NOT NULL CHECK(price>0), stock INTEGER CHECK(stock>=0),
                    PRIMARY KEY(event,sku))""",
                """CREATE TABLE IF NOT EXISTS seasonal_wallet(
                    event TEXT NOT NULL REFERENCES seasonal_event(id), member TEXT NOT NULL,
                    balance INTEGER NOT NULL CHECK(balance>=0), PRIMARY KEY(event,member))""",
                """CREATE TABLE IF NOT EXISTS seasonal_inventory(
                    event TEXT NOT NULL, member TEXT NOT NULL, sku TEXT NOT NULL,
                    quantity INTEGER NOT NULL CHECK(quantity>=0), PRIMARY KEY(event,member,sku),
                    FOREIGN KEY(event,sku) REFERENCES seasonal_catalog(event,sku))""",
                """CREATE TABLE IF NOT EXISTS seasonal_ledger(
                    event TEXT NOT NULL REFERENCES seasonal_event(id), member TEXT NOT NULL,
                    source TEXT NOT NULL, request TEXT NOT NULL, delta INTEGER NOT NULL,
                    result TEXT NOT NULL, recorded TEXT NOT NULL,
                    PRIMARY KEY(event,member,source,request))""",
            ):
                c.execute(statement)
            from .seasonal_catalog import initialize
            initialize(c)

    def seed(self, event, start, end, catalog, *, state="draft"):
        if date.fromisoformat(start) > date.fromisoformat(end):
            raise ValueError("Invalid seasonal window")
        for sku, name, rarity, glyph, price, stock in catalog:
            if not sku or not name or not glyph or rarity not in RARITY_WEIGHTS or price <= 0:
                raise ValueError("Invalid catalogue item")
        with self.transaction() as c:
            c.execute("INSERT OR IGNORE INTO seasonal_event VALUES(?,?,?,?)", (event, start, end, state))
            c.executemany(
                "INSERT OR IGNORE INTO seasonal_catalog VALUES(?,?,?,?,?,?,?)",
                ((event, *item) for item in catalog),
            )

    @staticmethod
    def _local_date(now):
        now = now or datetime.now(timezone.utc)
        if now.utcoffset() is None:
            raise ValueError("Timezone required")
        return now.astimezone(BRASILIA).date().isoformat()

    @staticmethod
    def _event(c, event, today, *, require_active=False):
        row = c.execute("SELECT * FROM seasonal_event WHERE id=?", (event,)).fetchone()
        if not row:
            raise SeasonalError("event_not_found")
        state = row["state"]
        if state in ("scheduled", "active"):
            if today < row["start"]:
                state = "scheduled"
            elif today > row["end"]:
                state = "settlement"
            else:
                state = "active"
        if require_active and state != "active":
            raise SeasonalError("event_not_active")
        return state

    @staticmethod
    def _balance(c, event, member):
        row = c.execute(
            "SELECT balance FROM seasonal_wallet WHERE event=? AND member=?", (event, member)
        ).fetchone()
        return row[0] if row else 0

    @staticmethod
    def _add_item(c, event, member, sku):
        c.execute(
            """INSERT INTO seasonal_inventory VALUES(?,?,?,1)
            ON CONFLICT(event,member,sku) DO UPDATE SET quantity=quantity+1""",
            (event, member, sku),
        )

    @staticmethod
    def _previous(c, event, member, source, request):
        row = c.execute(
            "SELECT result FROM seasonal_ledger WHERE event=? AND member=? AND source=? AND request=?",
            (event, member, source, request),
        ).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def _record(c, event, member, source, request, delta, result):
        c.execute(
            "INSERT INTO seasonal_ledger VALUES(?,?,?,?,?,?,?)",
            (event, member, source, request, delta, json.dumps(result), datetime.now(timezone.utc).isoformat()),
        )
        return result

    def profile(self, event, member, now=None):
        today = self._local_date(now)
        with self.transaction(write=False) as c:
            state = self._event(c, event, today)
            inventory = c.execute(
                """SELECT i.sku, i.quantity, k.name, k.glyph, k.rarity FROM seasonal_inventory i
                JOIN seasonal_catalog k ON k.event=i.event AND k.sku=i.sku
                WHERE i.event=? AND i.member=? AND i.quantity > 0 ORDER BY k.price,i.sku""",
                (event, member),
            )
            # The ledger is append-only: decorations may be removed without losing the achievement.
            daily, decorated = c.execute("""SELECT
                EXISTS(SELECT 1 FROM seasonal_ledger WHERE event=? AND member=? AND source='daily'),
                EXISTS(SELECT 1 FROM seasonal_ledger WHERE event=? AND member=? AND source='activity:decorate')
                """, (event, member, event, member)).fetchone()
            badges = []
            if daily:
                badges.append({"id": "first-present", "label": "Primeiro presente"})
            if decorated:
                badges.append({"id": "first-decoration", "label": "Primeiro enfeite na minha árvore"})
            return {
                "badges": badges,
                "state": state, "balance": self._balance(c, event, member),
                "day": today, "claimed_today": self._previous(c, event, member, "daily", today) is not None,
                "inventory": [dict(row) for row in inventory],
            }

    def shop(self, event, now=None):
        with self.transaction(write=False) as c:
            state = self._event(c, event, self._local_date(now))
            if self.managed_shop:
                return {"state":state, "items":[dict(r) | {"areas":r["areas"].split(",")} for r in c.execute("""
                    SELECT k.sku,k.name,k.glyph,k.rarity,k.price,k.stock,i.description,i.areas,i.image
                    FROM seasonal_shop_import i JOIN seasonal_catalog k USING(event,sku)
                    WHERE i.event=? AND i.published=1 ORDER BY k.price,k.sku""",(event,))],
                    "tradeItems":[dict(r) for r in c.execute("""SELECT k.sku,k.name,k.glyph
                    FROM seasonal_catalog k LEFT JOIN seasonal_shop_import i USING(event,sku)
                    WHERE k.event=? AND (i.sku IS NULL OR i.ever_published=1) ORDER BY k.name,k.sku""",(event,))]}
            return {"state": state, "items": [dict(r) for r in c.execute(
                "SELECT sku,name,glyph,rarity,price,stock FROM seasonal_catalog WHERE event=? ORDER BY price,sku",
                (event,),
            )]}

    @staticmethod
    def _daily_rules(c, event):
        row = c.execute("SELECT weights,daily_coins,christmas_coins FROM seasonal_daily_rule WHERE event=?", (event,)).fetchone()
        if row is None:
            return {"weights":dict(RARITY_WEIGHTS), "dailyCoins":DEFAULT_DAILY_COINS, "christmasCoins":DEFAULT_CHRISTMAS_COINS}
        return {"weights":json.loads(row["weights"]), "dailyCoins":row["daily_coins"], "christmasCoins":row["christmas_coins"]}

    def daily(self, event, member, now=None):
        today = self._local_date(now)
        with self.transaction() as c:
            self._event(c, event, today, require_active=True)
            old = self._previous(c, event, member, "daily", today)
            if old is not None:
                return {**old, "already_claimed": True}
            options = list(c.execute(
                "SELECT k.sku,k.name,k.glyph,k.rarity FROM seasonal_catalog k LEFT JOIN seasonal_shop_import i USING(event,sku) WHERE k.event=? AND i.sku IS NULL ORDER BY k.sku", (event,)
            ))
            if not options:
                raise SeasonalError("catalog_empty")
            christmas = date.fromisoformat(today).strftime("%m-%d") == "12-25"
            rules = self._daily_rules(c,event)
            available = {r["rarity"] for r in options}
            weights = {k: w for k, w in rules["weights"].items()
                       if k in available and (not christmas or k in ("épico", "lendário", "mítico"))}
            if not weights:
                weights = {k: w for k,w in rules["weights"].items() if k in available}
            if not weights:
                raise SeasonalError("catalog_empty")
            draw = secrets.randbelow(sum(weights.values()))
            for rarity, weight in weights.items():
                if draw < weight:
                    break
                draw -= weight
            items = [r for r in options if r["rarity"] == rarity]
            item = dict(secrets.choice(items))
            coins = rules["christmasCoins"] if christmas else rules["dailyCoins"]
            c.execute(
                """INSERT INTO seasonal_wallet VALUES(?,?,?)
                ON CONFLICT(event,member) DO UPDATE SET balance=balance+excluded.balance""",
                (event, member, coins),
            )
            self._add_item(c, event, member, item["sku"])
            return self._record(c, event, member, "daily", today, coins, {
                "day": today, "coins": coins, "balance": self._balance(c, event, member),
                "item": item, "special": christmas, "already_claimed": False,
            })

    def buy(self, event, member, sku, request, now=None):
        if not isinstance(request, str) or not 8 <= len(request) <= 100:
            raise SeasonalError("invalid_request_id")
        with self.transaction() as c:
            self._event(c, event, self._local_date(now), require_active=True)
            old = self._previous(c, event, member, "purchase", request)
            if old is not None:
                if old["item"]["sku"] != sku:
                    raise SeasonalError("request_conflict")
                return {**old, "already_purchased": True}
            if self.managed_shop and not c.execute("SELECT 1 FROM seasonal_shop_import WHERE event=? AND sku=? AND published=1",(event,sku)).fetchone():
                raise SeasonalError("item_not_found")
            row = c.execute(
                "SELECT sku,name,glyph,rarity,price,stock FROM seasonal_catalog WHERE event=? AND sku=?",
                (event, sku),
            ).fetchone()
            if not row:
                raise SeasonalError("item_not_found")
            if row["stock"] == 0:
                raise SeasonalError("out_of_stock")
            price = row["price"]
            updated = c.execute(
                """UPDATE seasonal_wallet SET balance=balance-?
                WHERE event=? AND member=? AND balance>=?""",
                (price, event, member, price),
            ).rowcount
            if updated != 1:
                raise SeasonalError("insufficient_flakes")
            if row["stock"] is not None:
                c.execute("UPDATE seasonal_catalog SET stock=stock-1 WHERE event=? AND sku=?", (event, sku))
            self._add_item(c, event, member, sku)
            item = {k: row[k] for k in ("sku","name","glyph","rarity")}
            return self._record(c, event, member, "purchase", request, -price, {
                "item": item, "paid": price, "balance": self._balance(c, event, member),
                "already_purchased": False,
            })
