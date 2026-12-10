from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

COLORS = {"esmeralda": "#0d7962", "neve": "#a3c4d9", "aurora": "#715aa8",
          "rosa": "#be5289", "azul": "#295fb3"}
LIGHTS = ("#ffe37a", "#fcb3dc", "#a2f8ff", "#ff916d", "#ead0ff", "#9aee99")


def render_tree(tree):
    size = 680
    image = Image.new("RGB", (size, size), "#091e3c")
    d = ImageDraw.Draw(image)
    d.rounded_rectangle((18, 18, size-18, size-18), radius=26, fill="#15385d", outline="#a1e3fa", width=2)
    big = ImageFont.load_default(size=23)
    small = ImageFont.load_default(size=15)
    d.text((42, 36), "Christmas Live 2026", font=big, fill="#f1f9ff")
    d.text((42, 69), "Arvore do MSN" if tree["scope"] == "global" else "Arvore pessoal",
           font=small, fill="#b9dcf3")
    d.rectangle((313, 523, 367, 603), fill="#755044")
    for top, tip, bottom, left, right, zone in (
        (116, 340, 327, 206, 474, "topo"),
        (202, 340, 438, 150, 530, "meio"),
        (296, 340, 566, 93, 587, "base"),
    )[::-1]:
        d.polygon(((tip, top), (left, bottom), (right, bottom)), fill=COLORS[tree["colors"][zone]],
                  outline="#e5fff4")
    d.ellipse((328, 105, 352, 129), fill="#ffe37a", outline="#fff4cf", width=2)
    for item in tree["placements"]:
        row, col = item["row"], item["col"]
        max_col = row*2 if tree["scope"] == "global" else row
        across = (col / max_col - .5) * 2 if max_col else 0
        progress = (row + 1) / tree["height"]
        x = 340 + across * (15 + progress * 200)
        y = 148 + progress * 402
        radius = 4 if tree["scope"] == "global" else 8
        light = LIGHTS[sum(item["sku"].encode()) % len(LIGHTS)]
        d.ellipse((x-radius,y-radius,x+radius,y+radius), fill=light, outline="#f7faff")
    d.text((42, 621), f"{len(tree['placements'])} enfeites colocados", font=small, fill="#d3eafa")
    out = BytesIO()
    image.save(out, format="PNG")
    out.seek(0)
    return out
