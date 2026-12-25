import os
import argparse
import asyncio
import struct
import sys
import time
from bleak import BleakClient, BleakScanner

DEFAULT_ADDR = os.environ.get("WATCH_MAC", "")
BTN_MAP = {
    0: "Play",
    1: "Pause",
    2: "Prev/Next (f1=2)",
    3: "Next/Prev (f1=3)",
    4: "Vol+",
    5: "Vol-",
}

# (label, f3 title, optional f4 subtitle)
TESTS = [
    ("1/8 ASCII No f4",            "<<< 150m MG Rd",                            None),
    ("2/8 ASCII With f4",          "<<< 150m",                                  "MG Rd - 6 min"),
    ("3/8 ASCII Newline (no f4)",  "<<< 150m\nMG Rd 6m",                        None),
    ("4/8 ASCII Basic Turns",      "<-- 150m | --> 80m | ^^^ 1km",              None),
    ("5/8 ASCII Special Turns",    "U:(_) R:(O)> SL:\\^ SR:^/ X:[*]",           None),
    ("6/8 ASCII 2-Line Road Art",  "<==| 150m\n   | MG Rd",                     None),
    ("7/8 Latin-1 Chevrons",       "\u00ab\u00ab 150m  \u00bb\u00bb 80m  6\u00b72km", None),
    ("8/8 Max Width / Marquee",    "123456789012345678901234567890",            None),
]

# Simulated live Google Maps drive sequence (press 'm' during --step)
DRIVE_DEMO = [
    ("^^^  800m\nNH 544",   None),
    ("^/   300m\nExit Rd",  None),
    ("<--  150m\nMG Rd",    None),
    ("(O)> Ex2\n250m",      None),
    ("-->   80m\nMain St",  None),
    ("(_)  100m\nU-Turn",   None),
    ("[*]    0m\nArrived",  None),
]


def varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def f_varint(field: int, val: int) -> bytes:
    return varint((field << 3) | 0) + varint(val)


def f_str(field: int, text: str) -> bytes:
    raw = text.encode("utf-8")
    return varint((field << 3) | 2) + varint(len(raw)) + raw


def build_music_pkt(
    title: str,
    state: int = 1,
    vol: int = 62,
    artist: str | None = None,
    f5: int = 250,
    f6: int = 100,
) -> bytes:
    payload = bytearray()
    payload += f_varint(1, state)
    payload += f_varint(2, vol)
    if title:
        payload += f_str(3, title)
    if artist is not None:
        payload += f_str(4, artist)
    payload += f_varint(5, f5)
    payload += f_varint(6, f6)
    body = struct.pack("<H", 2003) + bytes(payload)
    return b"\xea" + struct.pack("<H", len(body)) + body + b"\xef"


def parse_proto(buf: bytes) -> tuple[str, dict]:
    i, out, fields = 0, [], {}
    while i < len(buf):
        try:
            tag = shift = 0
            while True:
                b = buf[i]
                i += 1
                tag |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            field, wt = tag >> 3, tag & 0x07
            if field == 0:
                break
            if wt == 0:
                val = shift = 0
                while True:
                    b = buf[i]
                    i += 1
                    val |= (b & 0x7F) << shift
                    if not (b & 0x80):
                        break
                    shift += 7
                fields[field] = val
                out.append(f"f{field}={val}")
            elif wt == 2:
                ln = shift = 0
                while True:
                    b = buf[i]
                    i += 1
                    ln |= (b & 0x7F) << shift
                    if not (b & 0x80):
                        break
                    shift += 7
                raw = buf[i:i + ln]
                i += ln
                fields[field] = raw
                try:
                    out.append(f"f{field}={raw.decode('utf-8')!r}")
                except UnicodeDecodeError:
                    out.append(f"f{field}=hex({raw.hex()})")
            else:
                out.append(f"f{field}:w{wt}")
                break
        except IndexError:
            out.append("<trunc>")
            break
    return " ".join(out), fields


def find_char(client: BleakClient, target: str):
    t = target.strip().lower()
    for svc in client.services:
        for ch in svc.characteristics:
            if t in ch.uuid.lower():
                return ch
    raise SystemExit(f"UUID matching {target!r} not found.")


async def run(args):
    # Verify encoder matches captured Frame 690 ("Choo Lo") byte for byte
    chk = build_music_pkt("Choo Lo", state=1, vol=56, artist=None, f5=250, f6=100).hex()
    assert chk == "ea1400d307080110381a0743686f6f204c6f28fa013064ef", f"Encoder mismatch: {chk}"

    print(f"Scanning for {args.addr}...")
    dev = None
    devices = []
    for attempt in range(1, 4):
        devices = await BleakScanner.discover(timeout=8.0)
        for d in devices:
            if d.address.strip().upper() == args.addr.strip().upper():
                dev = d
                break
        if not dev:
            for d in devices:
                if d.name and "LCONNECT ACE" in d.name.upper():
                    dev = d
                    break
        if dev:
            break
        print(f"  Attempt {attempt}/3 did not see {args.addr}, retrying...")

    if not dev:
        print("Nearby:", [(d.address, d.name) for d in devices])
        raise SystemExit("Watch not found. Turn Nothing Phone Bluetooth OFF and PC Bluetooth ON.")

    async with BleakClient(dev) as client:
        print(f"Connected: {dev.address} ({dev.name}) | initial_MTU={client.mtu_size}")
        ch = find_char(client, args.target)
        loop = asyncio.get_running_loop()
        send_lock = asyncio.Lock()
        tasks: set[asyncio.Task] = set()
        current_pkt: bytes | None = None
        current_tag = ""
        last_refresh_at = 0.0
        max_write = 20

        async def send_pkt(pkt: bytes, note: str, delay_before: float = 0.0):
            if delay_before > 0:
                await asyncio.sleep(delay_before)
            async with send_lock:
                if len(pkt) <= max_write:
                    await client.write_gatt_char(ch, pkt, response=False)
                else:
                    for i in range(0, len(pkt), max_write):
                        await client.write_gatt_char(ch, pkt[i:i + max_write], response=False)
                        await asyncio.sleep(0.025)
                print(f"  -> {note} ({len(pkt)} B)")

        def schedule_resend():
            nonlocal last_refresh_at
            if current_pkt is None:
                return
            now = time.monotonic()
            if now - last_refresh_at < 0.3:
                return
            last_refresh_at = now
            t = asyncio.create_task(send_pkt(current_pkt, f"Auto-resent {current_tag} on mid=2002", delay_before=0.1))
            tasks.add(t)
            t.add_done_callback(tasks.discard)

        def make_cb(handle: int, uuid_s: str):
            short = uuid_s[4:8]

            def cb(_sender, data: bytearray):
                b = bytes(data)
                if len(b) >= 6 and b[0] == 0xEA and b[-1] == 0xEF:
                    mid = int.from_bytes(b[3:5], "little")
                    text, fields = parse_proto(b[5:-1])
                    note = ""
                    if mid == 2004:
                        f1 = fields.get(1, 0)
                        note = f"  [{BTN_MAP.get(f1, f'btn={f1}')}]"
                    elif mid == 2002:
                        note = "  [Watch requested refresh]"
                        loop.call_soon_threadsafe(schedule_resend)
                    print(f"\n[WATCH->PC] h=0x{handle:04x} ({short}) mid={mid} | {text}{note}")
                else:
                    print(f"\n[WATCH->PC] h=0x{handle:04x} ({short}) raw={b.hex()}")

            return cb

        for svc in client.services:
            for s_ch in svc.characteristics:
                if "notify" in s_ch.properties or "indicate" in s_ch.properties:
                    try:
                        await client.start_notify(s_ch.uuid, make_cb(s_ch.handle, s_ch.uuid))
                    except Exception:
                        pass

        await asyncio.sleep(0.5)
        raw_max = int(getattr(ch, "max_write_without_response_size", 0) or 0)
        max_write = max(20, raw_max if raw_max > 0 else (client.mtu_size - 3))
        print(f"Writing to handle=0x{ch.handle:04x} uuid={ch.uuid} | live_MTU={client.mtu_size} max_write={max_write}")

        try:
            # Match boAt Crest's idle init so the watch completes handshake first
            await send_pkt(build_music_pkt("", state=2, vol=62), "Init idle (f1=2)")
            await asyncio.sleep(0.6)

            valid_jumps = {str(k) for k in range(1, len(TESTS) + 1)}
            idx = 0
            while 0 <= idx < len(TESTS):
                label, title, artist = TESTS[idx]
                pkt = build_music_pkt(title, state=1, vol=62, artist=artist)
                current_pkt = pkt
                current_tag = label
                print(f"\n[{label}] f3={title!r} f4={artist!r}")
                await send_pkt(pkt, f"Sent {label}")

                while True:
                    cmd = (
                        await asyncio.to_thread(
                            input,
                            "  [Enter=next | r=resend | m=drive demo | 1-8=jump | q=quit] > ",
                        )
                    ).strip().lower()
                    if cmd == "r":
                        await send_pkt(pkt, f"Resent {label}")
                    elif cmd == "m":
                        print("\n  Starting 7-step simulated turn sequence (2.2s per step)...")
                        for step_i, (dt, da) in enumerate(DRIVE_DEMO, start=1):
                            dpkt = build_music_pkt(dt, state=1, vol=62, artist=da)
                            current_pkt = dpkt
                            current_tag = f"DEMO {step_i}/{len(DRIVE_DEMO)}"
                            await send_pkt(dpkt, f"DEMO {step_i}/{len(DRIVE_DEMO)}: {dt!r}")
                            await asyncio.sleep(2.2)
                        current_pkt = pkt
                        current_tag = label
                    elif cmd in valid_jumps:
                        idx = int(cmd) - 1
                        break
                    elif cmd == "q":
                        return
                    else:
                        idx += 1
                        break
        finally:
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="ASCII & f4/newline probe for mid=2003 Music HUD")
    ap.add_argument("--addr", default=DEFAULT_ADDR)
    ap.add_argument("--target", default="8802")
    asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    main()