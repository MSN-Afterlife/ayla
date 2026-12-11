"""Opt-out seasonal cards with scheduled delivery and report-only staff access."""
import re
from datetime import date

from .seasonal import SeasonalError

TEMPLATES = {
    "neve": "Que seu Natal seja tranquilo e cheio de coisa boa. ❄️",
    "msn": "Você recebeu um toque de Natal! Feliz Natal do MSN. 🎄",
    "presente": "Passei pra deixar um pouco de espírito natalino aqui. 🎁",
}

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS seasonal_mail(
        id INTEGER PRIMARY KEY, event TEXT NOT NULL REFERENCES seasonal_event(id),
        sender TEXT NOT NULL, recipient TEXT NOT NULL, request TEXT NOT NULL,
        title TEXT NOT NULL, message TEXT NOT NULL, sent_day TEXT NOT NULL, delivery TEXT NOT NULL,
        anonymous INTEGER NOT NULL CHECK(anonymous IN (0,1)),
        hidden INTEGER NOT NULL DEFAULT 0 CHECK(hidden IN (0,1)), CHECK(sender!=recipient),
        UNIQUE(event,sender,request))""",
    """CREATE TABLE IF NOT EXISTS seasonal_mail_settings(
        event TEXT NOT NULL REFERENCES seasonal_event(id), member TEXT NOT NULL,
        enabled INTEGER NOT NULL CHECK(enabled IN (0,1)), PRIMARY KEY(event,member))""",
    """CREATE TABLE IF NOT EXISTS seasonal_mail_reports(
        card INTEGER PRIMARY KEY REFERENCES seasonal_mail(id), reporter TEXT NOT NULL,
        reported TEXT NOT NULL, resolution TEXT, moderator TEXT, resolved TEXT)""",
    """CREATE INDEX IF NOT EXISTS seasonal_mail_recipient ON seasonal_mail(event,recipient,delivery)""",
    """CREATE INDEX IF NOT EXISTS seasonal_mail_sender ON seasonal_mail(event,sender,sent_day)""",
)


class SeasonalMail:
    def __init__(self, store):
        self.store=store

    def initialize(self):
        with self.store.transaction() as c:
            if c.execute("SELECT 1 FROM seasonal_schema_version WHERE version=5").fetchone():
                return
            for statement in SCHEMA:
                c.execute(statement)
            c.execute("INSERT INTO seasonal_schema_version VALUES(5)")

    def preferences(self,event,member,enabled=None,now=None):
        with self.store.transaction(write=enabled is not None) as c:
            self.store._event(c,event,self.store._local_date(now))
            if enabled is not None:
                if type(enabled) is not bool:
                    raise SeasonalError("invalid_mail_choice")
                c.execute("""INSERT INTO seasonal_mail_settings VALUES(?,?,?) ON CONFLICT(event,member)
                    DO UPDATE SET enabled=excluded.enabled""",(event,member,int(enabled)))
            row=c.execute("SELECT enabled FROM seasonal_mail_settings WHERE event=? AND member=?",(event,member)).fetchone()
            return {"mail_enabled":bool(row[0]) if row else True}

    def send(self,event,sender,recipient,template,message,delivery,anonymous,request,now=None):
        if sender==recipient:
            raise SeasonalError("self_card")
        if not isinstance(template,str) or template not in TEMPLATES:
            raise SeasonalError("invalid_card_template")
        if not isinstance(request,str) or not 8<=len(request)<=100:
            raise SeasonalError("invalid_request_id")
        if message is None or message=="":
            message=TEMPLATES[template]
        elif (not isinstance(message,str) or not 1<=len(message.strip())<=280 or not message.isprintable()
              or re.search(r"@|https?\s*:|www\.|discord\s*\.\s*gg|[0-9][0-9 .()+-]{8,}[0-9]",message,re.I)):
            raise SeasonalError("invalid_card_message")
        day=self.store._local_date(now)
        delivery = day if delivery is None else delivery
        try:
            if not isinstance(delivery,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",delivery):
                raise ValueError
            date.fromisoformat(delivery)
        except ValueError:
            raise SeasonalError("invalid_card_date") from None
        anonymous=anonymous is True
        with self.store.transaction() as c:
            self.store._event(c,event,day,require_active=True)
            end=c.execute("SELECT end FROM seasonal_event WHERE id=?",(event,)).fetchone()[0]
            if not day<=delivery<=end:
                raise SeasonalError("invalid_card_date")
            entry=c.execute("""SELECT id,recipient,title,message,delivery,anonymous FROM seasonal_mail
                WHERE event=? AND sender=? AND request=?""",(event,sender,request)).fetchone()
            if entry:
                if (entry["recipient"],entry["title"],entry["message"],entry["delivery"],bool(entry["anonymous"]))!=(recipient,template,message.strip(),delivery,anonymous):
                    raise SeasonalError("request_conflict")
                return {"scheduled_for":delivery,"already_sent":True}
            allow=c.execute("SELECT enabled FROM seasonal_mail_settings WHERE event=? AND member=?",(event,recipient)).fetchone()
            if allow and not allow[0]:
                raise SeasonalError("mail_unavailable")
            if c.execute("SELECT COUNT(*) FROM seasonal_mail WHERE event=? AND sender=? AND sent_day=?",(event,sender,day)).fetchone()[0]>=3:
                raise SeasonalError("card_daily_limit")
            c.execute("""INSERT INTO seasonal_mail(event,sender,recipient,request,title,message,sent_day,delivery,anonymous)
                VALUES(?,?,?,?,?,?,?,?,?)""",(event,sender,recipient,request,template,message.strip(),day,delivery,int(anonymous)))
            return {"scheduled_for":delivery,"already_sent":False}

    def inbox(self,event,recipient,now=None):
        day=self.store._local_date(now)
        with self.store.transaction(write=False) as c:
            self.store._event(c,event,day)
            rows=c.execute("""SELECT id,sender,title,message,delivery,anonymous FROM seasonal_mail
                WHERE event=? AND recipient=? AND delivery<=? AND hidden=0
                ORDER BY delivery DESC,id DESC LIMIT 30""",(event,recipient,day))
            return {"cards":[{"id":r["id"],"sender":None if r["anonymous"] else r["sender"],
                "template":r["title"],"message":r["message"],"delivery":r["delivery"]} for r in rows]}

    def report(self,event,recipient,card,now=None):
        if type(card) is not int or not 1<=card<2**53:
            raise SeasonalError("card_not_found")
        day=self.store._local_date(now)
        with self.store.transaction() as c:
            self.store._event(c,event,day)
            row=c.execute("SELECT 1 FROM seasonal_mail WHERE event=? AND id=? AND recipient=? AND delivery<=?",
                          (event,card,recipient,day)).fetchone()
            if row is None:
                raise SeasonalError("card_not_found")
            n=c.execute("INSERT OR IGNORE INTO seasonal_mail_reports(card,reporter,reported) VALUES(?,?,?)",
                        (card,recipient,day)).rowcount
            c.execute("UPDATE seasonal_mail SET hidden=1 WHERE event=? AND id=?",(event,card))
            return {"new_report":n==1}

    def reports(self,event,now=None):
        with self.store.transaction(write=False) as c:
            self.store._event(c,event,self.store._local_date(now))
            rows=c.execute("""SELECT c.id,c.sender,c.recipient,c.title,c.message,c.delivery,r.reported
                FROM seasonal_mail_reports r JOIN seasonal_mail c ON c.id=r.card
                WHERE c.event=? AND r.resolution IS NULL ORDER BY r.card DESC LIMIT 25""",(event,))
            return {"reports":[dict(r) for r in rows]}

    def resolve(self,event,actor,card,action,now=None):
        if action not in ("remove","restore") or type(card) is not int or not 1<=card<2**53:
            raise SeasonalError("invalid_resolution")
        day=self.store._local_date(now)
        with self.store.transaction() as c:
            self.store._event(c,event,day)
            n=c.execute("""UPDATE seasonal_mail_reports SET resolution=?,moderator=?,resolved=?
                WHERE card=? AND resolution IS NULL AND EXISTS(SELECT 1 FROM seasonal_mail WHERE id=? AND event=?)""",
                (action,actor,day,card,card,event)).rowcount
            if n!=1:
                raise SeasonalError("report_not_found")
            if action=="restore":
                c.execute("UPDATE seasonal_mail SET hidden=0 WHERE event=? AND id=?",(event,card))
            return {"resolved":True}
