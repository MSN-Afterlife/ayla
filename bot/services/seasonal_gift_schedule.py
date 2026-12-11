"""Reserved seasonal item gifts, with atomic delivery and refund."""
import asyncio
from datetime import date

import discord

from .seasonal import SeasonalError


class SeasonalGiftSchedule:
    def __init__(self, store):
        self.store = store

    def initialize(self):
        with self.store.transaction() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS seasonal_gift_schedule(
                event TEXT NOT NULL REFERENCES seasonal_event(id),
                sender TEXT NOT NULL, recipient TEXT NOT NULL, sku TEXT NOT NULL,
                request TEXT NOT NULL, sent_day TEXT NOT NULL, deliver_day TEXT NOT NULL,
                anonymous INTEGER NOT NULL CHECK(anonymous IN (0,1)),
                state TEXT NOT NULL CHECK(state IN ('scheduled','delivered','refunded','cancelled')),
                handled_day TEXT,
                CHECK(sender<>recipient), PRIMARY KEY(event,sender,request),
                FOREIGN KEY(event,sku) REFERENCES seasonal_catalog(event,sku))""")
            c.execute("""CREATE INDEX IF NOT EXISTS seasonal_scheduled_gift_due
                ON seasonal_gift_schedule(event,state,deliver_day)""")
            c.execute("""CREATE INDEX IF NOT EXISTS seasonal_scheduled_gift_cap
                ON seasonal_gift_schedule(event,sender,sent_day)""")

    @staticmethod
    def _count(c, event, sender, day):
        # Delivered schedules also have inbox rows; never charge a rate slot twice.
        return c.execute("""SELECT
            (SELECT COUNT(*) FROM seasonal_gift g WHERE g.event=? AND g.sender=? AND g.recorded_day=?
             AND NOT EXISTS (SELECT 1 FROM seasonal_gift_schedule q
              WHERE q.event=g.event AND q.sender=g.sender AND q.request=g.request))
            + (SELECT COUNT(*) FROM seasonal_gift_schedule WHERE event=? AND sender=? AND sent_day=?)""",
                         (event,sender,day,event,sender,day)).fetchone()[0]

    def reserve(self, event, sender, recipient, sku, request, deliver_day, anonymous=False, now=None):
        if sender == recipient:
            raise SeasonalError("self_gift")
        if not isinstance(request,str) or not 8 <= len(request) <= 100:
            raise SeasonalError("invalid_request_id")
        try:
            if not isinstance(deliver_day,str) or date.fromisoformat(deliver_day).isoformat()!=deliver_day:
                raise ValueError
        except ValueError:
            raise SeasonalError("invalid_delivery_day") from None
        today=self.store._local_date(now)
        private=int(anonymous is True)
        with self.store.transaction() as c:
            prior=c.execute("""SELECT recipient,sku,anonymous,deliver_day,state
                FROM seasonal_gift_schedule WHERE event=? AND sender=? AND request=?""",
                            (event,sender,request)).fetchone()
            if prior:
                if (prior["recipient"],prior["sku"],prior["anonymous"],prior["deliver_day"]) != (
                        recipient,sku,private,deliver_day):
                    raise SeasonalError("request_conflict")
                return {"sku":sku,"day":deliver_day,"state":prior["state"],"already_scheduled":True}
            self.store._event(c,event,today,require_active=True)
            end=c.execute("SELECT end FROM seasonal_event WHERE id=?", (event,)).fetchone()[0]
            if not today < deliver_day <= end:
                raise SeasonalError("invalid_delivery_day")
            if c.execute("SELECT 1 FROM seasonal_gift WHERE event=? AND sender=? AND request=?",
                         (event,sender,request)).fetchone():
                raise SeasonalError("request_conflict")
            if self._count(c,event,sender,today)>=5:
                raise SeasonalError("gift_daily_limit")
            if c.execute("""SELECT COUNT(*) FROM seasonal_gift_schedule
                         WHERE event=? AND sender=? AND state='scheduled'""",(event,sender)).fetchone()[0]>=10:
                raise SeasonalError("gift_queue_limit")
            used=c.execute("""SELECT COUNT(*) FROM seasonal_decoration
                WHERE event=? AND member=? AND sku=?""",(event,sender,sku)).fetchone()[0]
            if c.execute("""UPDATE seasonal_inventory SET quantity=quantity-1
                WHERE event=? AND member=? AND sku=? AND quantity>?""",(event,sender,sku,used)).rowcount!=1:
                raise SeasonalError("ornament_unavailable")
            c.execute("""INSERT INTO seasonal_gift_schedule VALUES(?,?,?,?,?,?,?,?,'scheduled',NULL)""",
                      (event,sender,recipient,sku,request,today,deliver_day,private))
            return {"sku":sku,"day":deliver_day,"state":"scheduled","already_scheduled":False}

    def outgoing(self, event, sender, now=None):
        with self.store.transaction(write=False) as c:
            self.store._event(c,event,self.store._local_date(now))
            return [dict(row) for row in c.execute("""SELECT q.request,q.recipient,q.sku,q.state,q.deliver_day,q.anonymous,k.name
                FROM seasonal_gift_schedule q JOIN seasonal_catalog k ON k.event=q.event AND k.sku=q.sku
                WHERE q.event=? AND q.sender=?
                ORDER BY q.rowid DESC LIMIT 30""", (event,sender))]

    def due(self, event, now=None):
        today=self.store._local_date(now)
        with self.store.transaction(write=False) as c:
            self.store._event(c,event,today)
            return [dict(row) for row in c.execute("""SELECT q.sender,q.recipient,q.request,
                  (q.deliver_day>e.end OR e.state IN ('settlement','archived')) AS must_refund
                FROM seasonal_gift_schedule q JOIN seasonal_event e ON e.id=q.event
                WHERE q.event=? AND q.state='scheduled' AND (q.deliver_day<=? OR e.state IN ('settlement','archived'))
                ORDER BY q.deliver_day,q.rowid LIMIT 100""", (event,today))]

    async def deliver_due(self, event, guild, now=None):
        rows = await asyncio.to_thread(self.due,event,now)
        completed = 0
        for row in rows:
            if row["must_refund"]:
                eligible = False
            else:
                try:
                    member = await guild.fetch_member(int(row["recipient"]))
                except discord.NotFound:
                    eligible = False
                except discord.HTTPException:
                    # A transient Discord failure leaves the escrow untouched.
                    continue
                else:
                    eligible = not member.bot
            ok = await asyncio.to_thread(self.settle,event,row["sender"],row["request"],eligible=eligible,now=now)
            completed += bool(ok)
        return completed

    def settle(self, event, sender, request, *, eligible, now=None):
        if type(eligible) is not bool:
            raise ValueError("Membership check required")
        today=self.store._local_date(now)
        with self.store.transaction() as c:
            row=c.execute("""SELECT q.*,e.state AS configured_state,e.end AS event_end
                FROM seasonal_gift_schedule q JOIN seasonal_event e ON e.id=q.event
                WHERE q.event=? AND q.sender=? AND q.request=?""",(event,sender,request)).fetchone()
            if not row or row["state"]!="scheduled":
                return False
            closed=row["configured_state"] in ("settlement","archived")
            if not closed and row["deliver_day"]>today:
                return False
            deliver=not closed and eligible and row["deliver_day"]<=today and row["deliver_day"]<=row["event_end"]
            if deliver:
                self.store._add_item(c,event,row["recipient"],row["sku"])
                c.execute("INSERT INTO seasonal_gift VALUES(?,?,?,?,?,?,?)",
                          (event,sender,row["recipient"],row["sku"],request,today,row["anonymous"]))
            else:
                self.store._add_item(c,event,sender,row["sku"])
            c.execute("""UPDATE seasonal_gift_schedule SET state=?,handled_day=?
                    WHERE event=? AND sender=? AND request=?""",
                      ("delivered" if deliver else "refunded",today,event,sender,request))
            return True

    def cancel(self, event, sender, request, now=None):
        today=self.store._local_date(now)
        with self.store.transaction() as c:
            row=c.execute("""SELECT sku,state,deliver_day FROM seasonal_gift_schedule
                         WHERE event=? AND sender=? AND request=?""",(event,sender,request)).fetchone()
            if not row:
                raise SeasonalError("gift_not_found")
            if row["state"]=="cancelled":
                return {"state":"cancelled","already_cancelled":True}
            if row["state"]!="scheduled" or row["deliver_day"]<=today:
                raise SeasonalError("gift_already_processed")
            self.store._add_item(c,event,sender,row["sku"])
            c.execute("""UPDATE seasonal_gift_schedule SET state='cancelled',handled_day=?
                WHERE event=? AND sender=? AND request=?""",(today,event,sender,request))
            return {"state":"cancelled","already_cancelled":False}
