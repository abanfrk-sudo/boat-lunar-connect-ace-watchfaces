import re
import shutil
import struct
import subprocess
import zlib
from pathlib import Path

BIN_PATH = Path("watchface_dump.bin")
LOG_PATH = Path("btsnoop_hci.log.last")
TARGET_F5 = 85024641   # 0x05115F81 from Frame 538 Field 5
TARGET_F6 = 40961      # 0x0000A001 from Frame 538 Field 6

def crc16_modbus(buf: bytes) -> int:
    crc = 0xFFFF
    for x in buf:
        crc ^= x
        for _ in range(8):
            crc = ((crc >> 1) ^ 0xA001) if (crc & 1) else (crc >> 1)
    return crc

def crc16_ccitt(buf: bytes) -> int:
    crc = 0xFFFF
    for x in buf:
        crc ^= x << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if (crc & 0x8000) else (crc << 1) & 0xFFFF
    return crc

def hexdump(buf: bytes, base: int = 0) -> None:
    for off in range(0, len(buf), 16):
        chunk = buf[off:off + 16]
        hx = " ".join(f"{b:02x}" for b in chunk)
        asc = "".join(chr(b) if 32 <= b <= 126 else "." for b in chunk)
        print(f"  {base + off:06x}: {hx:<47}  {asc}")

def read_varint(buf: bytes, i: int):
    val = shift = 0
    while i < len(buf):
        b = buf[i]
        i += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, i
        shift += 7
    raise ValueError("truncated varint")

def parse_proto(buf: bytes) -> str:
    i, out = 0, []
    try:
        while i < len(buf):
            tag, i = read_varint(buf, i)
            field, wtype = tag >> 3, tag & 7
            if wtype == 0:
                val, i = read_varint(buf, i)
                out.append(f"f{field}={val}(0x{val:x})")
            elif wtype == 2:
                ln, i = read_varint(buf, i)
                if i + ln > len(buf):
                    raise ValueError("truncated bytes")
                raw = buf[i:i + ln]
                i += ln
                out.append(f"f{field}=bytes({ln}):{raw.hex()}")
            elif wtype == 5 and i + 4 <= len(buf):
                val = int.from_bytes(buf[i:i + 4], "little")
                i += 4
                out.append(f"f{field}=f32:{val}(0x{val:x})")
            elif wtype == 1 and i + 8 <= len(buf):
                val = int.from_bytes(buf[i:i + 8], "little")
                i += 8
                out.append(f"f{field}=f64:{val}(0x{val:x})")
            else:
                out.append(f"raw_tail={buf[i:].hex()}")
                break
    except ValueError as e:
        out.append(f"parse_err({e})")
    return " ".join(out)

data = BIN_PATH.read_bytes()
nz = sum(1 for b in data if b != 0)
print(f"=== FILE: {BIN_PATH} ===")
print(f"Size: {len(data)} bytes | Non-zero: {nz} ({nz/len(data)*100:.1f}%)")

print("\n=== CHECKSUM & ID TESTS (vs Frame 538) ===")
word_sum = sum(struct.unpack_from(f"<{len(data)//4}I", data)) & 0xFFFFFFFF
tests = {
    "byte_sum": sum(data) & 0xFFFFFFFF,
    "uint32_le_sum": word_sum,
    "crc32": zlib.crc32(data) & 0xFFFFFFFF,
    "adler32": zlib.adler32(data) & 0xFFFFFFFF,
    "crc16_modbus": crc16_modbus(data),
    "crc16_ccitt": crc16_ccitt(data),
}
for name, val in tests.items():
    flag = ""
    if val == TARGET_F5:
        flag = "  <-- MATCHES F5!"
    elif val == TARGET_F6:
        flag = "  <-- MATCHES F6!"
    print(f"  {name:<14}: {val} (0x{val:08x}){flag}")

for label, pat in [
    ("F5 LE32", struct.pack("<I", TARGET_F5)),
    ("F5 BE32", struct.pack(">I", TARGET_F5)),
    ("F6 LE32", struct.pack("<I", TARGET_F6)),
    ("F6 LE16", struct.pack("<H", TARGET_F6)),
    ("F6 BE16", struct.pack(">H", TARGET_F6)),
    ("ed1f24ff", b"\xed\x1f\x24\xff"),
]:
    pos = data.find(pat)
    if pos != -1:
        print(f"  Found {label} at offset 0x{pos:06x} ({pos})")

print("\n=== FIRST 512 BYTES ===")
hexdump(data[:512])

print("\n=== NON-ZERO REGIONS (gap >= 256B splits runs) ===")
STEP, MAX_GAP = 16, 256
runs, in_run, start, last_nz = [], False, 0, 0
for off in range(0, len(data), STEP):
    if any(data[off:off + STEP]):
        if not in_run:
            start, in_run = off, True
        last_nz = min(off + STEP, len(data))
    elif in_run and (off - last_nz) >= MAX_GAP:
        runs.append((start, last_nz))
        in_run = False
if in_run:
    runs.append((start, last_nz))

for s, e in runs[:30]:
    ln = e - s
    sample = data[s:s + 12].hex()
    ff_frac = sum(1 for b in data[s + 3:e:4] if b in (0x00, 0xFF)) / max(1, ln // 4)
    print(f"  0x{s:06x}..0x{e:06x}  len={ln:<7}  b[3::4] 00/ff={ff_frac*100:4.0f}%  head={sample}")
if len(runs) > 30:
    print(f"  ... ({len(runs) - 30} more regions)")

print("\n=== KNOWN MAGIC HEADERS ===")
for name, sig in [
    ("PNG", b"\x89PNG\r\n\x1a\n"),
    ("JPEG", b"\xff\xd8\xff\xe0"),
    ("JPEG-EXIF", b"\xff\xd8\xff\xe1"),
    ("GIF", b"GIF8"),
    ("ZLIB-789c", b"\x78\x9c"),
    ("ZLIB-78da", b"\x78\xda"),
]:
    hits = [m.start() for m in re.finditer(re.escape(sig), data)][:5]
    if hits:
        print(f"  {name}: {[hex(h) for h in hits]}")

print("\n=== ASCII STRINGS (len >= 5, first 20) ===")
for idx, m in enumerate(re.finditer(rb"[\x20-\x7e]{5,}", data)):
    if idx >= 20:
        break
    print(f"  0x{m.start():06x}: {m.group().decode('ascii')}")

print("\n=== CONTROL PACKETS (ea ... ef) FROM BTSNOOP ===")
tshark = shutil.which("tshark") or r"C:\Program Files\Wireshark\tshark.exe"
if LOG_PATH.exists() and Path(tshark).exists():
    cmd = [
        tshark, "-r", str(LOG_PATH),
        "-Y", "btatt.value[0:1] == ea && frame.number >= 520",
        "-T", "fields",
        "-e", "frame.number", "-e", "frame.time_relative",
        "-e", "btatt.opcode", "-e", "btatt.handle", "-e", "btatt.value",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    lines = [l for l in res.stdout.splitlines() if l.strip()]
    print(f"  Found {len(lines)} ea-prefixed packets from frame 520+:")
    for line in lines:
        parts = line.split("\t")
        if len(parts) < 5:
            continue
        fnum, ts, op, hnd, valhex = parts[:5]
        raw = bytes.fromhex(valhex.replace(":", "").strip())
        if len(raw) >= 6 and raw[-1] == 0xEF:
            plen = int.from_bytes(raw[1:3], "little")
            mid = int.from_bytes(raw[3:5], "little")
            body = parse_proto(raw[5:-1])
            print(f"  F{fnum:<5} t={float(ts):7.3f}s op={op} h={hnd} len={plen} mid={mid}(0x{mid:04x}) | {body}")
        else:
            print(f"  F{fnum:<5} t={float(ts):7.3f}s op={op} h={hnd} raw={raw.hex()[:60]}")
else:
    print(f"  Skipped (missing {LOG_PATH} or tshark at {tshark})")