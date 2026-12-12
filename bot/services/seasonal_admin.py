"""Lifecycle and catalog operations with an immutable local audit trail."""
import json
import re
import unicodedata
from datetime import date, datetime, timezone

from .seasonal import RARITY_WEIGHTS, SeasonalError

STATES = {
    "draft": {"scheduled"},
    "scheduled": {"draft", "active"},
    "active": {"settlement"},
    "settlement": {"archived"},
    "archived": set(),
}

DDL = (
    """CREATE TABLE IF NOT EXISTS seasonal_admin_state(
        event TEXT PRIMARY KEY REFERENCES seasonal_event(id), revision INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS seasonal_admin_audit(
        event TEXT NOT NULL REFERENCES seasonal_event(id), revision INTEGER NOT NULL,
        actor TEXT NOT NULL, operation TEXT NOT NULL, body TEXT NOT NULL, recorded TEXT NOT NULL,
        PRIMARY KEY(event,revision))""",
)


class SeasonalAdmin:
    def __init__(self, seasonal):
        self.store = seasonal

    def initialize(self):
        with self.store.transaction() as c:
            if c.execute("SELECT 1 FROM seasonal_schema_version WHERE version=4").fetchone():
                return
            for statement in DDL:
                c.execute(statement)
            c.execute("INSERT INTO seasonal_schema_version VALUES(4)")

    def _state(self, c, event, day):
        details = c.execute("SELECT id,start,end,state FROM seasonal_event WHERE id=?", (event,)).fetchone()
        if details is None:
            raise SeasonalError("event_not_found")
        rev = c.execute("SELECT revision FROM seasonal_admin_state WHERE event=?", (event,)).fetchone()
        return {"id":event, "start":details["start"], "end":details["end"], "state":self.store._event(c,event,day),
                "configured_state":details["state"], "revision":rev[0] if rev else 0}

    def overview(self, event, now=None):
        with self.store.transaction(write=False) as c:
            s = self._state(c,event,self.store._local_date(now))
            s["players"] = c.execute("SELECT COUNT(*) FROM seasonal_wallet WHERE event=?", (event,)).fetchone()[0]
            s["claims"] = c.execute("SELECT COUNT(*) FROM seasonal_ledger WHERE event=? AND source='daily'", (event,)).fetchone()[0]
            s["purchases"] = c.execute("SELECT COUNT(*) FROM seasonal_ledger WHERE event=? AND source='purchase'", (event,)).fetchone()[0]
            s["decorations"] = c.execute("SELECT COUNT(*) FROM seasonal_decoration WHERE event=?", (event,)).fetchone()[0]
            s["catalog"] = [dict(row) for row in c.execute(
                "SELECT sku,name,rarity,glyph,price,stock FROM seasonal_catalog k WHERE event=? AND NOT EXISTS (SELECT 1 FROM seasonal_shop_import i WHERE i.event=k.event AND i.sku=k.sku) ORDER BY price,sku", (event,))]
            s["dailyRules"] = self.store._daily_rules(c,event)
            s["audit"] = [{**dict(row), "body":json.loads(row["body"])} for row in c.execute(
                """SELECT revision,actor,operation,body,recorded FROM seasonal_admin_audit
                   WHERE event=? ORDER BY revision DESC LIMIT 15""", (event,))]
            return s

    def decoration_overview(self,event,now=None):
        from .seasonal_catalog import overview
        with self.store.transaction(write=False) as c:
            return self._state(c,event,self.store._local_date(now)) | overview(c,event)

    @staticmethod
    def _date(value):
        if not isinstance(value,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise SeasonalError("invalid_date")
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise SeasonalError("invalid_date") from None

    def apply(self, event, actor, operation, revision, data, now=None):
        if type(revision) is not int or not 0<=revision<2**53 or not isinstance(data,dict):
            raise SeasonalError("invalid_admin_request")
        day=self.store._local_date(now)
        with self.store.transaction() as c:
            previous=self._state(c,event,day)
            if revision!=previous["revision"]:
                raise SeasonalError("settings_changed")
            frozen=previous["state"] in ("settlement","archived")
            if operation in ("decoration-save","decoration-publish","tree-area"):
                if frozen:
                    raise SeasonalError("event_locked")
                from .seasonal_catalog import apply
                change=apply(c,event,operation,data)
            elif operation=="calendar":
                start,end=self._date(data.get("start")),self._date(data.get("end"))
                if start>end or (end-start).days>100:
                    raise SeasonalError("invalid_date_range")
                if frozen or previous["state"]=="active":
                    raise SeasonalError("calendar_locked")
                santa_table = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='seasonal_santa_round'").fetchone()
                if santa_table:
                    santa = c.execute("""SELECT draw_day,reveal_day FROM seasonal_santa_round
                        WHERE event=? AND state IN ('enrolling','drawn')""", (event,)).fetchone()
                    if santa and not start.isoformat() < santa["draw_day"] < santa["reveal_day"] <= end.isoformat():
                        raise SeasonalError("santa_calendar_conflict")
                c.execute("UPDATE seasonal_event SET start=?,end=? WHERE id=?",(start.isoformat(),end.isoformat(),event))
                change={"from":[previous["start"],previous["end"]],"to":[start.isoformat(),end.isoformat()]}
            elif operation=="transition":
                target=data.get("state")
                if not isinstance(target,str) or target not in STATES[previous["state"]]:
                    raise SeasonalError("invalid_transition")
                if target=="active" and not previous["start"]<=day<=previous["end"]:
                    raise SeasonalError("outside_event_window")
                c.execute("UPDATE seasonal_event SET state=? WHERE id=?",(target,event))
                change={"from":previous["state"],"to":target}
            elif operation=="catalog":
                if frozen:
                    raise SeasonalError("event_locked")
                sku = data.get("sku")
                fields = ("name", "rarity", "glyph", "price", "stock")
                if (not isinstance(sku,str) or not 1 <= len(sku) <= 64
                        or not set(data) <= {"sku", "expected_stock", *fields}
                        or not any(field in data for field in fields)
                        or ("expected_stock" in data and "stock" not in data)):
                    raise SeasonalError("invalid_catalog_item")
                row = c.execute("""SELECT name,rarity,glyph,price,stock FROM seasonal_catalog
                    WHERE event=? AND sku=?""", (event,sku)).fetchone()
                if row is None:
                    raise SeasonalError("item_not_found")
                if c.execute("SELECT 1 FROM seasonal_shop_import WHERE event=? AND sku=?",(event,sku)).fetchone():
                    raise SeasonalError("use_decoration_editor")
                old = dict(row)
                new_item = dict(old)
                for field in fields:
                    if field not in data:
                        continue
                    value = data[field]
                    if field == "price":
                        valid = type(value) is int and 1 <= value <= 100000
                    elif field == "stock":
                        valid = value is None or (type(value) is int and 0 <= value <= 100000)
                        if "expected_stock" in data:
                            expected = data["expected_stock"]
                            if expected is not None and (type(expected) is not int or not 0 <= expected <= 100000):
                                raise SeasonalError("invalid_catalog_item")
                            if expected != old["stock"]:
                                raise SeasonalError("catalog_stock_changed")
                    elif field == "rarity":
                        valid = isinstance(value,str) and value in RARITY_WEIGHTS
                    elif field == "name":
                        if isinstance(value,str):
                            value = unicodedata.normalize("NFC",value).strip(" ")
                        valid = (isinstance(value,str) and 1 <= len(value) <= 60 and value.isprintable()
                                 and not any(ch in value for ch in "@<>*`_|~[]\\"))
                    else:
                        # Single printable symbol with optional text/emoji style selector.
                        valid = (isinstance(value,str) and 1 <= len(value) <= 2
                                 and unicodedata.category(value[0]) == "So"
                                 and (len(value) == 1 or value[1] in ("\ufe0e","\ufe0f")))
                    if not valid:
                        raise SeasonalError("invalid_catalog_item")
                    new_item[field] = value
                if old == new_item:
                    return previous
                c.execute("""UPDATE seasonal_catalog SET name=?,rarity=?,glyph=?,price=?,stock=?
                    WHERE event=? AND sku=?""", (*(new_item[field] for field in fields),event,sku))
                changed = [field for field in fields if old[field] != new_item[field]]
                change = {"sku":sku, "from":{f:old[f] for f in changed}, "to":{f:new_item[f] for f in changed}}
            elif operation=="daily-rules":
                if frozen:
                    raise SeasonalError("event_locked")
                weights, daily, special = data.get("weights"), data.get("dailyCoins"), data.get("christmasCoins")
                if (set(data) != {"weights", "dailyCoins", "christmasCoins"}
                        or not isinstance(weights,dict) or set(weights) != set(RARITY_WEIGHTS)
                        or any(type(v) is not int or not 1 <= v <= 100 for v in weights.values())
                        or sum(weights.values()) != 100
                        or type(daily) is not int or type(special) is not int
                        or not 1 <= daily <= special <= 10000):
                    raise SeasonalError("invalid_daily_rules")
                old = self.store._daily_rules(c,event)
                # Canonical order keeps draw thresholds deterministic for equal settings.
                weights = {rarity:weights[rarity] for rarity in RARITY_WEIGHTS}
                updated = {"weights":weights, "dailyCoins":daily, "christmasCoins":special}
                if old == updated:
                    return previous
                c.execute("""INSERT INTO seasonal_daily_rule(event,weights,daily_coins,christmas_coins) VALUES(?,?,?,?)
                    ON CONFLICT(event) DO UPDATE SET weights=excluded.weights,daily_coins=excluded.daily_coins,
                    christmas_coins=excluded.christmas_coins""", (event,json.dumps(weights),daily,special))
                change = {"from":old, "to":updated}
            elif operation=="adjust":
                member,delta,reason=data.get("member"),data.get("delta"),data.get("reason")
                if previous["state"] not in ("active","settlement"):
                    raise SeasonalError("event_locked")
                if (not isinstance(member,str) or not re.fullmatch(r"[1-9][0-9]{16,19}",member)
                        or type(delta) is not int or not (-5000<=delta<=5000) or delta==0
                        or not isinstance(reason,str) or not 3<=len(reason.strip())<=160
                        or not reason.isprintable()):
                    raise SeasonalError("invalid_adjustment")
                balance=self.store._balance(c,event,member)+delta
                if balance<0:
                    raise SeasonalError("insufficient_flakes")
                c.execute("""INSERT INTO seasonal_wallet VALUES(?,?,?)
                    ON CONFLICT(event,member) DO UPDATE SET balance=excluded.balance""",(event,member,balance))
                change={"member":member,"delta":delta,"reason":reason.strip(),"balance":balance}
                c.execute("INSERT INTO seasonal_ledger VALUES(?,?,?,?,?,?,?)",
                    (event,member,"admin",str(revision+1),delta,json.dumps(change),datetime.now(timezone.utc).isoformat()))
            else:
                raise SeasonalError("unknown_admin_operation")
            new=revision+1
            c.execute("""INSERT INTO seasonal_admin_state VALUES(?,?)
                         ON CONFLICT(event) DO UPDATE SET revision=excluded.revision""",(event,new))
            c.execute("INSERT INTO seasonal_admin_audit VALUES(?,?,?,?,?,?)",
                      (event,new,actor,operation,json.dumps(change),datetime.now(timezone.utc).isoformat()))
            return self._state(c,event,day)
