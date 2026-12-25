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

TESTS = [
    ("1/6 Basic Text",          "NAV TEST OK",                               62, None,              250, 100),
    ("2/6 Basic Arrows",        "L:\u2190 R:\u2192 U:\u2191 D:\u2193",       62, None,              250, 100),
    ("3/6 Turn / U-Turn",       "\u2196 \u2197 \u21b0 \u21b1 \u21ba \u21bb", 62, None,              250, 100),
    ("4/6 Shapes & Blocks",     "\u25c4 150m \u25b2 1km \u2588\u2593\u2591", 62, None,              250, 100),
    ("5/6 Newline + Hidden f4", "<<< 150m\nMG Rd",                           62, "ETA 6m - 2.4km",  250, 100),
    ("6/6 Width + Bars",        "123456789012345678901234567890",            18, None,              200,  20),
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
    if t.startswith("0x"):
        want = int(t, 16)
        for svc in client.services:
            for ch in svc.characteristics:
                if ch.handle == want:
                    return ch
        raise SystemExit(f"Handle {target} not found. Run --scan first.")
    for svc in client.services:
        for ch in svc.characteristics:
            if t in ch.uuid.lower():
                return ch
    raise SystemExit(f"UUID matching {target!r} not found. Run --scan first.")


async def run(args):
    # Sanity check against Frame 690 ("Choo Lo")
    sample = build_music_pkt("Choo Lo", state=1, vol=56, artist=None, f5=250, f6=100).hex()
    assert sample == "ea1400d307080110381a0743686f6f204c6f28fa013064ef", f"Encoder mismatch: {sample}"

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

        if args.scan:
            for svc in client.services:
                print(f"\nService {svc.uuid}")
                for ch in svc.characteristics:
                    print(f"  handle=0x{ch.handle:04x}  uuid={ch.uuid}  [{','.join(ch.properties)}]")
            return

        loop = asyncio.get_running_loop()
        send_lock = asyncio.Lock()
        tasks: set[asyncio.Task] = set()
        current_pkt: bytes | None = None
        current_tag = ""
        last_refresh_at = 0.0
        ch = find_char(client, args.target)
        max_write = 20

        async def send_pkt(pkt: bytes, note: str, delay_before: float = 0.0):
            if delay_before > 0:
                await asyncio.sleep(delay_before)
            async with send_lock:
                if len(pkt) <= max_write:
                    await client.write_gatt_char(ch, pkt, response=False)
                else:
                    print(f"  (chunking {len(pkt)} B into {max_write} B pieces)")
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
            # Match boAt Crest's F643 idle init so the watch completes mid=2006 first
            await send_pkt(build_music_pkt("", state=2, vol=62, artist=None, f5=250, f6=100), "Init idle (f1=2)")
            await asyncio.sleep(0.7)

            cur_state = args.state
            if args.probe:
                idx = 0
                while 0 <= idx < len(TESTS):
                    label, title, vol, artist, f5, f6 = TESTS[idx]
                    pkt = build_music_pkt(title, state=cur_state, vol=vol, artist=artist, f5=f5, f6=f6)
                    current_pkt = pkt
                    current_tag = label
                    print(f"\n[{label}] state={cur_state} vol={vol} f3={title!r} f4={artist!r} f5={f5} f6={f6}")
                    await send_pkt(pkt, f"Sent {label}")
                    if not args.step:
                        await asyncio.sleep(args.interval)
                        idx += 1
                        continue

                    while True:
                        cmd = (await asyncio.to_thread(input, "  [Enter=next | r=resend | p=toggle state | 1-6=jump | q=quit] > ")).strip().lower()
                        if cmd == "r":
                            await send_pkt(pkt, f"Resent {label}")
                        elif cmd == "p":
                            cur_state = 2 if cur_state == 1 else 1
                            pkt = build_music_pkt(title, state=cur_state, vol=vol, artist=artist, f5=f5, f6=f6)
                            current_pkt = pkt
                            await send_pkt(pkt, f"Resent {label} with state={cur_state}")
                        elif cmd in {"1", "2", "3", "4", "5", "6"}:
                            idx = int(cmd) - 1
                            break
                        elif cmd == "q":
                            return
                        else:
                            idx += 1
                            break

            if args.title:
                pkt = build_music_pkt(args.title, state=cur_state, vol=args.vol, artist=args.artist, f5=args.f5, f6=args.f6)
                current_pkt = pkt
                current_tag = "SINGLE"
                print(f"\n[SINGLE] state={cur_state} hex={pkt.hex()}")
                await send_pkt(pkt, "Sent SINGLE")

            if args.listen > 0:
                print(f"\nListening {args.listen}s — tap Prev then Next once each...")
                await asyncio.sleep(args.listen)
        finally:
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Interactive mid=2003 Music HUD Probe (LCONNECT ACE)")
    ap.add_argument("--addr", default=DEFAULT_ADDR)
    ap.add_argument("--scan", action="store_true")
    ap.add_argument("--target", default="8802")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--step", action="store_true")
    ap.add_argument("--state", type=int, default=1, help="f1 playback state (1=playing, 2=paused)")
    ap.add_argument("--title", default="")
    ap.add_argument("--artist", default=None)
    ap.add_argument("--vol", type=int, default=62)
    ap.add_argument("--f5", type=int, default=250)
    ap.add_argument("--f6", type=int, default=100)
    ap.add_argument("--interval", type=float, default=4.5)
    ap.add_argument("--listen", type=int, default=15)
    asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    main()