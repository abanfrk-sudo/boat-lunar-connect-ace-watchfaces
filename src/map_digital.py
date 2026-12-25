import struct
from pathlib import Path
from PIL import Image, ImageDraw

DATA = Path("digital_template.bin").read_bytes()
HDR_END = 0x0020B4

GROUPS = [
    ("06_01 hour_tens",    0x00C0, 2),
    ("06_18 unknown_2f",   0x02D0, 2),
    ("01_00 static_colon", 0x0354, 1),
    ("06_1f weekday_7f",   0x0360, 7),
    ("06_07 month_12f",    0x03E4, 12),
    ("06_00 metric_13f",   0x0570, 13),
    ("06_06 icon_11f",     0x06FC, 11),
    ("01_00 static_unit",  0x090C, 1),
]

def load_rgba(rel: int) -> Image.Image:
    off = HDR_END + rel
    w0, px_len, data_rel, _z, _w4 = struct.unpack_from("<5I", DATA, off)
    w = (w0 >> 10) & 0x7FF
    h = (w0 >> 21) & 0x7FF
    raw = DATA[HDR_END + data_rel:HDR_END + data_rel + px_len]
    return Image.frombytes("RGBA", (w, h), raw)

rows = []
max_w = 600
for label, desc_off, count in GROUPS:
    ptrs = [p for p in struct.unpack_from(f"<{count}I", DATA, desc_off + 8) if p]
    imgs = [load_rgba(p) for p in ptrs]
    rh = max(im.height for im in imgs) + 28
    rw = 160 + sum(im.width + 8 for im in imgs) + 12
    max_w = max(max_w, rw)
    rows.append((label, imgs, rh))

total_h = sum(r[2] for r in rows) + 16
sheet = Image.new("RGBA", (max_w, total_h), (48, 52, 60, 255))
draw = ImageDraw.Draw(sheet)

y = 8
for label, imgs, rh in rows:
    draw.text((10, y + 10), label, fill=(255, 255, 255, 255))
    x = 160
    for idx, im in enumerate(imgs):
        draw.rectangle((x - 1, y + 17, x + im.width, y + 18 + im.height), outline=(90, 96, 110, 255))
        sheet.alpha_composite(im, (x, y + 18))
        draw.text((x, y + 2), str(idx), fill=(0, 220, 255, 255))
        x += im.width + 8
    y += rh

out = Path("digital_samples/digital_widgets_sheet.png")
out.parent.mkdir(exist_ok=True)
sheet.convert("RGB").save(out)
print(f"Saved {out.resolve()}")