"""Original, dependency-free vector-style artwork for Discord tree snapshots."""
from hashlib import blake2s
from io import BytesIO
from math import cos, pi, sin

from PIL import Image, ImageColor, ImageDraw, ImageFont

from .seasonal_trees import GARLAND_WIDTH

SIZE = 960
COLORS = {"esmeralda": "#097a61", "neve": "#7ea7c0", "aurora": "#725cac",
          "rosa": "#a94279", "azul": "#2a64a7"}
LIGHTS = ("#ffe37a", "#ffb6dc", "#a2f8ff", "#ff9672", "#ead0ff", "#a2fea6")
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
            d.line(points, fill="#173f30", width=15, joint="curve")
            d.line(points, fill="#38866a", width=8, joint="curve")
            for px, py in points[::2]:
                d.line((px - 5, py - 8, px + 4, py + 7), fill="#86bb8c", width=2)
            for px, py in points[2::6]:
                _ornament(d, px, py, 7, item["sku"])
        else:
            if area["id"] == "ground":
                d.ellipse((x - 24, image_y + 8, x + 24, image_y + 17), fill="#5082a2")
            if area["id"] == "sky":
                d.line((x - 9, image_y + 18, x + 5, image_y + 18), fill="#d9f5ff", width=2)
            if area["id"] == "crown" and item["sku"] == "estrela":
                d.polygon(_star(x, image_y, 39), fill="#ffe383", outline="#fff6ca", width=3)
            else:
                _ornament(d, x, image_y, 26 if area["id"] == "crown" else 16, item["sku"])


def render_tree(tree):
    global_tree = tree["scope"] == "global"
    image = Image.new("RGB", (SIZE,SIZE))
    d = ImageDraw.Draw(image)
    for y in range(SIZE):
        d.line((0,y,SIZE,y),fill=_mix("#9decfb","#163558",y/(SIZE-1)))
    d.rounded_rectangle((28,28,932,932),radius=34,outline="#d1faff",width=2)
    d.rounded_rectangle((46,46,914,145),radius=20,fill="#e2f9ff",outline="#ffffff",width=2)
    font = ImageFont.load_default(size=34)
    small = ImageFont.load_default(size=21)
    d.text((72,61),"Christmas Live 2026",font=font,fill="#163b5b")
    d.text((73,106),"Pinheiro do MSN" if global_tree else "Meu pinheiro",font=small,fill="#285674")
    for i in range(121):
        x, y = 45 + (i*131)%869, 161 + (i*i*71+i*19)%653
        r = 1 if i%7 else 2
        d.ellipse((x-r,y-r,x+r,y+r),fill="#d9f5ff")
    d.ellipse((134,770,826,865),fill="#a2d7ed")
    d.ellipse((250,785,710,835),fill="#d5f5ff")
    d.rounded_rectangle((441,735,519,830),radius=9,fill="#784838",outline="#bf8b61",width=3)
    # Work bottom-up so painted tiers overlap like real branches.
    for top, bottom, half, zone in ((436,790,365,"base"),(301,635,262,"meio"),(188,477,162,"topo")):
        color = COLORS[tree["colors"][zone]]
        mid_y = bottom-26
        d.polygon([(480,top),(480-half,mid_y),(480-half*.75,bottom),
                   (480+half*.75,bottom),(480+half,mid_y)],fill=color,outline="#d5f6ee",width=2)
        d.polygon([(480,top+8),(480-half+12,mid_y-2),(480,bottom-18)],
                  fill=_mix(color,"#d8fff7",.16))
        d.arc((480-half*.78,mid_y-78,480+half*.78,mid_y+14),10,170,fill="#e2d58c",width=2)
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
    d.rounded_rectangle((46,866,914,914),radius=14,fill="#112e4f",outline="#aae2fb",width=1)
    count = len(tree["placements"]) + len(tree.get("scene", ()))
    noun = "enfeite colocado" if count==1 else "enfeites colocados"
    d.text((69,879),f"{count} {noun}",font=small,fill="#e1f7ff")
    out = BytesIO()
    image.save(out,format="PNG",optimize=True)
    out.seek(0)
    return out
