"""Small opt-in daily bonuses, with evidence and rewards in the seasonal ledger."""
from .seasonal import SeasonalError

# Keep payouts fixed server-side. No points, targets, or timestamps come from players.
MISSIONS = {
    "presente": ("Abra o presente de hoje", "daily", 10),
    "decorar": ("Coloque um enfeite na sua árvore hoje", "activity:decorate", 30),
}
DECORATION_SOURCE = "activity:decorate"


class SeasonalMissions:
    def __init__(self, store):
        self.store = store

    def _status(self, conn, event, member, day, state):
        entries = []
        for mission, (label, evidence, reward) in MISSIONS.items():
            complete = self.store._previous(conn, event, member, evidence, day) is not None
            claimed = self.store._previous(conn, event, member, "mission:" + mission, day) is not None
            entries.append({"id": mission, "label": label, "reward": reward,
                            "complete": complete, "claimed": claimed})
        return {"state": state, "day": day, "missions": entries,
                "balance": self.store._balance(conn, event, member)}

    def status(self, event, member, now=None):
        day = self.store._local_date(now)
        with self.store.transaction(write=False) as conn:
            state = self.store._event(conn, event, day)
            return self._status(conn, event, member, day, state)

    def claim(self, event, member, mission, expected_day=None, now=None):
        if not isinstance(mission, str) or mission not in MISSIONS:
            raise SeasonalError("invalid_mission")
        day = self.store._local_date(now)
        if expected_day is not None and expected_day != day:
            raise SeasonalError("mission_day_changed")
        source = "mission:" + mission
        with self.store.transaction() as conn:
            state = self.store._event(conn, event, day, require_active=True)
            old = self.store._previous(conn, event, member, source, day)
            if old is not None:
                return {**self._status(conn, event, member, day, state),
                        "awarded": 0, "already_claimed": True}
            _, evidence, reward = MISSIONS[mission]
            if self.store._previous(conn, event, member, evidence, day) is None:
                raise SeasonalError("mission_incomplete")
            conn.execute("""INSERT INTO seasonal_wallet VALUES(?,?,?)
                ON CONFLICT(event,member) DO UPDATE SET balance=balance+excluded.balance""",
                (event,member,reward))
            self.store._record(conn,event,member,source,day,reward,{"mission":mission,"reward":reward})
            return {**self._status(conn, event, member, day, state),
                    "awarded": reward, "already_claimed": False}
