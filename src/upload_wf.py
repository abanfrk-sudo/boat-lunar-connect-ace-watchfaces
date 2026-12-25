import os
import argparse
import asyncio
import struct
import time
from pathlib import Path
from bleak import BleakClient, BleakScanner

DEFAULT_ADDR = os.environ.get("WATCH_MAC", "")
BLOCK_SIZE = 2048
CHUNK_SIZE = 125

def crc16_ccitt(buf: bytes) -> int:
    crc = 0xFFFF
    for x in buf:
        crc ^= x << 8
        for _ in range(8):
            crc = (((crc << 1) ^ 0x1021) & 0xFFFF) if (crc & 0x8000) else ((crc << 1) & 0xFFFF)
    return crc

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

def f_varint(num: int, val: int) -> bytes:
    return varint((num << 3) | 0) + varint(val)

def ea_frame(mid: int, payload: bytes) -> bytes:
    body = struct.pack("<H", mid) + payload
    return b"\xea" + struct.pack("<H", len(body)) + body + b"\xef"

def parse_proto(buf: bytes) -> dict:
    i, fields = 0, {}
    def rv():
        nonlocal i
        val = shift = 0
        while i < len(buf):
            b = buf[i]; i += 1
            val |= (b & 0x7F) << shift
            if not (b & 0x80):
                return val
            shift += 7
        raise ValueError("truncated varint")
    try:
        while i < len(buf):
            tag = rv()
            fn, wt = tag >> 3, tag & 7
            if wt == 0:
                fields[fn] = rv()
            elif wt == 2:
                ln = rv(); fields[fn] = buf[i:i + ln]; i += ln
            elif wt == 5:
                fields[fn] = int.from_bytes(buf[i:i + 4], "little"); i += 4
            elif wt == 1:
                fields[fn] = int.from_bytes(buf[i:i + 8], "little"); i += 8
            else:
                break
    except Exception:
        pass
    return fields

def find_char(client: BleakClient, short_hex: str):
    target = short_hex.lower()
    for svc in client.services:
        for ch in svc.characteristics:
            if ch.uuid[4:8].lower() == target:
                return ch
    return None

async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--addr", default=DEFAULT_ADDR)
    ap.add_argument("--scan", action="store_true", help="Only connect and list GATT UUIDs")
    ap.add_argument("--send", type=Path, help="Path to 641044-byte watchface .bin")
    ap.add_argument("--f5-hi", type=lambda x: int(x, 0), default=0x0511)
    ap.add_argument("--f6", type=lambda x: int(x, 0), default=0xA001)
    ap.add_argument("--delay", type=float, default=0.005, help="Seconds between 125B chunks")
    args = ap.parse_args()

    print(f"Searching for {args.addr}...")
    dev = None
    devices = []
    for attempt in range(1, 4):
        devices = await BleakScanner.discover(timeout=8.0)
        for d in devices:
            if d.address.strip().upper() == args.addr.strip().upper():
                dev = d
                break
        if not dev and args.addr.strip().upper() == DEFAULT_ADDR.strip().upper():
            for d in devices:
                if d.name and "LCONNECT ACE" in d.name.upper():
                    dev = d
                    break
        if dev:
            break
        print(f"  Attempt {attempt}/3 did not see {args.addr}, retrying...")

    if not dev:
        print("Still not found. Nearby devices:")
        for d in devices:
            print(f"  {d.address}  {d.name}")
        return

    print(f"Found: {dev.address}  {dev.name}")

    async with BleakClient(dev, timeout=15.0) as client:
        print(f"Connected! MTU={client.mtu_size}")
        if args.scan or not args.send:
            for svc in client.services:
                print(f"SVC {svc.uuid}")
                for ch in svc.characteristics:
                    print(f"  CHR {ch.uuid}  props={ch.properties}")
            return

        c_8801 = find_char(client, "8801")
        c_9901 = find_char(client, "9901")
        c_9902 = find_char(client, "9902")
        if not (c_8801 and c_9901 and c_9902):
            print("Missing expected characteristic(s):", c_8801, c_9901, c_9902)
            print("Re-run with --scan to inspect exact UUIDs.")
            return

        data = args.send.read_bytes()
        crc = crc16_ccitt(data)
        f5 = (args.f5_hi << 16) | crc
        print(f"File: {args.send} ({len(data)} bytes) | crc16_ccitt=0x{crc:04x} | f5=0x{f5:08x} | f6=0x{args.f6:04x}")

        pre_evt = asyncio.Event()
        ready_evt = asyncio.Event()
        ack_evt = asyncio.Event()
        done_evt = asyncio.Event()
        last_ack = -1

        def on_notify(_sender, raw: bytearray):
            nonlocal last_ack
            if len(raw) < 6 or raw[0] != 0xEA or raw[-1] != 0xEF:
                print(f"  [NOTIFY raw] {raw.hex()}")
                return
            mid = int.from_bytes(raw[3:5], "little")
            f = parse_proto(bytes(raw[5:-1]))
            if mid == 9:
                print(f"  [PRE-CHECK] mid=9 {f}")
                pre_evt.set()
            elif mid == 9000 and f.get(1) == 9001:
                st = f.get(2)
                if st is None:
                    print("  [READY ACK] watch ready for data")
                    ready_evt.set()
                elif st == 3:
                    last_ack = f.get(3, -1)
                    ack_evt.set()
                elif st == 5:
                    print("  [DONE ACK] watch accepted watch face (f2=5)")
                    done_evt.set()
                else:
                    print(f"  [UNEXPECTED STATUS] f2={st} fields={f} raw={raw.hex()}")
            else:
                print(f"  [NOTIFY] mid={mid} {f}")

        await client.start_notify(c_8801, on_notify)
        await client.start_notify(c_9901, on_notify)
        await asyncio.sleep(0.3)

        # Optional pre-check matching F535 -> F537
        await client.write_gatt_char(c_8801, ea_frame(2, f_varint(1, 9)), response=False)
        try:
            await asyncio.wait_for(pre_evt.wait(), timeout=3.0)
        except asyncio.TimeoutError:
            print("  (no mid=9 reply, continuing...)")

        start_payload = b"".join([
            f_varint(1, 7),
            f_varint(3, len(data)),
            f_varint(4, len(data)),
            f_varint(5, f5),
            f_varint(6, args.f6),
            f_varint(7, BLOCK_SIZE),
            f_varint(8, 1),
            f_varint(9, 1),
        ])
        await client.write_gatt_char(c_9901, ea_frame(9001, start_payload), response=False)
        await asyncio.wait_for(ready_evt.wait(), timeout=5.0)

        t0 = time.monotonic()
        for off in range(0, len(data), BLOCK_SIZE):
            blk = data[off:off + BLOCK_SIZE]
            expected = off + len(blk)
            ack_evt.clear()
            for i in range(0, len(blk), CHUNK_SIZE):
                await client.write_gatt_char(c_9902, blk[i:i + CHUNK_SIZE], response=False)
                if args.delay > 0:
                    await asyncio.sleep(args.delay)

            if len(blk) == BLOCK_SIZE:
                deadline = time.monotonic() + 5.0
                while last_ack != expected:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise TimeoutError(f"Timed out waiting for ACK {expected} (last={last_ack})")
                    await asyncio.wait_for(ack_evt.wait(), timeout=rem)
                    ack_evt.clear()
                if (expected // BLOCK_SIZE) % 25 == 0 or expected == len(data) - 20:
                    pct = expected / len(data) * 100
                    print(f"  Sent {expected}/{len(data)} bytes ({pct:5.1f}%) in {time.monotonic() - t0:.1f}s")

        await asyncio.wait_for(done_evt.wait(), timeout=10.0)
        print(f"Transfer finished in {time.monotonic() - t0:.1f}s!")

if __name__ == "__main__":
    asyncio.run(main())