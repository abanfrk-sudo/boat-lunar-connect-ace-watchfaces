\# Custom Watch-Face Toolkit for boAt Lunar Connect Ace (EastApex BLE)



Python tools and protocol notes for inspecting, building, and uploading custom watch faces to the \*\*boAt Lunar Connect Ace\*\* (`LCONNECT ACE`, firmware `AP0.1B1.9R0.5`) directly over Bluetooth Low Energy—without using the vendor app.



!\[Custom watch face preview](docs/composite\_preview.png)



> \*\*Disclaimer:\*\* Educational/interoperability project for hardware I own. This repository contains no vendor APKs, stock watch-face binaries, captured Bluetooth logs, or copyrighted fonts. Watch-face uploads write to the dial slot (`0x9902`) rather than firmware, though you should keep a backup of your own captured template `.bin`.



\## Target Hardware



| Spec | Value |

| --- | --- |

| Device | boAt Lunar Connect Ace (`LCONNECT ACE`) |

| Firmware tested | `AP0.1B1.9R0.5` |

| Display | 1.43" round AMOLED, `466 × 466` px |

| Protocol / Companion | EastApex (`EA ... EF` framing + Protobuf) / boAt Crest (`com.coveiot.android.boat`) |

| Connectivity | BLE 5.1 |



\## Repository Layout



```text

boat-lunar-connect-ace-watchfaces/

├── README.md

├── PROTOCOL.md

├── LICENSE

├── requirements.txt

├── .gitignore

├── docs/

│   ├── composite\_preview.png

│   └── cmf\_digits\_sheet.png

├── examples/

│   └── wf\_config.example.json

├── probes/

│   ├── music\_hud\_probe.py     # Experimental mid=2003 Music Control HUD probe

│   └── ascii\_hud\_probe.py     # Experimental ASCII fallback probe

└── src/

&#x20;   ├── analyze\_wf.py          # Header, CRC16-CCITT \& chunk inspection

&#x20;   ├── unpack\_wf.py           # Extracts template layers/sprites to PNGs

&#x20;   ├── inspect\_wf.py          # Sequential chunk walker \& format summary

&#x20;   ├── map\_digital.py         # Renders widget contact sheets from digital templates

&#x20;   ├── pack\_bg.py             # Replaces 466x466 background \& 280x280 preview

&#x20;   ├── pack\_hands.py          # Replaces analog RGBA hand sprites

&#x20;   ├── pack\_digits.py         # Replaces 20x44 RGB565 digits

&#x20;   ├── build\_wf.py            # Config-driven analog watch-face builder

&#x20;   ├── build\_cmf\_wf.py        # Stacked digital watch-face builder

&#x20;   └── upload\_wf.py           # BLE GATT uploader (bleak + CRC16-CCITT)

```



\## Verified Templates \& Transfer Speed



Capture your own base `.bin` template from your watch via Android's Bluetooth HCI snoop log (see below):



| Template Type | Size | Upload Flags (`mid=9001`) | Typical Time |

| --- | --- | --- | --- |

| Analog template | `641,044` B (`313 × 2,048 + 20` B) | `--f5-hi 0x0511 --f6 0xA001` | \~54 s (at \~11.9 KB/s) |

| Digital template | `1,010,648` B | `--f5-hi 0x06a5 --f6 0x06a00000` | \~85 s |



See \[`PROTOCOL.md`](PROTOCOL.md) for GATT handles, framing, handshake flow, and binary descriptor offsets.



\## Quickstart



\### 1. Install Dependencies

```powershell

python -m pip install -r requirements.txt

```



\### 2. Extract Your Own Base Template

1\. Enable \*\*Bluetooth HCI snoop log\*\* in Android Developer Options and toggle phone Bluetooth off/on.

2\. Push one analog or digital watch face using boAt Crest.

3\. Pull a bug report via ADB (`adb bugreport watchface\_capture.zip`), extract `btsnoop\_hci.log` (or `.log.last`), and isolate outgoing bulk writes to the `0x9902` value handle (`0x0021` on tested firmware) in Wireshark / `tshark`.

4\. Confirm the reconstructed `.bin` size matches `f3` in the `mid=9001` start packet and keep an unmodified backup.



\### 3. Scan \& Upload (Phone Bluetooth OFF, PC Bluetooth ON)

Pass your watch's MAC via `--addr` or the `WATCH\_MAC` environment variable:



```powershell

$env:WATCH\_MAC = "XX:XX:XX:XX:XX:XX"



\# Read-only GATT UUID \& MTU check

python src\\upload\_wf.py --scan



\# Analog dial: copy examples\\wf\_config.example.json to wf\_config.json locally,

\# replace XX:XX:XX:XX:XX:XX (or leave "addr" empty to read WATCH\_MAC),

\# and set "script": "src/upload\_wf.py" if running from the repo root

python src\\build\_wf.py



\# Stacked digital dial (supply your own local TTF/OTF fonts if desired)

python src\\build\_cmf\_wf.py --font YourLabelFont.ttf --time-font YourDisplayFont.ttf



\# Upload the generated .bin (check the output filename printed by the builder)

python src\\upload\_wf.py --send cmf\_bubble\_wf.bin --f5-hi 0x06a5 --f6 0x06a00000

```



Wait for `\[DONE ACK] watch accepted watch face (f2=5)`. To revert, re-upload your backed-up stock `.bin` or sync any watch face in boAt Crest.



\## Sample Digits Preview



!\[Rendered stacked digital digits sheet](docs/cmf\_digits\_sheet.png)



\## Known Limitations \& Safety



\- Proprietary watch faces are passive asset containers, not executable apps.

\- Firmware patching / debloating is intentionally out of scope due to high brick risk on a sealed IP68 watch without confirmed recovery/DFU or debug pads.

\- Avoid sending guessed `f1` transfer types (other than `7` for watch faces) to `mid=9001`.



\## Roadmap



\- \[x] Phase 1: BLE GATT \& EastApex packet protocol mapping

\- \[x] Phase 2: Custom analog \& digital watch-face builders + BLE uploader

\- \[ ] Phase 3: Experimental navigation text over Music Control (`mid=2003` on `0x8802`)



\## References



\- \[`udaysinh-git/boat-watch`](https://github.com/udaysinh-git/boat-watch) — Community inspiration for boAt/CoveIoT BLE reverse engineering.



\## License



MIT License — applies strictly to the original scripts and documentation in this repository.

