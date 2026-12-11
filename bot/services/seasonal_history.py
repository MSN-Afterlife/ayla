"""Member's bounded, private view of the seasonal currency ledger."""
from datetime import datetime

from .seasonal import BRASILIA

LABELS = {
    "daily": "Presente diário",
    "purchase": "Compra na loja",
    "mission:presente": "Missão: abrir presente",
    "mission:decorar": "Missão: decorar árvore",
    "admin": "Ajuste da moderação",
}


class SeasonalHistory:
    def __init__(self, store):
        self.store = store

    def read(self, event, member, now=None):
        day = self.store._local_date(now)
        with self.store.transaction(write=False) as c:
            self.store._event(c,event,day)
            rows=c.execute("""SELECT source,delta,recorded FROM seasonal_ledger
                WHERE event=? AND member=? AND delta<>0 ORDER BY rowid DESC LIMIT 20""", (event,member))
            entries=[]
            for row in rows:
                recorded=datetime.fromisoformat(row["recorded"]).astimezone(BRASILIA).date().isoformat()
                entries.append({"day":recorded, "amount":row["delta"],
                                "label":LABELS.get(row["source"],"Movimentação do evento")})
            return {"entries":entries, "balance":self.store._balance(c,event,member)}
