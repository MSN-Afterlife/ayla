"""Seasonal ranking, voting and direct gifts; does not access regular economy."""
from .seasonal import SeasonalError
from .seasonal_gift_schedule import SeasonalGiftSchedule

DDL = (
    """CREATE TABLE IF NOT EXISTS seasonal_vote(
        event TEXT NOT NULL REFERENCES seasonal_event(id), voter TEXT NOT NULL,
        candidate TEXT NOT NULL, recorded_day TEXT NOT NULL,
        CHECK(voter != candidate), PRIMARY KEY(event,voter,candidate))""",
    """CREATE TABLE IF NOT EXISTS seasonal_gift(
        event TEXT NOT NULL REFERENCES seasonal_event(id), sender TEXT NOT NULL,
        recipient TEXT NOT NULL, sku TEXT NOT NULL, request TEXT NOT NULL,
        recorded_day TEXT NOT NULL, anonymous INTEGER NOT NULL CHECK(anonymous IN (0,1)),
        CHECK(sender != recipient), PRIMARY KEY(event,sender,request),
        FOREIGN KEY(event,sku) REFERENCES seasonal_catalog(event,sku))""",
    """CREATE INDEX IF NOT EXISTS seasonal_gift_daily
        ON seasonal_gift(event,sender,recorded_day)""",
    """CREATE INDEX IF NOT EXISTS seasonal_gift_inbox
        ON seasonal_gift(event,recipient,recorded_day)""",
)


class SeasonalSocial:
    def __init__(self, seasonal):
        self.store = seasonal

    def initialize(self):
        with self.store.transaction() as c:
            if not c.execute("SELECT 1 FROM seasonal_schema_version WHERE version=3").fetchone():
                for statement in DDL:
                    c.execute(statement)
                c.execute("INSERT INTO seasonal_schema_version VALUES(3)")
        SeasonalGiftSchedule(self.store).initialize()

    def vote(self, event, voter, candidate, now=None):
        if voter == candidate:
            raise SeasonalError("self_vote")
        day = self.store._local_date(now)
        with self.store.transaction() as c:
            self.store._event(c, event, day, require_active=True)
            if not c.execute("SELECT 1 FROM seasonal_ledger WHERE event=? AND member=? AND source='daily'",
                             (event, voter)).fetchone():
                raise SeasonalError("participation_required")
            if not c.execute("SELECT 1 FROM seasonal_decoration WHERE event=? AND owner=?",
                             (event, candidate)).fetchone():
                raise SeasonalError("candidate_tree_empty")
            inserted = c.execute(
                "INSERT OR IGNORE INTO seasonal_vote VALUES(?,?,?,?)", (event, voter, candidate, day)
            ).rowcount
            return {"counted": inserted == 1}

    def gift(self, event, sender, recipient, sku, request, anonymous_gift=False, now=None):
        if sender == recipient:
            raise SeasonalError("self_gift")
        if not isinstance(request, str) or not 8 <= len(request) <= 100:
            raise SeasonalError("invalid_request_id")
        day = self.store._local_date(now)
        anonymous = anonymous_gift is True
        with self.store.transaction() as c:
            self.store._event(c, event, day, require_active=True)
            if c.execute("SELECT 1 FROM seasonal_gift_schedule WHERE event=? AND sender=? AND request=?",
                         (event,sender,request)).fetchone():
                raise SeasonalError("request_conflict")
            prior = c.execute("SELECT recipient,sku,anonymous FROM seasonal_gift WHERE event=? AND sender=? AND request=?",
                              (event, sender, request)).fetchone()
            if prior is not None:
                if (prior["recipient"], prior["sku"], bool(prior["anonymous"])) != (recipient, sku, anonymous):
                    raise SeasonalError("request_conflict")
                return {"sku": sku, "already_sent": True}
            count = SeasonalGiftSchedule._count(c,event,sender,day)
            if count >= 5:
                raise SeasonalError("gift_daily_limit")
            used = c.execute("SELECT COUNT(*) FROM seasonal_decoration WHERE event=? AND member=? AND sku=?",
                             (event, sender, sku)).fetchone()[0]
            n = c.execute("""UPDATE seasonal_inventory SET quantity=quantity-1
                             WHERE event=? AND member=? AND sku=? AND quantity>?""",
                          (event, sender, sku, used)).rowcount
            if n != 1:
                raise SeasonalError("ornament_unavailable")
            self.store._add_item(c, event, recipient, sku)
            c.execute("INSERT INTO seasonal_gift VALUES(?,?,?,?,?,?,?)",
                      (event, sender, recipient, sku, request, day, int(anonymous)))
            return {"sku": sku, "already_sent": False}

    def inbox(self, event, member, now=None):
        with self.store.transaction(write=False) as c:
            self.store._event(c, event, self.store._local_date(now))
            return {"gifts": [
                {"sku": r["sku"], "name": r["name"], "glyph": r["glyph"], "day": r["recorded_day"],
                 "sender": None if r["anonymous"] else r["sender"]}
                for r in c.execute("""SELECT g.*,k.name,k.glyph FROM seasonal_gift g JOIN seasonal_catalog k
                    ON k.event=g.event AND k.sku=g.sku WHERE g.event=? AND g.recipient=?
                    ORDER BY g.rowid DESC LIMIT 20""", (event, member))
            ]}

    def ranking(self, event, now=None):
        with self.store.transaction(write=False) as c:
            state = self.store._event(c, event, self.store._local_date(now))
            collectors = c.execute("""SELECT member,COUNT(DISTINCT json_extract(result,'$.item.sku')) AS score
                FROM seasonal_ledger WHERE event=? AND source IN ('daily','purchase')
                GROUP BY member ORDER BY score DESC,member LIMIT 10""", (event,))
            decorators = c.execute("""SELECT candidate AS member,COUNT(*) AS score
                FROM seasonal_vote WHERE event=? AND EXISTS(
                    SELECT 1 FROM seasonal_decoration d WHERE d.event=seasonal_vote.event AND d.owner=candidate)
                GROUP BY candidate ORDER BY score DESC,member LIMIT 10""", (event,))
            spirit = c.execute("""WITH activity(member,kind,target) AS (
                SELECT member,'daily',request FROM seasonal_ledger WHERE event=? AND source='daily'
                UNION
                SELECT sender,'gift',recipient FROM seasonal_gift WHERE event=?)
                SELECT member,COUNT(*) AS score FROM activity GROUP BY member
                ORDER BY score DESC,member LIMIT 10""", (event,event))
            return {"state":state,"collector":[dict(r) for r in collectors],
                    "decorator":[dict(r) for r in decorators],"spirit":[dict(r) for r in spirit]}
