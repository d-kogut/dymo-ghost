# Test fixtures

Raw client → printer byte streams on TCP 9100.

| File | Source |
|---|---|
| `lww_desktop_1label.bin`, `lww_desktop_3labels.bin` | DYMO Label (desktop) printing to a **real LabelWriter Wireless**, extracted from `third_party/dymon/doc/wireshark/dymo_1_3_3leer.pcapng` (minlux/dymon, MIT) |
| `lww_desktop_3labels_replies.txt` | The real printer's 32-byte status replies from the same capture, one per line (hex) |
| `ios_dymo_connect_99014_text.bin` | DYMO Connect for iOS printing "ABC" on a 54×101 mm label (text mode 300×300 dpi), recorded with `--dump-raw` |
| `ios_dymo_connect_30252_graphics.bin` | DYMO Connect for iOS printing a price label with an EAN barcode on a 28×89 mm label (graphics mode 300×600 dpi) |
| `ios_dymo_connect_status_poll.bin` | DYMO Connect for iOS polling the printer status (`ESC A 0`), which it does about every 30 s |

Decode any of them with `python3 -m dymoghost.decode <file> --pbm-dir /tmp/out`.
