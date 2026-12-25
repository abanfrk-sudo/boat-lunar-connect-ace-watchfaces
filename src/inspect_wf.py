import struct
import sys
import zlib
from collections import Counter
from pathlib import Path

DATA = Path(sys.argv[1]).read_bytes()
TARGET_CRC = 0x3C85
TARGET_HI = 0x06A5
TARGET_F6 = 0x06A00000


def crc16_ccitt(buf: bytes) -> int:
    crc = 0xFFFF
    for x in buf:
        crc ^= x << 8
        for _ in range(8):
            crc = (((crc << 1) ^ 0x1021) & 0xFFFF) if (crc & 0x8000) else ((crc << 1) & 0xFFFF)
    return crc


def is_subhdr(off: int) -> tuple[int, int, int, int, int] | None:
    if off < 0 or off + 20 > len(DATA):
        return None
    w0, px_len, data_rel, z, w4 = struct.unpack_from("<5I", DATA, off)
    w = (w0 >> 10) & 0x7FF
    h = (w0 >> 21) & 0x7FF
    cf = w0 & 0x1F
    if z != 0 or px_len == 0 or not (0 < w <= 512 and 0 < h <= 512):
        return None
    if cf == 0x15 and px_len == w * h * 2 and w0 == w4:
        return (w, h, cf, px_len, data_rel)
    if cf == 0x04 and px_len == w * h * 4 and (w4 & 0x1F) == 0x08:
        return (w, h, cf, px_len, data_rel)
    if px_len in (w * h, w * h * 2, w * h * 3, w * h * 4) and 20 <= data_rel < len(DATA):
        return (w, h, cf, px_len, data_rel)
    return None


def find_hdr_end() -> int:
    if is_subhdr(0x20B4) and struct.unpack_from("<I", DATA, 0x20B4 + 8)[0] == 20:
        return 0x20B4
    for off in range(0x0180, min(len(DATA), 0x10000), 4):
        info = is_subhdr(off)
        if info and info[4] == 20:
            return off
    raise SystemExit("Could not auto-detect header end offset.")


def hexdump(start: int, end: int) -> None:
    for off in range(start, end, 16):
        chunk = DATA[off:min(off + 16, end)]
        hx = " ".join(f"{b:02x}" for b in chunk)
        asc = "".join(chr(b) if 32 <= b <= 126 else "." for b in chunk)
        print(f"  {off:06x}: {hx:<47}  {asc}")


def write_png_rgba(path: Path, w: int, h: int, rgba: bytes) -> None:
    if len(rgba) != w * h * 4:
        return
    def chunk(tag: bytes, payload: bytes) -> bytes:
        c = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", c)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    raw = b"".join(b"\x00" + rgba[y * w * 4:(y + 1) * w * 4] for y in range(h))
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")
    )


def rgb565_to_rgba(buf: bytes) -> bytes:
    out = bytearray((len(buf) // 2) * 4)
    j = 0
    for (p,) in struct.iter_unpack("<H", buf):
        out[j] = ((p >> 11) & 0x1F) * 255 // 31
        out[j + 1] = ((p >> 5) & 0x3F) * 255 // 63
        out[j + 2] = (p & 0x1F) * 255 // 31
        out[j + 3] = 255
        j += 4
    return bytes(out)


hdr_end = find_hdr_end()
crc = crc16_ccitt(DATA)
raw_id = DATA[0x08:0x28].split(b"\x00", 1)[0].decode("ascii", errors="replace")

print(f"File: {sys.argv[1]} | Size: {len(DATA)} bytes | HDR_END: 0x{hdr_end:06x}")
print(f"Target ID @0x08: {raw_id!r}")
print(f"crc16_ccitt: 0x{crc:04x} ({'MATCHES f5 low16!' if crc == TARGET_CRC else f'expected 0x{TARGET_CRC:04x}'})")
for label, pat in [
    ("f5_hi LE16 (0x06a5)", struct.pack("<H", TARGET_HI)),
    ("f5_hi BE16 (0x06a5)", struct.pack(">H", TARGET_HI)),
    ("f6 LE32 (0x06a00000)", struct.pack("<I", TARGET_F6)),
    ("f6 BE32 (0x06a00000)", struct.pack(">I", TARGET_F6)),
    ("0x06a0 LE16", b"\xa0\x06"),
    ("0x06a0 BE16", b"\x06\xa0"),
]:
    pos = DATA.find(pat, 0, hdr_end)
    if pos != -1:
        print(f"  Found {label} in header @0x{pos:04x}")

print(f"Element bytes @0x8c: {DATA[0x8C:0xB4].rstrip(b'\\x00').hex(' ')}")
print(f"Preview/BG @0xb4..0xbf: {DATA[0xB4:0xC0].hex(' ')}")

print("\n=== NON-ZERO DESCRIPTOR BLOCKS (0x00c0 .. HDR_END) ===")
in_span, span_start, last_nz = False, 0, 0
for off in range(0xC0, hdr_end, 16):
    if any(DATA[off:off + 16]):
        if not in_span:
            span_start, in_span = off, True
        last_nz = min(off + 16, hdr_end)
    elif in_span and off - last_nz >= 32:
        hexdump(span_start, last_nz)
        print()
        in_span = False
if in_span:
    hexdump(span_start, last_nz)

print("\n=== ASSET POINTERS FOUND IN DESCRIPTOR TABLE ===")
hits = {}
for off in range(0xB8, hdr_end, 4):
    val = struct.unpack_from("<I", DATA, off)[0]
    if off >= 0xC0 and val == 0:
        continue
    info = is_subhdr(hdr_end + val)
    if info and info[4] == val + 20:
        hits.setdefault(val, []).append(f"0x{off:04x}")
for rel in sorted(hits):
    w, h, cf, px_len, _ = is_subhdr(hdr_end + rel)
    print(f"  ptr@{','.join(hits[rel]):<12} -> rel=0x{rel:06x}  {w:3d}x{h:<3d} cf=0x{cf:02x} px={px_len}")

print("\n=== SEQUENTIAL CHUNK WALK & SAMPLES ===")
out_dir = Path("digital_samples")
out_dir.mkdir(exist_ok=True)
pos, count, saved = hdr_end, 0, 0
cf_counts, cf_bytes = Counter(), Counter()
seen_shapes = set()
while pos < len(DATA):
    info = is_subhdr(pos)
    if not info:
        print(f"  STOPPED at 0x{pos:06x} (remaining {len(DATA) - pos} bytes)")
        hexdump(pos, min(pos + 32, len(DATA)))
        break
    w, h, cf, px_len, data_rel = info
    rel = pos - hdr_end
    cf_counts[cf] += 1
    cf_bytes[cf] += px_len
    key = (w, h, cf)
    if key not in seen_shapes and saved < 25:
        seen_shapes.add(key)
        raw_px = DATA[pos + 20:pos + 20 + px_len]
        if cf == 0x15:
            write_png_rgba(out_dir / f"s{saved:02d}_{w}x{h}_rgb565_rel{rel:06x}.png", w, h, rgb565_to_rgba(raw_px))
            saved += 1
        elif cf == 0x04:
            write_png_rgba(out_dir / f"s{saved:02d}_{w}x{h}_rgba_rel{rel:06x}.png", w, h, raw_px)
            saved += 1
    pos += 20 + px_len
    count += 1

print(f"Walked {count} chunks -> end=0x{pos:06x} / file=0x{len(DATA):06x}")
print("Format counts:", {f"0x{k:02x}": v for k, v in cf_counts.items()})
print("Format bytes: ", {f"0x{k:02x}": v for k, v in cf_bytes.items()})
print(f"Saved {saved} unique sample PNGs to {out_dir.resolve()}")