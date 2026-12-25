\# EastApex BLE \& Watch-Face Binary Notes (`LCONNECT ACE`)



Tested on the \*\*boAt Lunar Connect Ace\*\* (`LCONNECT ACE`, firmware `AP0.1B1.9R0.5`, companion app `com.coveiot.android.boat`).



\## GATT Characteristics \& Wireshark Handles



| Characteristic | Observed ATT Value Handle | Role |

| --- | --- | --- |

| `0x8801` | `0x0014` | Commands and upload pre-check (`mid=2, f1=9` -> `mid=9`) |

| `0x8802` (media channel) | `0x0017` | Music / media-status updates (`mid=2003`) |

| `0x9901` | `0x001e` | Bulk transfer control (`mid=9001` start / `mid=9000` ACKs) |

| `0x9902` | `0x0021` | Bulk watch-face binary payload (`Write Command`, opcode `0x52`) |



\## Packet Framing



`\[0xEA] \[uint16 LE length] \[uint16 LE message\_id] \[Protobuf payload...] \[0xEF]`



\## Watch-Face Upload Handshake



1\. \*\*Pre-check (`0x8801`):\*\* Send `mid=2, f1=9`. Watch replies `mid=9, f2=53` (likely a readiness or battery % check).

2\. \*\*Start (`0x9901`):\*\* Send `mid=9001` with:

&#x20;  - `f1 = 7` (watch-face transfer type)

&#x20;  - `f3 = f4 = file\_size`

&#x20;  - `f5 = (f5\_hi << 16) | crc16\_ccitt(data)`

&#x20;  - `f6` (likely slot ID or flag: `0xA001` analog, `0x06a00000` digital)

&#x20;  - `f7 = 2048` (block size), `f8 = 1` (likely apply/overwrite flag), `f9 = 1`

3\. \*\*Ready ACK (`0x9901`):\*\* Watch replies `mid=9000, f1=9001` (\~129 ms later in capture).

4\. \*\*Data loop (`0x9902`):\*\* Send each `2,048`-byte block as `16 × 125 B` + `1 × 48 B` chunks (default pacing `--delay 0.005`), then wait for `mid=9000, f1=9001, f2=3, f3=<bytes\_received>`.

5\. \*\*Tail \& finish (`0x9902` -> `0x9901`):\*\* Send remaining tail bytes (`20 B` on the `641,044 B` analog template) and wait for `mid=9000, f1=9001, f2=5` (\~111 ms later in capture).



Observed analog transfer throughput: `641,044 B` (`313 × 2,048 + 20 B`) in `\~53.9 s` (`\~11.9 KB/s`).



\## Checksum



\- Lower 16 bits of `f5`: confirmed \*\*CRC-16/CCITT-FALSE\*\* (`init=0xFFFF`, `poly=0x1021`) over the entire `.bin` file (`0x5f81` on the captured analog template).

\- Upper 16 bits of `f5`: unconfirmed (`0x0511` analog, `0x06a5` digital).



\## Binary Container Format



\- Header block: `0x000000..0x0020B3` (`8,372` bytes; `HDR\_END = 0x0020B4`).

\- Element draw-order list: `0x008C..0x00B3` (up to 40 entries).

\- All descriptor offsets are \*\*relative to `HDR\_END` (`0x0020B4`)\*\*.

\- Each image chunk starts with a \*\*20-byte sub-header\*\* (`<5I`: `w0, px\_len, data\_rel, z, w4`):

&#x20; - `cf = w0 \& 0x1F`

&#x20; - `w = (w0 >> 10) \& 0x7FF`

&#x20; - `h = (w0 >> 21) \& 0x7FF`

&#x20; - `cf = 0x15` (`w0 == w4`): little-endian `RGB565`

&#x20; - `cf = 0x04` (`w4 \& 0x1F == 0x08`): 32-bit `RGBA`



\### Analog Template Layout (`641,044` B / `0x09C814`, ID `0040305526` at `0x08`)



| Element | Descriptor Offset | Relative Offset | Abs Offset | Chunk Size (incl. 20 B hdr) | Notes |

| --- | --- | --- | --- | --- | --- |

| Preview | `0x00B4` | `0x000000` | `0x0020B4` | `156,820` (`0x26494`) | `280 × 280` RGB565 LE |

| Background | `0x00BC` | `0x026494` | `0x028548` | `434,332` (`0x6A09C`) | `466 × 466` RGB565 LE |

| Digits `0–9` | `0x00C0..0x00F7` | `0x090530..0x0943C4` | `0x0925E4..0x096478` | `10 × 1,780` (`0x4588`) | `20 × 44` RGB565 LE (`1,760` B px each) |

| Minute hand | `0x0148..0x015F` | `0x094AB8` | `0x096B6C` | `11,156` (`0x2B94`) | `12 × 232` RGBA, `x=227, y=33`, pivot `(6, 200)`, `360°` |

| Hour hand | `0x0160..0x0177` | `0x09764C` | `0x099700` | `12,564` (`0x3114`) | `28 × 112` RGBA, `x=219, y=150`, pivot `(14, 83)`, `360°` |



Hand descriptors pack `<HHHIHHHHHH` (`x, y, z0, rel, h, w, z1, deg, px, py`) after the 2-byte type header, centering both pivots on `(233, 233)`.



\### Digital Template Structs (`1,010,648` B, ID `00105`)



\- `0x01` static image descriptor (12 B): `<BBHHHI` (`0x01, 0x00, x, y, 0, rel`); header slot `0x00B4` holds `<BBHII` (`0x01, 0x00, 0x0000, prev\_rel, bg\_rel`).

\- `0x06` multi-frame widget descriptor (132 B): `<BBHHH` (`0x06, subtype, x, y, 0`) + up to 31 `uint32` relative chunk offsets.



| Type / Subtype | Offset in Template | Frames | Role / Status |

| --- | --- | --- | --- |

| `0x06 0x01` | `0x00C0` | 2 | Hour tens (`0`–`1`) |

| `0x06 0x02` | — | 10 | Hour ones (`0`–`9`) |

| `0x06 0x03` / `0x04` | — | 6 / 10 | Minute tens / Minute ones |

| `0x06 0x18` | `0x02D0` | 2 | Unconfirmed |

| `0x01 0x00` | `0x0354` | 1 | Static colon |

| `0x06 0x1F` | `0x0360` | 7 | Weekday |

| `0x06 0x07` | `0x03E4` | 12 | Month |

| `0x06 0x0A` / `0x0B` | — | 10 / 10 | Day tens / Day ones |

| `0x06 0x00` (×3) | `0x0570` | 13 | Unconfirmed (`14×28` to `32×28` RGBA; likely temperature) |

| `0x06 0x06` | `0x06FC` | 11 | Unconfirmed (`48×48` RGBA; likely weather or battery icon) |

| `0x01 0x00` | `0x090C` | 1 | Static unit |

| `0x06 0x29`–`0x2B` | — | 10 each | 3-digit readout (`18×22` RGBA; likely battery %, HR, steps, or kcal) |

| `0x06 0x0C`–`0x0E` | — | 10 each | 3-digit readout (`18×22` RGBA; likely battery %, HR, steps, or kcal) |



Verify frame order (`SUN` vs `MON` for `0x06 0x1F`, `JAN` index for `0x06 0x07`) and unconfirmed subtypes on your own template with `map\_digital.py`.



\## Experimental Music Control HUD Notes (`mid=2003`)



Two test payloads on `0x8802` rendered cleanly on the watch:

\- `f3 = "<<< 150m\\nMG Rd"`, `f4 = "ETA 6m - 2.4km"` (14 chars)

\- `f3 = "<<< 150m\\nMG Rd 6m"`, no `f4` (17 chars)



Both shared 7-bit ASCII, a single `\\n`, lines `<= 8` chars, and no punctuation such as `=`, `|`, `\\`, `/`, `(`, `)`, `\[`, `]`, or `\*`. Further character-set and line-length isolation is in progress.



