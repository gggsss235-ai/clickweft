from pathlib import Path
from PIL import Image, ImageDraw
img = Image.new("RGBA", (2048, 2048)); d = ImageDraw.Draw(img); s = lambda *v: [n * 4 for n in v]
box = lambda xy, r, c: d.rounded_rectangle(s(*xy), r * 4, fill=c)
box((16, 16, 496, 496), 112, "#161A2E"); d.line(s(238, 148, 357, 148, 357, 230), "#8B93B8", 72, "curve"); d.line(s(234, 316, 274, 316), "#8B93B8", 72)
box((72, 92, 238, 204), 22, "#6C7BFF"); box((94, 114, 164, 128), 7, "white"); box((274, 230, 440, 342), 22, "#2FD9B9"); box((296, 252, 366, 266), 7, "white")
d.ellipse(s(138, 264, 242, 368), outline="#FF5C7A", width=64); p = s(190, 316, 190, 440, 220, 412, 242, 460, 274, 446, 252, 400, 294, 398)
d.polygon(p, fill="white"); d.line(p + p[:4], "#161A2E", 40, "curve"); out = Path(__file__).parent; img = img.resize((1024, 1024), Image.LANCZOS)
img.save(out / "app_icon.png"); img.save(out / "app_icon.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
