"""Manual shop publication; item identity and ownership outlive an offer."""
import base64
import binascii
import re
from io import BytesIO
from unicodedata import category, normalize
from PIL import Image, ImageOps, UnidentifiedImageError
from .seasonal import RARITY_WEIGHTS, SeasonalError
from .seasonal_trees import GLOBAL, SCENE

AREAS = ("branch", "ground", "garland", "sky", "crown")
ROW_AREAS = {row: label for row, label, *_ in SCENE}
STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS seasonal_shop_import(
        event TEXT NOT NULL, sku TEXT NOT NULL, description TEXT NOT NULL,
        areas TEXT NOT NULL, image TEXT, published INTEGER NOT NULL, ever_published INTEGER NOT NULL,
        PRIMARY KEY(event,sku), FOREIGN KEY(event,sku) REFERENCES seasonal_catalog(event,sku))""",
    """CREATE TABLE IF NOT EXISTS seasonal_tree_area_control(
        event TEXT NOT NULL REFERENCES seasonal_event(id), scope TEXT NOT NULL,
        area TEXT NOT NULL, enabled INTEGER NOT NULL, PRIMARY KEY(event,scope,area))""",
)

def initialize(c):
    for statement in STATEMENTS:
        c.execute(statement)

def area_enabled(c, event, owner, area):
    row = c.execute("SELECT enabled FROM seasonal_tree_area_control WHERE event=? AND scope=? AND area=?",
                    (event, "global" if owner == GLOBAL else "personal", area)).fetchone()
    return row is None or bool(row[0])

def clean_text(value, limit, *, optional=False):
    if not isinstance(value,str) or len(value)>limit*2:
        raise SeasonalError("invalid_item")
    val=normalize("NFC",value).strip()
    if (not optional and not val) or len(val)>limit or any(
        (category(ch)[0]=="C" and ch!=chr(0x200d)) or ch in "<>@*`_|~[]" or ch==chr(92) for ch in val
    ):
        raise SeasonalError("invalid_item")
    return val

def clean_image(raw):
    if not isinstance(raw,str) or not raw or len(raw)>700_000:
        raise SeasonalError("invalid_image")
    try:
        decoded = base64.b64decode(raw,validate=True)
        if len(decoded)>512_000:
            raise ValueError
        with Image.open(BytesIO(decoded)) as source:
            if source.format not in ("PNG","JPEG","WEBP") or max(source.size)>2048 or getattr(source,"n_frames",1)!=1:
                raise ValueError
            image=ImageOps.exif_transpose(source).convert("RGBA")
            image.thumbnail((96,96))
        out=BytesIO()
        image.save(out,format="WEBP",quality=78)
        if out.tell()>16384:
            raise ValueError
        return base64.b64encode(out.getvalue()).decode("ascii")
    except (OSError, ValueError, binascii.Error, Image.DecompressionBombError, UnidentifiedImageError):
        raise SeasonalError("invalid_image") from None

def overview(c, event):
    return {
        "items": [dict(r) | {"areas":r["areas"].split(","), "published":bool(r["published"])}
                  for r in c.execute("""SELECT k.sku,k.name,k.rarity,k.glyph,k.price,k.stock,
                      i.description,i.areas,i.image,i.published FROM seasonal_shop_import i
                      JOIN seasonal_catalog k USING(event,sku) WHERE i.event=? ORDER BY k.name,k.sku""",(event,))],
        "areaSettings": {scope:{area:area_enabled(c,event,GLOBAL if scope=="global" else "-",area)
                                  for area in AREAS} for scope in ("personal","global")}
    }

def apply(c, event, operation, data):
    if not isinstance(data,dict):
        raise SeasonalError("invalid_item")
    if operation=="tree-area":
        scope, area, enabled = (data.get(k) for k in ("scope","area","enabled"))
        if scope not in ("personal","global") or area not in AREAS or type(enabled) is not bool:
            raise SeasonalError("invalid_tree_area")
        c.execute("""INSERT INTO seasonal_tree_area_control VALUES(?,?,?,?)
                     ON CONFLICT(event,scope,area) DO UPDATE SET enabled=excluded.enabled""",
                  (event,scope,area,int(enabled)))
        return {"scope":scope,"area":area,"enabled":enabled}
    sku=data.get("sku")
    if not isinstance(sku,str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,39}",sku):
        raise SeasonalError("invalid_item_code")
    old=c.execute("SELECT i.image,i.ever_published,k.stock FROM seasonal_shop_import i JOIN seasonal_catalog k USING(event,sku) WHERE i.event=? AND i.sku=?",(event,sku)).fetchone()
    if operation=="decoration-publish":
        published=data.get("published")
        if old is None or type(published) is not bool:
            raise SeasonalError("invalid_item")
        c.execute("""UPDATE seasonal_shop_import SET published=?,ever_published=max(ever_published,?)
                     WHERE event=? AND sku=?""",(int(published),int(published),event,sku))
        return {"sku":sku,"published":published}
    name=clean_text(data.get("name"),60)
    description=clean_text(data.get("description",""),200,optional=True)
    glyph=clean_text(data.get("glyph") or "🎄",12)
    rarity,price,stock,areas=(data.get(k) for k in ("rarity","price","stock","areas"))
    if (not isinstance(rarity,str) or rarity not in RARITY_WEIGHTS or type(price) is not int or not 1<=price<=100000
            or stock is not None and (type(stock) is not int or not 0<=stock<=100000)
            or not isinstance(areas,list) or not 1<=len(areas)<=len(AREAS) or any(a not in AREAS for a in areas)):
        raise SeasonalError("invalid_item")
    if old is None:
        if c.execute("SELECT 1 FROM seasonal_catalog WHERE event=? AND sku=?",(event,sku)).fetchone():
            raise SeasonalError("item_code_exists")
        if c.execute("SELECT count(*) FROM seasonal_shop_import WHERE event=?",(event,)).fetchone()[0]>=100:
            raise SeasonalError("import_limit")
    if old and (("expectedStock" not in data) or (type(data["expectedStock"]) is not type(old["stock"])) or data["expectedStock"]!=old["stock"]):
        raise SeasonalError("catalog_stock_changed")
    image=clean_image(data["image"]) if data.get("image") is not None else (old["image"] if old else None)
    c.execute("""INSERT INTO seasonal_catalog VALUES(?,?,?,?,?,?,?)
                 ON CONFLICT(event,sku) DO UPDATE SET name=excluded.name,rarity=excluded.rarity,
                 glyph=excluded.glyph,price=excluded.price,stock=excluded.stock""",
              (event,sku,name,rarity,glyph,price,stock))
    c.execute("""INSERT INTO seasonal_shop_import VALUES(?,?,?,?,?,0,0)
                 ON CONFLICT(event,sku) DO UPDATE SET description=excluded.description,
                 areas=excluded.areas,image=excluded.image""",(event,sku,description,",".join(sorted(set(areas))),image))
    return {"sku":sku,"name":name,"rarity":rarity,"price":price,"stock":stock,"areas":areas,"hasImage":image is not None}
