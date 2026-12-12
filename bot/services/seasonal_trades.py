"""Private, opt-in item swaps. A proposal never reserves or moves inventory."""
from datetime import datetime, timedelta, timezone
import re

from .seasonal import SeasonalError


class SeasonalTrades:
    MAX_OPEN = 5
    MAX_PER_DAY = 8
    MAX_INBOX = 25

    def __init__(self, store):
        self.store=store

    def initialize(self):
        with self.store.transaction() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS seasonal_item_offer (
                id INTEGER PRIMARY KEY, event TEXT NOT NULL REFERENCES seasonal_event(id),
                sender TEXT NOT NULL, recipient TEXT NOT NULL,
                offered TEXT NOT NULL, requested TEXT NOT NULL,
                request TEXT NOT NULL, day TEXT NOT NULL, expires TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('pending','accepted','cancelled','declined')),
                decided TEXT, UNIQUE(event,sender,request),
                CHECK(sender<>recipient), CHECK(offered<>requested),
                FOREIGN KEY(event,offered) REFERENCES seasonal_catalog(event,sku),
                FOREIGN KEY(event,requested) REFERENCES seasonal_catalog(event,sku))""")
            c.execute("""CREATE INDEX IF NOT EXISTS seasonal_item_offer_sender
                ON seasonal_item_offer(event,sender,day,state,expires)""")
            c.execute("""CREATE INDEX IF NOT EXISTS seasonal_item_offer_recipient
                ON seasonal_item_offer(event,recipient,state,expires)""")
            c.execute("INSERT OR IGNORE INTO seasonal_schema_version VALUES(8)")

    @staticmethod
    def _clock(now):
        point=now or datetime.now(timezone.utc)
        if point.utcoffset() is None:
            raise ValueError("Timezone required")
        return point.astimezone(timezone.utc)

    @staticmethod
    def _key(value,pattern):
        return isinstance(value,str) and re.fullmatch(pattern,value) is not None

    @staticmethod
    def _display(conn,row,point,phase):
        data={key:row[key] for key in ("id","sender","recipient","offered","requested","state","expires")}
        names=dict(conn.execute("SELECT sku,name FROM seasonal_catalog WHERE event=? AND sku IN (?,?)",
                                (row["event"],row["offered"],row["requested"])))
        data["offered_name"]=names.get(row["offered"],row["offered"])
        data["requested_name"]=names.get(row["requested"],row["requested"])
        if data["state"]=="pending" and (row["expires"]<=point or phase in ("settlement","archived")):
            data["state"]="expired"
        return data

    @staticmethod
    def _available(conn,event,member,sku):
        row=conn.execute("""SELECT quantity-(
            SELECT COUNT(*) FROM seasonal_decoration d WHERE d.event=i.event AND d.member=i.member AND d.sku=i.sku)
            FROM seasonal_inventory i WHERE event=? AND member=? AND sku=?""",
            (event,member,sku)).fetchone()
        return bool(row and row[0]>0)

    @staticmethod
    def _take(conn,event,member,sku):
        changed=conn.execute("""UPDATE seasonal_inventory SET quantity=quantity-1
            WHERE event=? AND member=? AND sku=? AND quantity>(
                SELECT COUNT(*) FROM seasonal_decoration
                WHERE event=? AND member=? AND sku=?)
            """,(event,member,sku,event,member,sku)).rowcount
        if changed!=1:
            raise SeasonalError("trade_item_unavailable")

    def propose(self,event,sender,recipient,offered,requested,request,now=None):
        if sender==recipient:
            raise SeasonalError("trade_self")
        if (not self._key(offered,r"[a-z0-9-]{1,40}") or not self._key(requested,r"[a-z0-9-]{1,40}")
                or offered==requested or not self._key(request,r"[a-zA-Z0-9-]{8,100}")):
            raise SeasonalError("invalid_trade")
        point=self._clock(now)
        clock=point.isoformat()
        day=self.store._local_date(point)
        with self.store.transaction() as c:
            phase=self.store._event(c,event,day,require_active=True)
            prior=c.execute("SELECT * FROM seasonal_item_offer WHERE event=? AND sender=? AND request=?",
                            (event,sender,request)).fetchone()
            if prior:
                if tuple(prior[k] for k in ("recipient","offered","requested"))!=(recipient,offered,requested):
                    raise SeasonalError("trade_request_conflict")
                return self._display(c,prior,clock,phase)
            if not self._available(c,event,sender,offered):
                raise SeasonalError("trade_item_unavailable")
            if not c.execute("SELECT 1 FROM seasonal_catalog k LEFT JOIN seasonal_shop_import i USING(event,sku) WHERE k.event=? AND k.sku=? AND (i.sku IS NULL OR i.ever_published=1)",(event,requested)).fetchone():
                raise SeasonalError("item_not_found")
            if c.execute("""SELECT COUNT(*) FROM seasonal_item_offer
                    WHERE event=? AND sender=? AND day=?""",(event,sender,day)).fetchone()[0]>=self.MAX_PER_DAY:
                raise SeasonalError("trade_daily_limit")
            if c.execute("""SELECT COUNT(*) FROM seasonal_item_offer
                    WHERE event=? AND sender=? AND state='pending' AND expires>?""",
                    (event,sender,clock)).fetchone()[0]>=self.MAX_OPEN:
                raise SeasonalError("trade_open_limit")
            if c.execute("""SELECT COUNT(*) FROM seasonal_item_offer
                    WHERE event=? AND recipient=? AND state='pending' AND expires>?""",
                    (event,recipient,clock)).fetchone()[0]>=self.MAX_INBOX:
                raise SeasonalError("trade_inbox_limit")
            if c.execute("""SELECT 1 FROM seasonal_item_offer WHERE event=? AND sender=? AND recipient=?
                    AND offered=? AND requested=? AND state='pending' AND expires>?""",
                    (event,sender,recipient,offered,requested,clock)).fetchone():
                raise SeasonalError("trade_already_proposed")
            expires=(point+timedelta(hours=24)).isoformat()
            cur=c.execute("""INSERT INTO seasonal_item_offer(event,sender,recipient,offered,requested,request,day,expires,state)
                VALUES(?,?,?,?,?,?,?,?,'pending')""",(event,sender,recipient,offered,requested,request,day,expires))
            row=c.execute("SELECT * FROM seasonal_item_offer WHERE id=?",(cur.lastrowid,)).fetchone()
            return self._display(c,row,clock,phase)

    def view(self,event,member,now=None):
        point=self._clock(now)
        clock=point.isoformat()
        with self.store.transaction(write=False) as c:
            phase=self.store._event(c,event,self.store._local_date(point))
            incoming=c.execute("""SELECT * FROM seasonal_item_offer
                WHERE event=? AND recipient=?
                ORDER BY (state='pending' AND expires>?) DESC,id DESC LIMIT 25""",(event,member,clock)).fetchall()
            outgoing=c.execute("""SELECT * FROM seasonal_item_offer
                WHERE event=? AND sender=?
                ORDER BY (state='pending' AND expires>?) DESC,id DESC LIMIT 25""",(event,member,clock)).fetchall()
            return {"state":phase,"incoming":[self._display(c,r,clock,phase) for r in incoming],
                    "outgoing":[self._display(c,r,clock,phase) for r in outgoing]}

    def sender_for_accept(self,event,recipient,offer):
        """For live guild membership validation before attempting an acceptance."""
        if type(offer) is not int or not 0<offer<2**53:
            raise SeasonalError("invalid_trade")
        with self.store.transaction(write=False) as c:
            row=c.execute("SELECT sender FROM seasonal_item_offer WHERE event=? AND id=? AND recipient=?",
                          (event,offer,recipient)).fetchone()
            if row is None:
                raise SeasonalError("trade_not_found")
            return row["sender"]

    def decide(self,event,member,offer,action,now=None):
        if type(offer) is not int or not 0<offer<2**53 or not isinstance(action,str) or action not in ("accept","decline","cancel"):
            raise SeasonalError("invalid_trade")
        point=self._clock(now)
        clock=point.isoformat()
        state={"accept":"accepted","decline":"declined","cancel":"cancelled"}[action]
        with self.store.transaction() as c:
            phase=self.store._event(c,event,self.store._local_date(point))
            row=c.execute("SELECT * FROM seasonal_item_offer WHERE event=? AND id=?",(event,offer)).fetchone()
            # No implicit promotion, admin bypass, or existence disclosure.
            if row is None or row["sender" if action=="cancel" else "recipient"]!=member:
                raise SeasonalError("trade_not_found")
            if row["state"]==state:
                return self._display(c,row,clock,phase)
            if row["state"]!="pending" or row["expires"]<=clock or phase in ("settlement","archived"):
                raise SeasonalError("trade_closed")
            if action=="accept":
                if phase!="active":
                    raise SeasonalError("event_not_active")
                sender,recipient,offered,requested=(row[k] for k in ("sender","recipient","offered","requested"))
                self._take(c,event,sender,offered)
                self._take(c,event,recipient,requested)
                self.store._add_item(c,event,recipient,offered)
                self.store._add_item(c,event,sender,requested)
            c.execute("UPDATE seasonal_item_offer SET state=?,decided=? WHERE event=? AND id=?",
                      (state,clock,event,offer))
            updated=c.execute("SELECT * FROM seasonal_item_offer WHERE event=? AND id=?",(event,offer)).fetchone()
            return self._display(c,updated,clock,phase)
