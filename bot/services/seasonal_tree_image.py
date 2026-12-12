"""Original, dependency-free vector-style artwork for Discord tree snapshots."""
from base64 import b64decode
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
BRANCHES = {
    "base": "M480 278 C415 350 324 439 178 557 C139 589 104 611 112 631 C124 653 196 663 240 637 C278 669 354 668 392 643 C437 675 519 679 562 641 C605 670 686 664 719 638 C760 661 835 653 845 630 C853 612 821 588 782 557 C638 443 545 350 480 278 Z",
    "meio": "M480 145 C430 226 347 316 260 411 C231 443 208 465 216 480 C228 498 279 500 310 480 C338 507 397 509 433 488 C460 514 501 514 532 488 C567 510 623 502 650 481 C681 500 735 495 744 477 C750 460 724 436 700 410 C610 313 534 225 480 145 Z",
    "topo": "M480 43 C462 45 448 98 418 151 C393 197 352 246 323 288 C306 312 309 326 328 330 C352 335 374 324 389 314 C407 335 448 337 470 319 C497 341 540 333 558 314 C583 331 626 336 638 321 C652 307 629 281 610 256 C551 176 519 111 501 71 C492 49 486 44 480 43 Z",
}


def _mix(first, second, amount):
    a = ImageColor.getrgb(first) if isinstance(first,str) else first
    b = ImageColor.getrgb(second) if isinstance(second,str) else second
    return tuple(round(x+(y-x)*amount) for x,y in zip(a,b))


def _curved_outline(path):
    sections = path[1:-1].strip().split("C")
    start_x, start_y = map(int, sections[0].split())
    points = [(start_x, start_y + 145)]
    for segment in sections[1:]:
        ax, ay, bx, by, end_x, end_y = map(int, segment.split())
        for i in range(1, 17):
            t = i / 16
            u = 1 - t
            points.append((u**3*start_x + 3*u*u*t*ax + 3*u*t*t*bx+t**3*end_x,
                           145 + u**3*start_y+3*u*u*t*ay+3*u*t*t*by+t**3*end_y))
        start_x, start_y = end_x, end_y
    return points


def _branches(image, draw, colors):
    for zone, shape in BRANCHES.items():
        outline = _curved_outline(shape)
        mask = Image.new("L", (SIZE, SIZE))
        ImageDraw.Draw(mask).polygon(outline, fill=255)
        pigment = Image.new("RGB", (SIZE, SIZE))
        strokes = ImageDraw.Draw(pigment)
        color = COLORS[colors[zone]]
        for x in range(SIZE):
            glow = max(0, 1 - abs(x - 365)/650)
            shade = min(.42,max(0,(x-325)/1120))
            c = _mix(_mix(color,"#80D83C",.29*glow),"#07583C",shade)
            strokes.line((x,0,x,SIZE),fill=c)
        image.paste(pigment, (0,0), mask)
        draw.line(outline + outline[:1], fill="#8ED4BD", width=2, joint="curve")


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


def _custom(image, assets, cache, sku, x, y, size):
    raw=assets.get(sku)
    if not raw:
        return False
    key=(sku,size)
    if key not in cache:
        with Image.open(BytesIO(b64decode(raw))) as src:
            cache[key]=ImageOps.contain(src.convert("RGBA"),(size,size))
    icon=cache[key]
    image.paste(icon,(round(x-icon.width/2),round(y-icon.height/2)),icon)
    return True


def _draw_scene(image, d, tree, assets, cache):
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
                if not _custom(image,assets,cache,item["sku"],px,py,24):
                    _ornament(d, px, py, 7, item["sku"])
        else:
            if area["id"] == "ground":
                d.ellipse((x - 24, image_y + 8, x + 24, image_y + 17), fill="#5082a2")
            if area["id"] == "sky":
                d.line((x - 9, image_y + 18, x + 5, image_y + 18), fill="#F2FBFF", width=2)
            if _custom(image,assets,cache,item["sku"],x,image_y,65 if area["id"]=="crown" else 48):
                continue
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
    _branches(image,d,tree["colors"])
    height = tree["height"]
    assets,cache=tree.get("assets",{}),{}
    for item in sorted(tree["placements"], key=lambda p:(p["row"],p["col"])):
        row, col = item["row"], item["col"]
        columns = row*(2 if global_tree else 1)
        across = (col/columns-.5)*2 if columns else 0
        progress = (row+.5)/height
        x = 480+across*(14+progress*251)
        y = 223+progress*544
        if not _custom(image,assets,cache,item["sku"],x,y,13 if global_tree else 35):
            _ornament(d,x,y,4 if global_tree else 14,item["sku"])
    _draw_scene(image, d, tree, assets, cache)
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
