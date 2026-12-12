"""Original, dependency-free vector-style artwork for Discord tree snapshots."""
from hashlib import blake2s
from io import BytesIO
from math import cos, pi, sin

from unicodedata import category

from PIL import Image, ImageColor, ImageDraw, ImageFont, ImageOps

from .seasonal_trees import GARLAND_WIDTH

SIZE = 960
COLORS = {"esmeralda": "#119B60", "neve": "#B5F2FF", "aurora": "#9565E8",
          "rosa": "#D92E49", "azul": "#1269B0"}
LIGHTS = ("#FFC94D", "#FFF0B5", "#69D5F5", "#D92E49", "#9565E8", "#80D83C")
ZONES = ("topo", "meio", "base")


def _mix(first, second, amount):
    a, b = ImageColor.getrgb(first), ImageColor.getrgb(second)
    return tuple(round(x+(y-x)*amount) for x,y in zip(a,b))


def _star(x, y, radius):
    return [(x+cos(i*pi/5-pi/2)*radius*(1 if i%2==0 else .43),
             y+sin(i*pi/5-pi/2)*radius*(1 if i%2==0 else .43)) for i in range(10)]


def _ornament(d, x, y, r, sku):
    # Stable original shapes and colors without platform-dependent emoji fonts.
    digest = blake2s(sku.encode(), digest_size=3).digest()
    color = LIGHTS[digest[0] % len(LIGHTS)]
    shape = (digest[1]+digest[2])%5
    stroke = "#fffafb"
    d.ellipse((x-r-2,y-r-2,x+r+2,y+r+2),fill="#103d49")
    if shape == 0:
        d.polygon(_star(x,y,r+1),fill=color,outline=stroke)
    elif shape == 1:
        d.rounded_rectangle((x-r*.8,y-r*.82,x+r*.8,y+r*.82),radius=2,fill=color,outline=stroke)
        d.line((x,y-r*.7,x,y+r*.7),fill="#944252",width=2)
        d.line((x-r*.76,y,x+r*.76,y),fill="#944252",width=2)
    elif shape == 2:
        d.polygon([(x,y-r),(x+r,y),(x,y+r),(x-r,y)],fill=color,outline=stroke)
    elif shape == 3:
        d.polygon([(x-r,y+r*.32),(x,y-r),(x+r,y+r*.32),(x,y+r)],fill=color,outline=stroke)
        d.ellipse((x-2,y-2,x+2,y+2),fill=stroke)
    else:
        d.ellipse((x-r,y-r,x+r,y+r),fill=color,outline=stroke)
        d.ellipse((x-r*.44,y-r*.5,x,y-r*.06),fill=stroke)


def _draw_scene(d, tree):
    areas = {entry["row"]: entry for entry in tree.get("areas", ())}
    for item in sorted(tree.get("scene", ()), key=lambda p: (p["row"], p["col"])):
        area = areas.get(item["row"])
        if not area or not 0 <= item["col"] < len(area["points"]):
            continue
        x, y = area["points"][item["col"]]
        image_y = y + 145
        if area["id"] == "garland":
            half = GARLAND_WIDTH[y]
            points = [(x + half * (i / 28 * 2 - 1),
                       image_y + 27 * cos((i / 28 - .5) * pi) + 13 * sin(i / 28 * pi * 2))
                      for i in range(29)]
            d.line(points, fill="#07583C", width=15, joint="curve")
            d.line(points, fill="#119B60", width=8, joint="curve")
            for px, py in points[::2]:
                d.line((px - 5, py - 8, px + 4, py + 7), fill="#80D83C", width=2)
            for px, py in points[2::6]:
                _ornament(d, px, py, 7, item["sku"])
        else:
            if area["id"] == "ground":
                d.ellipse((x - 24, image_y + 8, x + 24, image_y + 17), fill="#5082a2")
            if area["id"] == "sky":
                d.line((x - 9, image_y + 18, x + 5, image_y + 18), fill="#F2FBFF", width=2)
            if area["id"] == "crown" and item["sku"] == "estrela":
                d.polygon(_star(x, image_y, 39), fill="#FFC94D", outline="#FFF0B5", width=3)
            else:
                _ornament(d, x, image_y, 26 if area["id"] == "crown" else 16, item["sku"])


def _owner_signature(image, d, name, avatar, font):
    # Owner metadata is passed by the Discord command, not persisted in SQLite.
    safe = "".join(ch for ch in (name or "") if not category(ch).startswith("C")).strip()
    safe = safe or "Membro do MSN"
    if d.textlength(safe, font=font) > 675:
        while safe and d.textlength(safe+"…",font=font) > 675:
            safe = safe[:-1]
        safe += "…"
    x,y,size = 65, 868, 44
    d.ellipse((x-2,y-2,x+size+2,y+size+2),fill="#69D5F5")
    try:
        if not avatar or len(avatar)>1024*1024:
            raise ValueError("no avatar")
        with Image.open(BytesIO(avatar)) as source:
            if source.format != "PNG" or max(source.size)>512:
                raise ValueError("unexpected avatar")
            portrait=ImageOps.fit(source.convert("RGBA"),(size,size),method=Image.Resampling.LANCZOS)
        mask=Image.new("L",(size,size))
        ImageDraw.Draw(mask).ellipse((0,0,size-1,size-1),fill=255)
        image.paste(portrait,(x,y),mask)
    except (OSError, ValueError, Image.DecompressionBombError):
        d.ellipse((x,y,x+size,y+size),fill="#1269B0")
        d.ellipse((x+16,y+9,x+28,y+21),fill="#F2FBFF")
        d.rounded_rectangle((x+11,y+24,x+33,y+34),radius=5,fill="#F2FBFF")
    d.text((x+size+16,y+22),safe,font=font,fill="#F2FBFF",anchor="lm")


def render_tree(tree, *, owner_name=None, owner_avatar=None):
    global_tree = tree["scope"] == "global"
    image = Image.new("RGB", (SIZE,SIZE))
    d = ImageDraw.Draw(image)
    for y in range(SIZE):
        t=y/(SIZE-1)
        color=_mix("#1269B0","#071D38",t)
        d.line((0,y,SIZE,y),fill=color)
    d.rounded_rectangle((28,28,932,932),radius=34,outline="#69D5F5",width=2)
    d.rounded_rectangle((46,46,914,133),radius=20,fill="#071D38",outline="#B5F2FF",width=2)
    font = ImageFont.load_default(size=39)
    small = ImageFont.load_default(size=25)
    title = "Pinheiro do MSN" if global_tree else tree.get("name") or "Meu pinheiro"
    while d.textlength(title,font=font)>790 and font.size>18:
        font=ImageFont.load_default(size=font.size-1)
    d.text((480,88),title,font=font,fill="#F2FBFF",anchor="mm")
    for i in range(121):
        x, y = 45 + (i*131)%869, 161 + (i*i*71+i*19)%653
        r = 1 if i%7 else 2
        d.ellipse((x-r,y-r,x+r,y+r),fill="#F2FBFF")
    d.ellipse((134,770,826,855),fill="#69D5F5")
    d.ellipse((250,785,710,835),fill="#B5F2FF")
    d.rounded_rectangle((441,735,519,830),radius=9,fill="#784838",outline="#bf8b61",width=3)
    # Work bottom-up so painted tiers overlap like real branches.
    for top, bottom, half, zone in ((436,790,365,"base"),(301,635,262,"meio"),(188,477,162,"topo")):
        color = COLORS[tree["colors"][zone]]
        mid_y = bottom-26
        d.polygon([(480,top),(480-half,mid_y),(480-half*.75,bottom),
                   (480+half*.75,bottom),(480+half,mid_y)],fill=color,outline="#B5F2FF",width=2)
        d.polygon([(480,top+7),(480+half-12,mid_y-3),(480,bottom-16)],fill=_mix(color,"#07583C",.25))
        d.polygon([(480,top+8),(480-half+12,mid_y-2),(480,bottom-18)],
                  fill=_mix(color,"#80D83C",.23))
    height = tree["height"]
    for item in sorted(tree["placements"], key=lambda p:(p["row"],p["col"])):
        row, col = item["row"], item["col"]
        columns = row*(2 if global_tree else 1)
        across = (col/columns-.5)*2 if columns else 0
        progress = (row+.5)/height
        x = 480+across*(14+progress*251)
        y = 223+progress*544
        _ornament(d,x,y,4 if global_tree else 14,item["sku"])
    _draw_scene(d, tree)
    d.rounded_rectangle((46,860,914,919),radius=14,fill="#071D38",outline="#69D5F5",width=1)
    if global_tree:
        count = len(tree["placements"]) + len(tree.get("scene", ()))
        noun = "enfeite colocado" if count==1 else "enfeites colocados"
        d.text((69,889),f"{count} {noun}",font=small,fill="#F2FBFF",anchor="lm")
    else:
        _owner_signature(image,d,owner_name,owner_avatar,small)
    out = BytesIO()
    image.save(out,format="PNG",optimize=True)
    out.seek(0)
    return out
