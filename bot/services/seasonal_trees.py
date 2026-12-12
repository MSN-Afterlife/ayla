from unicodedata import category, normalize

"""Versioned tree editor sharing the seasonal inventory transaction."""
from .seasonal import SeasonalError
from .seasonal_missions import DECORATION_SOURCE

PALETTE = ("esmeralda", "neve", "aurora", "rosa", "azul")
ZONES = ("topo", "meio", "base")
MIGRATION = (
    """CREATE TABLE IF NOT EXISTS seasonal_tree(
        event TEXT NOT NULL REFERENCES seasonal_event(id), owner TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 0, topo TEXT NOT NULL DEFAULT 'esmeralda',
        meio TEXT NOT NULL DEFAULT 'esmeralda', base TEXT NOT NULL DEFAULT 'esmeralda',
        PRIMARY KEY(event,owner))""",
    """CREATE TABLE IF NOT EXISTS seasonal_decoration(
        event TEXT NOT NULL, owner TEXT NOT NULL, row INTEGER NOT NULL, col INTEGER NOT NULL,
        member TEXT NOT NULL, sku TEXT NOT NULL,
        PRIMARY KEY(event,owner,row,col),
        FOREIGN KEY(event,owner) REFERENCES seasonal_tree(event,owner),
        FOREIGN KEY(event,member,sku) REFERENCES seasonal_inventory(event,member,sku))""",
    """CREATE INDEX IF NOT EXISTS seasonal_decoration_inventory
       ON seasonal_decoration(event,member,sku)""",
)
GLOBAL = "global"
# Existing branch coordinates never move. These stable rows share the same
# inventory, atomic revision, and ownership as branches. The layout uses
# the same coordinates on the site and Discord snapshots.
SCENE = (
    (102, "sky", "No ar",
     ((154,181),(282,107),(678,107),(806,181)),
     ((104,237),(188,162),(282,98),(372,48),(588,48),(678,98),(772,162),(856,237))),
    (103, "crown", "Ponteira", ((480,39),), ((480,39),)),
    (101, "garland", "Festões", ((480,375),(480,540)), ((480,254),(480,397),(480,540))),
    (100, "ground", "Pé da árvore", tuple((x,676) for x in range(288,673,96)),
     tuple((x,676) for x in range(144,817,84))),
)
GARLAND_WIDTH = {254:110, 375:180, 397:194, 540:272}


def scene_areas(owner):
    return [{"row": row, "id": area, "label": label, "points": global_ if owner == GLOBAL else own}
            for row, area, label, own, global_ in SCENE]



class SeasonalTrees:
    def __init__(self, seasonal):
        self.seasonal = seasonal

    def initialize(self):
        with self.seasonal.transaction() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS seasonal_schema_version(
                        version INTEGER PRIMARY KEY)""")
            if not c.execute("SELECT 1 FROM seasonal_schema_version WHERE version=2").fetchone():
                for sql in MIGRATION:
                    c.execute(sql)
                c.execute("INSERT INTO seasonal_schema_version VALUES(2)")
            c.execute("""CREATE TABLE IF NOT EXISTS seasonal_tree_name(
                        event TEXT NOT NULL, owner TEXT NOT NULL, name TEXT NOT NULL,
                        PRIMARY KEY(event,owner), FOREIGN KEY(event,owner) REFERENCES seasonal_tree(event,owner))""")

    @staticmethod
    def width(owner, row):
        return row * 2 + 1 if owner == GLOBAL else row + 1

    @classmethod
    def location(cls, owner, row, col):
        height = 30 if owner == GLOBAL else 12
        if type(row) is int and type(col) is int:
            if 0 <= row < height and 0 <= col < cls.width(owner, row):
                return
            if any(row == area["row"] and 0 <= col < len(area["points"]) for area in scene_areas(owner)):
                return
        raise SeasonalError("invalid_tree_position")

    def _snapshot(self, c, event, owner, viewer, state):
        from .seasonal_catalog import AREAS, area_enabled
        settings = {area:area_enabled(c,event,owner,area) for area in AREAS}
        tree = c.execute("SELECT * FROM seasonal_tree WHERE event=? AND owner=?", (event, owner)).fetchone()
        placements = c.execute(
            """SELECT d.row, d.col, d.sku, d.member, k.name, k.glyph
            FROM seasonal_decoration d JOIN seasonal_catalog k ON k.event=d.event AND k.sku=d.sku
            WHERE d.event=? AND d.owner=? ORDER BY d.row,d.col""", (event, owner),
        )
        height = 30 if owner == GLOBAL else 12
        areas = scene_areas(owner)
        title = None if owner == GLOBAL else c.execute(
            "SELECT name FROM seasonal_tree_name WHERE event=? AND owner=?", (event,owner)).fetchone()
        assets={r["sku"]:r["image"] for r in c.execute("""SELECT sku,image FROM seasonal_shop_import
                 WHERE event=? AND image IS NOT NULL AND sku IN
                 (SELECT sku FROM seasonal_decoration WHERE event=? AND owner=?)""",(event,event,owner))}
        branch_items, scene_items = [], []
        for r in placements:
            item = {"row": r["row"], "col": r["col"], "sku": r["sku"], "name": r["name"],
                    "glyph": r["glyph"], "mine": r["member"] == viewer}
            (branch_items if r["row"] < height else scene_items).append(item)
        return {
            "scope": "global" if owner == GLOBAL else "personal",
            "state": state, "revision": tree["version"] if tree else 0,
            "height": height,
            "name": title["name"] if title else None,
            "colors": {zone: tree[zone] if tree else "esmeralda" for zone in ZONES},
            "placements": branch_items,
            "areaSettings": settings,
            "assets": assets,
            "areas": areas,
            "scene": scene_items,
        }

    def read(self, event, viewer, owner, now=None):
        with self.seasonal.transaction(write=False) as c:
            state = self.seasonal._event(c, event, self.seasonal._local_date(now))
            return self._snapshot(c, event, owner, viewer, state)

    def change(self, event, member, owner, operation, revision, *, row=None, col=None, sku=None,
               zone=None, color=None, name=None, now=None):
        if owner not in (member, GLOBAL):
            raise SeasonalError("not_tree_owner")
        if type(revision) is not int or not 0 <= revision < 2**53:
            raise SeasonalError("invalid_revision")
        if operation == "paint":
            if owner == GLOBAL or zone not in ZONES or color not in PALETTE:
                raise SeasonalError("invalid_tree_color")
        elif operation == "rename":
            if owner == GLOBAL or not isinstance(name,str) or len(name)>64:
                raise SeasonalError("invalid_tree_name")
            name=normalize("NFC",name).strip(" ")
            if not 1 <= len(name) <= 32 or not any(ch.isalnum() for ch in name) or any(
                not (category(ch)[0] in "LNM" or ch in " -'!?&") for ch in name
            ):
                raise SeasonalError("invalid_tree_name")
        elif operation in ("place", "remove"):
            self.location(owner, row, col)
        else:
            raise SeasonalError("invalid_tree_operation")
        with self.seasonal.transaction() as c:
            day = self.seasonal._local_date(now)
            state = self.seasonal._event(c, event, day, require_active=True)
            c.execute("INSERT OR IGNORE INTO seasonal_tree(event,owner) VALUES(?,?)", (event, owner))
            if c.execute("SELECT version FROM seasonal_tree WHERE event=? AND owner=?", (event, owner)).fetchone()[0] != revision:
                raise SeasonalError("tree_changed")
            if operation == "paint":
                # Only fixed column names can reach this SQL expression.
                column = {"topo": "topo", "meio": "meio", "base": "base"}[zone]
                c.execute(f"UPDATE seasonal_tree SET {column}=? WHERE event=? AND owner=?", (color, event, owner))
            elif operation == "rename":
                c.execute("""INSERT INTO seasonal_tree_name VALUES(?,?,?)
                             ON CONFLICT(event,owner) DO UPDATE SET name=excluded.name""",(event,owner,name))
            elif operation == "remove":
                changed = c.execute(
                    "DELETE FROM seasonal_decoration WHERE event=? AND owner=? AND row=? AND col=? AND member=?",
                    (event, owner, row, col, member),
                ).rowcount
                if changed != 1:
                    raise SeasonalError("decoration_not_owned")
            else:
                from .seasonal_catalog import ROW_AREAS, area_enabled
                area=ROW_AREAS.get(row,"branch")
                if not area_enabled(c,event,owner,area):
                    raise SeasonalError("tree_area_disabled")
                rule=c.execute("SELECT areas FROM seasonal_shop_import WHERE event=? AND sku=?",(event,sku)).fetchone()
                if rule and area not in rule[0].split(","):
                    raise SeasonalError("ornament_wrong_area")
                if c.execute("SELECT 1 FROM seasonal_decoration WHERE event=? AND owner=? AND row=? AND col=?",
                             (event, owner, row, col)).fetchone():
                    raise SeasonalError("slot_occupied")
                quantity = c.execute("SELECT quantity FROM seasonal_inventory WHERE event=? AND member=? AND sku=?",
                                     (event, member, sku)).fetchone()
                in_use = c.execute("SELECT COUNT(*) FROM seasonal_decoration WHERE event=? AND member=? AND sku=?",
                                   (event, member, sku)).fetchone()[0]
                if not quantity or quantity[0] <= in_use:
                    raise SeasonalError("ornament_unavailable")
                if owner == GLOBAL:
                    placed = c.execute("SELECT COUNT(*) FROM seasonal_decoration WHERE event=? AND owner=? AND member=?",
                                       (event, GLOBAL, member)).fetchone()[0]
                    if placed >= 12:
                        raise SeasonalError("global_tree_limit")
                c.execute("INSERT INTO seasonal_decoration VALUES(?,?,?,?,?,?)", (event, owner, row, col, member, sku))
                if owner == member and self.seasonal._previous(c,event,member,DECORATION_SOURCE,day) is None:
                    self.seasonal._record(c,event,member,DECORATION_SOURCE,day,0,{"completed": True})
            c.execute("UPDATE seasonal_tree SET version=version+1 WHERE event=? AND owner=?", (event, owner))
            return self._snapshot(c, event, owner, member, state)
