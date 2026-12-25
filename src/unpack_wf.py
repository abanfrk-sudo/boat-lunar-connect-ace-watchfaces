import struct
import zlib
from pathlib import Path

DATA = Path("watchface_dump.bin").read_bytes()
OUT = Path("wf_assets")
OUT.mkdir(exist_ok=True)

HDR_END = 0x0020B4
TARGET_HI = 0x0511
TARGET_F6 = 0xA001

ASSETS = [
    ("preview",    0x000000, 0x026494),
    ("background", 0x026494, 0x06A09C),
    ("digit_0",    0x090530, 0x0006F4),
    ("digit_9",    0x0943C4, 0x0006F4),
    ("hand_min",   0x094AB8, 0x002B94),
    ("hand_hour",  0x09764C, 0x003114),
]

def write_png_rgba(path: Path, w: int, h: int, rgba: bytes) -> None:
    assert len(rgba) == w * h * 4, f"{path}: expected {w*h*4}, got {len(rgba)}"
    def chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    raw = b"".join(b"\x00" + rgba[y * w * 4:(y + 1) * w * 4] for y in range(h))
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")
    path.write_bytes(png)

def rgb565_to_rgba(buf: bytes) -> bytes:
    out = bytearray((len(buf) // 2) * 4)
    j = 0
    for (p,) in struct.iter_unpack("<H", buf):
        out[j]     = ((p >> 11) & 0x1F) * 255 // 31
        out[j + 1] = ((p >> 5)  & 0x3F) * 255 // 63
        out[j + 2] = (p & 0x1F) * 255 // 31
        out[j + 3] = 255
        j += 4
    return bytes(out)

def bgra_to_rgba(buf: bytes) -> bytes:
    out = bytearray(buf)
    out[0::4], out[2::4] = buf[2::4], buf[0::4]
    return bytes(out)

def gray_to_rgba(buf: bytes) -> bytes:
    out = bytearray(len(buf) * 4)
    out[0::4] = buf
    out[1::4] = buf
    out[2::4] = buf
    out[3::4] = b"\xff" * len(buf)
    return bytes(out)

print("=== 20-BYTE SUB-HEADERS ===")
for name, rel, size in ASSETS:
    abs_off = HDR_END + rel
    sub = DATA[abs_off:abs_off + 20]
    u16 = struct.unpack("<10H", sub)
    u32 = struct.unpack("<5I", sub)
    print(f"{name:<11} @0x{abs_off:06x} len={size:<6} | hex={sub.hex()}")
    print(f"  u16={u16}  u32={[hex(x) for x in u32]}")

# Export images
p_off = HDR_END + 0x000000 + 20
write_png_rgba(OUT / "preview_280x280.png", 280, 280, rgb565_to_rgba(DATA[p_off:p_off + 280 * 280 * 2]))

b_off = HDR_END + 0x026494 + 20
write_png_rgba(OUT / "bg_466x466.png", 466, 466, rgb565_to_rgba(DATA[b_off:b_off + 466 * 466 * 2]))

hm_off = HDR_END + 0x094AB8 + 20
hm_px = DATA[hm_off:hm_off + 12 * 232 * 4]
write_png_rgba(OUT / "hand_min_12x232_rgba.png", 12, 232, hm_px)
write_png_rgba(OUT / "hand_min_12x232_bgra.png", 12, 232, bgra_to_rgba(hm_px))

hh_off = HDR_END + 0x09764C + 20
hh_px = DATA[hh_off:hh_off + 28 * 112 * 4]
write_png_rgba(OUT / "hand_hour_28x112_rgba.png", 28, 112, hh_px)
write_png_rgba(OUT / "hand_hour_28x112_bgra.png", 28, 112, bgra_to_rgba(hh_px))

d_off = HDR_END + 0x090530 + 20
d_px = DATA[d_off:d_off + 1760]
write_png_rgba(OUT / "digit0_20x44_rgb565.png", 20, 44, rgb565_to_rgba(d_px))
write_png_rgba(OUT / "digit0_22x40_rgb565.png", 22, 40, rgb565_to_rgba(d_px))
write_png_rgba(OUT / "digit0_40x44_gray.png",   40, 44, gray_to_rgba(d_px))
write_png_rgba(OUT / "digit0_44x40_gray.png",   44, 40, gray_to_rgba(d_px))
write_png_rgba(OUT / "digit0_20x22_rgba.png",   20, 22, d_px)
print(f"\nSaved PNGs to {OUT.resolve()}")

# Search for 0x0511 (f5 >> 16) and 0xA001 (f6) across slices/CRCs
def crc16(buf: bytes, init: int, poly: int, reflect: bool, xorout: int = 0) -> int:
    crc = init
    for x in buf:
        if reflect:
            crc ^= x
            for _ in range(8):
                crc = ((crc >> 1) ^ poly) if (crc & 1) else (crc >> 1)
        else:
            crc ^= x << 8
            for _ in range(8):
                crc = (((crc << 1) ^ poly) & 0xFFFF) if (crc & 0x8000) else ((crc << 1) & 0xFFFF)
    return (crc ^ xorout) & 0xFFFF

slices = {
    "all":       DATA,
    "hdr":       DATA[:HDR_END],
    "hdr_meta":  DATA[:0x180],
    "hdr_str":   DATA[:0x8C],
    "hdr_tbl":   DATA[0x8C:0x180],
    "body":      DATA[HDR_END:],
    "preview":   DATA[HDR_END:HDR_END + 0x26494],
    "bg":        DATA[HDR_END + 0x26494:HDR_END + 0x90530],
    "digits":    DATA[HDR_END + 0x90530:HDR_END + 0x94AB8],
    "hands":     DATA[HDR_END + 0x94AB8:],
    "first_2k":  DATA[:2048],
    "last_20":   DATA[-20:],
}

algos = {
    "ccitt_ffff": lambda b: crc16(b, 0xFFFF, 0x1021, False, 0),
    "ccitt_0000": lambda b: crc16(b, 0x0000, 0x1021, False, 0),
    "ccitt_inv":  lambda b: crc16(b, 0xFFFF, 0x1021, False, 0xFFFF),
    "kermit":     lambda b: crc16(b, 0x0000, 0x8408, True, 0),
    "modbus":     lambda b: crc16(b, 0xFFFF, 0xA001, True, 0),
    "ibm":        lambda b: crc16(b, 0x0000, 0xA001, True, 0),
    "sum16":      lambda b: sum(b) & 0xFFFF,
}

print("\n=== TARGET SEARCH FOR f5>>16 (0x0511) & f6 (0xa001) ===")
hits = []
for sname, sbuf in slices.items():
    for aname, fn in algos.items():
        val = fn(sbuf)
        if val in (TARGET_HI, TARGET_F6):
            hits.append(f"  MATCH 0x{val:04x}: {aname}({sname})")
if hits:
    print("\n".join(hits))
else:
    print("  No direct match in standard slices/CRC16s.")

for label, val in [("0x0511 LE", b"\x11\x05"), ("0x0511 BE", b"\x05\x11")]:
    pos = DATA.find(val, 0, HDR_END)
    if pos != -1:
        print(f"  Found {label} in header at 0x{pos:04x}")
