"""Opt-in seasonal draw with private assignments and transactional gift escrow."""

from datetime import date
import re
from random import SystemRandom

from .seasonal import SeasonalError
from .seasonal_mail import TEMPLATES


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS seasonal_santa_round(
        event TEXT PRIMARY KEY REFERENCES seasonal_event(id), draw_day TEXT NOT NULL,
        reveal_day TEXT NOT NULL, state TEXT NOT NULL
            CHECK(state IN ('enrolling','drawn','complete','cancelled')),
        changed_by TEXT NOT NULL, changed_at TEXT NOT NULL, CHECK(draw_day < reveal_day))""",
    """CREATE TABLE IF NOT EXISTS seasonal_santa_participant(
        event TEXT NOT NULL REFERENCES seasonal_santa_round(event), member TEXT NOT NULL,
        PRIMARY KEY(event,member))""",
    """CREATE TABLE IF NOT EXISTS seasonal_santa_assignment(
        event TEXT NOT NULL, giver TEXT NOT NULL, recipient TEXT NOT NULL, sku TEXT,
        card TEXT, request TEXT, settled INTEGER NOT NULL DEFAULT 0 CHECK(settled IN (0,1)),
        PRIMARY KEY(event,giver), UNIQUE(event,recipient), CHECK(giver!=recipient),
        FOREIGN KEY(event,giver) REFERENCES seasonal_santa_participant(event,member),
        FOREIGN KEY(event,recipient) REFERENCES seasonal_santa_participant(event,member),
        FOREIGN KEY(event,sku) REFERENCES seasonal_catalog(event,sku))""",
    """CREATE TABLE IF NOT EXISTS seasonal_santa_audit(
        id INTEGER PRIMARY KEY, event TEXT NOT NULL REFERENCES seasonal_santa_round(event),
        actor TEXT NOT NULL, action TEXT NOT NULL, day TEXT NOT NULL)""",
)


class SeasonalSecretSanta:
    MAX_PARTICIPANTS = 1000

    def __init__(self, store):
        self.store = store

    def initialize(self):
        with self.store.transaction() as c:
            if not c.execute("SELECT 1 FROM seasonal_schema_version WHERE version=6").fetchone():
                for statement in SCHEMA:
                    c.execute(statement)
                c.execute("INSERT INTO seasonal_schema_version VALUES(6)")

    @staticmethod
    def _round(c, event):
        row = c.execute("SELECT * FROM seasonal_santa_round WHERE event=?", (event,)).fetchone()
        if not row:
            raise SeasonalError("santa_not_configured")
        return row

    @staticmethod
    def _audit(c, event, actor, action, day):
        c.execute("""INSERT INTO seasonal_santa_audit(event,actor,action,day)
            VALUES(?,?,?,?)""", (event, actor, action, day))

    @staticmethod
    def _dates(draw_day, reveal_day):
        try:
            if any(not isinstance(v, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", v)
                   for v in (draw_day, reveal_day)):
                raise ValueError
            return date.fromisoformat(draw_day), date.fromisoformat(reveal_day)
        except ValueError:
            raise SeasonalError("invalid_santa_dates") from None

    def configure(self, event, actor, draw_day, reveal_day, now=None):
        """Staff-only adapter must check permissions before calling."""
        draw, reveal = self._dates(draw_day, reveal_day)
        day = self.store._local_date(now)
        with self.store.transaction() as c:
            state = self.store._event(c, event, day)
            window = c.execute("SELECT start,end FROM seasonal_event WHERE id=?", (event,)).fetchone()
            if (state not in ("scheduled", "active", "draft")
                    or not max(date.fromisoformat(day), date.fromisoformat(window["start"])) < draw
                    or not draw < reveal <= date.fromisoformat(window["end"])):
                raise SeasonalError("invalid_santa_dates")
            old = c.execute("SELECT * FROM seasonal_santa_round WHERE event=?", (event,)).fetchone()
            if old:
                if old["state"] != "enrolling" or day >= old["draw_day"]:
                    raise SeasonalError("santa_calendar_locked")
                if (old["draw_day"], old["reveal_day"]) == (draw_day, reveal_day):
                    return
                if c.execute("SELECT 1 FROM seasonal_santa_participant WHERE event=?", (event,)).fetchone():
                    raise SeasonalError("santa_calendar_locked")
                c.execute("""UPDATE seasonal_santa_round SET draw_day=?,reveal_day=?,
                    changed_by=?,changed_at=? WHERE event=?""", (draw_day, reveal_day, actor, day, event))
            else:
                c.execute("INSERT INTO seasonal_santa_round VALUES(?,?,?,'enrolling',?,?)",
                          (event, draw_day, reveal_day, actor, day))
            self._audit(c, event, actor, "configured", day)

    def enroll(self, event, member, joining, now=None):
        if type(joining) is not bool:
            raise SeasonalError("invalid_santa_choice")
        day = self.store._local_date(now)
        with self.store.transaction() as c:
            state = self.store._event(c, event, day)
            obj = self._round(c, event)
            if obj["state"] != "enrolling" or day >= obj["draw_day"]:
                raise SeasonalError("santa_enrollment_closed")
            if joining and state not in ("scheduled", "active"):
                raise SeasonalError("event_not_active")
            if joining:
                if c.execute("SELECT 1 FROM seasonal_santa_participant WHERE event=? AND member=?",
                             (event, member)).fetchone():
                    return {"enrolled": True}
                if c.execute("SELECT COUNT(*) FROM seasonal_santa_participant WHERE event=?",
                             (event,)).fetchone()[0] >= self.MAX_PARTICIPANTS:
                    raise SeasonalError("santa_full")
                n = c.execute("INSERT INTO seasonal_santa_participant VALUES(?,?)", (event, member)).rowcount
            else:
                n = c.execute("DELETE FROM seasonal_santa_participant WHERE event=? AND member=?",
                              (event, member)).rowcount
            if n:
                self._audit(c, event, member, "joined" if joining else "withdrew", day)
            return {"enrolled": joining}

    def overview(self, event):
        """Staff sees dates and aggregate totals, never a pairing list."""
        with self.store.transaction(write=False) as c:
            obj = c.execute("SELECT * FROM seasonal_santa_round WHERE event=?", (event,)).fetchone()
            if not obj:
                return {"state": "not_configured", "participants": 0, "reserved": 0}
            p = c.execute("SELECT COUNT(*) FROM seasonal_santa_participant WHERE event=?", (event,)).fetchone()[0]
            r = c.execute("SELECT COUNT(*) FROM seasonal_santa_assignment WHERE event=? AND sku IS NOT NULL",
                          (event,)).fetchone()[0]
            return {"state": obj["state"], "draw_day": obj["draw_day"], "reveal_day": obj["reveal_day"],
                    "participants": p, "reserved": r}

    def status(self, event, member, now=None):
        """No list of members, other assignments, or inbound sender before reveal."""
        day = self.store._local_date(now)
        with self.store.transaction(write=False) as c:
            phase = self.store._event(c, event, day)
            obj = self._round(c, event)
            p = {"state": obj["state"], "draw_day": obj["draw_day"], "reveal_day": obj["reveal_day"],
                 "entry_open": obj["state"] == "enrolling" and day < obj["draw_day"] and phase in ("scheduled", "active"),
                 "gift_open": obj["state"] == "drawn" and day < obj["reveal_day"] and phase == "active",
                 "enrolled": bool(c.execute("SELECT 1 FROM seasonal_santa_participant WHERE event=? AND member=?",
                                            (event, member)).fetchone())}
            if obj["state"] in ("drawn", "complete"):
                sent = c.execute("""SELECT recipient,sku FROM seasonal_santa_assignment WHERE event=? AND giver=?""",
                                 (event, member)).fetchone()
                if sent:
                    p["recipient"] = sent["recipient"]
                    p["reserved"] = sent["sku"]
            if obj["state"] == "complete" and day >= obj["reveal_day"]:
                incoming = c.execute("""SELECT giver,sku,card FROM seasonal_santa_assignment
                    WHERE event=? AND recipient=? AND settled=1""", (event, member)).fetchone()
                if incoming:
                    p["received"] = dict(incoming)
                    p["received"]["card"] = TEMPLATES.get(incoming["card"])
            return p

    @staticmethod
    def _assign(members):
        shuffled = list(members)
        rng = SystemRandom()
        for _ in range(128):
            rng.shuffle(shuffled)
            if all(a != b for a, b in zip(members, shuffled)):
                return list(zip(members, shuffled))
        # Do not quietly substitute a biased fallback.
        raise SeasonalError("santa_draw_retry")

    def advance(self, event, now=None):
        """Single scheduled invocation; safe to retry or run concurrently."""
        day = self.store._local_date(now)
        with self.store.transaction() as c:
            state = self.store._event(c, event, day)
            obj = c.execute("SELECT * FROM seasonal_santa_round WHERE event=?", (event,)).fetchone()
            if not obj:
                return "not_configured"
            if obj["state"] == "enrolling" and day >= obj["draw_day"]:
                if state not in ("active", "settlement"):
                    return "enrolling"
                members = [r[0] for r in c.execute("""SELECT member FROM seasonal_santa_participant
                    WHERE event=? ORDER BY member""", (event,))]
                if len(members) < 2 or day >= obj["reveal_day"]:
                    self._finish(c, event, "cancelled", "timer", day)
                    return "cancelled"
                c.executemany("INSERT INTO seasonal_santa_assignment(event,giver,recipient) VALUES(?,?,?)",
                              [(event, giver, target) for giver, target in self._assign(members)])
                self._finish(c, event, "drawn", "timer", day)
                return "drawn"
            if obj["state"] == "drawn" and day >= obj["reveal_day"] and state in ("active", "settlement", "archived"):
                for r in c.execute("""SELECT recipient,sku FROM seasonal_santa_assignment
                    WHERE event=? AND sku IS NOT NULL AND settled=0""", (event,)).fetchall():
                    self.store._add_item(c, event, r["recipient"], r["sku"])
                c.execute("UPDATE seasonal_santa_assignment SET settled=1 WHERE event=?", (event,))
                self._finish(c, event, "complete", "timer", day)
                return "complete"
            return obj["state"]

    def _finish(self, c, event, state, actor, day):
        c.execute("UPDATE seasonal_santa_round SET state=?,changed_by=?,changed_at=? WHERE event=?",
                  (state, actor, day, event))
        self._audit(c, event, actor, state, day)

    def reserve(self, event, member, sku, card, request, now=None):
        if not isinstance(sku, str) or not re.fullmatch(r"[a-z0-9-]{1,40}", sku):
            raise SeasonalError("invalid_item")
        if card is not None and (not isinstance(card, str) or card not in TEMPLATES):
            raise SeasonalError("invalid_card_template")
        if not isinstance(request, str) or not 8 <= len(request) <= 100:
            raise SeasonalError("invalid_request_id")
        day = self.store._local_date(now)
        with self.store.transaction() as c:
            self.store._event(c, event, day, require_active=True)
            obj = self._round(c, event)
            if obj["state"] != "drawn" or day >= obj["reveal_day"]:
                raise SeasonalError("santa_gifts_closed")
            row = c.execute("SELECT * FROM seasonal_santa_assignment WHERE event=? AND giver=?",
                            (event, member)).fetchone()
            if not row:
                raise SeasonalError("santa_not_participant")
            if row["request"] is not None:
                if (row["request"], row["sku"], row["card"]) == (request, sku, card):
                    return {"sku": sku, "already_reserved": True}
                raise SeasonalError("santa_already_reserved")
            used = c.execute("SELECT COUNT(*) FROM seasonal_decoration WHERE event=? AND member=? AND sku=?",
                             (event, member, sku)).fetchone()[0]
            n = c.execute("""UPDATE seasonal_inventory SET quantity=quantity-1
                             WHERE event=? AND member=? AND sku=? AND quantity>?""",
                          (event, member, sku, used)).rowcount
            if n != 1:
                raise SeasonalError("ornament_unavailable")
            c.execute("""UPDATE seasonal_santa_assignment SET sku=?,card=?,request=?
                         WHERE event=? AND giver=?""", (sku, card, request, event, member))
            self._audit(c, event, member, "reserved", day)
            return {"sku": sku, "already_reserved": False}

    def cancel(self, event, actor, now=None):
        """Staff contingency. Refund every hold and do not redraw known pairs."""
        day = self.store._local_date(now)
        with self.store.transaction() as c:
            obj = self._round(c, event)
            if obj["state"] in ("cancelled", "complete"):
                return False
            if day >= obj["reveal_day"]:
                raise SeasonalError("santa_calendar_locked")
            for r in c.execute("""SELECT giver,sku FROM seasonal_santa_assignment
                WHERE event=? AND sku IS NOT NULL AND settled=0""", (event,)).fetchall():
                self.store._add_item(c, event, r["giver"], r["sku"])
            c.execute("UPDATE seasonal_santa_assignment SET settled=1 WHERE event=?", (event,))
            self._finish(c, event, "cancelled", actor, day)
            return True
