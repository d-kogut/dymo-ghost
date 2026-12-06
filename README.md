# dymo-ghost

**A ghost DYMO LabelWriter Wireless.** Your phone sees a wireless label printer that
doesn't exist, and your old USB **LabelWriter 450** does the printing.

The official **DYMO Connect** mobile app only prints to network printers such as the
LabelWriter Wireless. dymo-ghost runs next to a USB LabelWriter 450 (Raspberry Pi, any Linux
box, Docker, Proxmox LXC or a Mac with OrbStack). It announces itself on the LAN as a
LabelWriter Wireless, speaks its protocol on TCP 9100 and forwards every label to the 450.

```
iPhone (DYMO Connect)                    dymo-ghost                              LabelWriter 450
  │  mDNS: _pdl-datastream._tcp  ◄──────  "DYMO LabelWriter Wireless on DYMOLWWxxxxxx"
  │  TCP 9100, LWW/550 protocol  ───────► ESC parser ─► translate ─► USB ───────► LW450 protocol
  │  ◄── 32-byte status ────────────────  ◄── 1 status byte (ESC A) ─────────────
```

Built on the reverse-engineering work of [minlux/dymon](https://github.com/minlux/dymon).

> Not affiliated with DYMO. DYMO® and LabelWriter® are trademarks of Sanford, L.P.
> See [NOTICE.md](NOTICE.md).

[Polska wersja README](README.pl.md)

## Status

| | |
|---|---|
| DYMO Connect for **iOS** | ✅ finds the printer and prints: text labels (54×101 mm) and barcode labels in graphics mode (28×89 mm) |
| Real LabelWriter 450 | ✅ through libusb: macOS + OrbStack, and a QNAP NAS with a Portainer stack (`compose.yaml`) |
| Linux `usblp` (`/dev/usb/lp0`) | ✅ tested against a simulated LW450; same command stream as the libusb path |
| LW Wireless protocol | ✅ tested on real traffic: DYMO Label desktop ↔ real LabelWriter Wireless (from dymon's captures) and DYMO Connect for iOS ↔ dymo-ghost |
| DYMO Connect for Android | ❓ not tested yet |

## Quick start

### Raspberry Pi / Linux

```bash
lsusb | grep 0922        # 0922:0020 = LabelWriter 450 (0021 Turbo, 0022 Twin Turbo)
ls -l /dev/usb/lp0       # needs the usblp kernel module: sudo modprobe usblp

git clone --recurse-submodules https://github.com/d-kogut/dymo-ghost.git /opt/dymo-ghost
cd /opt/dymo-ghost
python3 -m venv .venv && .venv/bin/pip install .
sudo useradd --system --no-create-home --groups lp dymoghost

sudo -u dymoghost .venv/bin/dymo-ghost --device /dev/usb/lp0 -v     # foreground test
sudo cp contrib/dymo-ghost.service /etc/systemd/system/ && sudo systemctl enable --now dymo-ghost
```

If CUPS has the LW450 configured, remove it there: CUPS's USB backend takes the device away
from `usblp`. The optional `contrib/99-dymo-lw450.rules` gives the printer a stable
`/dev/dymo450` name.

### Docker Compose (Linux)

Images for amd64, arm64 and arm/v7 (32-bit Raspberry Pi OS) are published to
`ghcr.io/d-kogut/dymo-ghost`. Only [`compose.yaml`](compose.yaml) is needed:

```bash
curl -O https://raw.githubusercontent.com/d-kogut/dymo-ghost/main/compose.yaml
docker compose up -d && docker compose logs -f
```

`network_mode: host` is required: mDNS multicast doesn't cross Docker's NAT. Set
`DYMOGHOST_SERIAL` to any fixed 6 hex digits, so phones keep recognising the printer after
restarts.

The container finds the printer by its USB id through libusb, so it doesn't matter which USB
port it is plugged into, and it can be re-plugged while the container runs. For that it runs
as root with the host's `/dev/bus/usb` and access to USB devices (`device_cgroup_rules`). To
tie it to the host's usblp device node instead, see the comment at the end of `compose.yaml`. To build the image from a clone instead:
`docker compose -f compose.yaml -f compose.build.yaml up -d --build`.

### Portainer (QNAP, Synology, any Docker host)

No changes needed: `compose.yaml` works as a Portainer stack.

1. *Stacks → Add stack*, name `dymo-ghost`.
2. Either *Repository*: URL `https://github.com/d-kogut/dymo-ghost`, reference `refs/heads/main`,
   compose path `compose.yaml`, or *Web editor*: paste [`compose.yaml`](compose.yaml).
3. *Environment variables*:

   | Variable | Example | |
   |---|---|---|
   | `DYMOGHOST_SERIAL` | `A1B2C3` | 6 hex digits of the `DYMOLWWxxxxxx` name, keep it fixed |
   | `DYMOGHOST_ADVERTISE_IP` | `192.168.1.60` | the host's LAN IP; recommended on NASes, which have many bridge interfaces |
   | `DYMOGHOST_DEVICE` | `usb:0922:0021` | only to pick an exact model; default `usb` takes the first LW450 / 450 Turbo / 450 Twin Turbo |
   | `DYMOGHOST_DEBUG` | `1` | log every command |

4. *Deploy the stack*, then check the container log.

Any USB port works. The NAS itself must not share the printer: turn off its own USB printer
sharing, otherwise it competes for the device.

### macOS + OrbStack (printer on the Mac's USB)

OrbStack's kernel has no `usblp`, so dymo-ghost talks to the printer through libusb.
Multicast doesn't leave OrbStack's VM, so macOS itself announces the printer.

```bash
orbctl usb list                       # find "DYMO LabelWriter 450" (don't attach your network adapter!)
orbctl usb attach <ID>                # dedicated mode: macOS can't use the printer until detach
docker compose -f compose.orbstack.yaml up -d
nohup contrib/macos-advertise.sh > data/advertise.log 2>&1 &      # Bonjour via dns-sd -P
docker logs -f dymo-ghost
```

### Proxmox LXC

On the host: `modprobe usblp` (and add it to `/etc/modules`). Then pass the device to the container:

```bash
pct set <ID> --dev0 /dev/usb/lp0,gid=7,mode=0660        # Proxmox VE 8.1+
```

Inside the container, install it as on a Raspberry Pi. The container must be bridged into the
same L2 network/VLAN as the phones.

## Options

Run `dymo-ghost --help`. Every option also has a `DYMOGHOST_*` environment variable.

| Option | |
|---|---|
| `--device /dev/usb/lp0` | LW450 via usblp (default) |
| `--device usb` / `usb:0922:0020` | LW450 via libusb (OrbStack, or no usblp) |
| `--pbm-dir DIR` | also save every label as PBM; without `--device`: dry run, no printer |
| `--serial A1B2C3` | 6 hex digits of the `DYMOLWWxxxxxx` name (default: from the host MAC) |
| `--instance-name`, `--hostname`, `--txt KEY=VALUE` | change the Bonjour announcement without code changes |
| `--advertise-ip` | IPv4 in the mDNS A record (default: autodetect) |
| `--no-mdns` | don't announce (e.g. macOS or avahi does it) |
| `--dump-raw DIR` | save the raw bytes of every TCP connection |
| `--status-timeout 1.0` | max. seconds per printer status query |
| `-v` | log every command and status reply |

## Printing from DYMO Connect

1. Put the phone on the same network/VLAN as dymo-ghost.
2. On iOS, enable *Settings → Privacy & Security → Local Network → DYMO Connect*. Without it,
   iOS silently blocks Bonjour.
3. In the app, add a printer. **DYMO LabelWriter Wireless** shows up. Pick the label type that
   is loaded in the 450 and print.

What the log shows: about every 30 s the app polls the status (`ESC A 0`). A print job looks
like `ESC A 1` → `ESC s job_id=…` → `ESC D … lines=… dots=…` → `ESC G` → `ESC A 0` → `ESC E` → `ESC Q`.

## Troubleshooting

**The app doesn't find the printer**
- Check the announcement from another machine: `dns-sd -B _pdl-datastream._tcp` (macOS) or
  `avahi-browse -rt _pdl-datastream._tcp` (Linux).
- Phone and dymo-ghost must be in the same VLAN. Otherwise enable an mDNS reflector (e.g.
  UniFi *Multicast DNS*) and allow TCP 9100.
- Wi-Fi multicast can be lossy. A wired dymo-ghost host is the most reliable setup.
- Fully close and reopen the app; it can remember a printer as unavailable.

**It worked, then the printer disappeared from the app**
Look for `LW450 did not answer ESC A` or `LW450 status query failed` in the log. The app
drops printers that answer status requests slowly. A hung LW450 doesn't even answer USB
control requests. Power-cycle the printer (OrbStack re-attaches it), then restart dymo-ghost.

**It connects but doesn't print**
Look for `UNKNOWN`, `stray bytes` or `ESC V / ESC U requested` in the log. Decode a dump:

```bash
python3 -m dymoghost.decode data/dumps/<file>.bin --pbm-dir /tmp/decoded
```

## Debugging network traffic

- `-v` logs every command and every status reply as hex.
- `--dump-raw DIR`, then `python3 -m dymoghost.decode`.
- `sudo tcpdump -i eth0 -w lww.pcap 'tcp port 9100 or udp port 5353'`, then Wireshark with
  the filters `tcp.port == 9100` or `mdns`.
- To save a stream from Wireshark: *Follow → TCP Stream* → phone → printer → *Raw* → *Save as*,
  then run `python3 -m dymoghost.decode file.bin`.
- iPhone traffic itself: connect it to a Mac by cable, run `rvictl -s <UDID>`, capture
  `rvi0` in Wireshark, finish with `rvictl -x <UDID>`.

## Testing without hardware

[dymon](https://github.com/minlux/dymon)'s `dymon_pbm` speaks the LabelWriter Wireless protocol,
which makes it a good stand-in for the phone:

```bash
cmake -S third_party/dymon -B build/dymon && cmake --build build/dymon --target dymon_pbm
build/dymon/dymon_pbm --net <dymo-ghost-ip> third_party/dymon/doc/eagle_25x25.pbm
```

The automated tests simulate an LW450 on a pseudo-terminal (`tests/lw450_sim.py`):

```bash
python3 -m unittest discover -s tests -v
DYMON_PBM=build/dymon/dymon_pbm python3 -m unittest discover -s tests -v   # + dymon end-to-end test (needs port 9100)
```

## How the protocol is translated

| LabelWriter Wireless (from the app) | LabelWriter 450 (USB) |
|---|---|
| `ESC A m` → 32-byte reply | `ESC A` → 1 status byte (ready, paper, jam) → 32-byte LWW status |
| `ESC s <job id>` | job start: `ESC Q 00 00`, `ESC B 0` (like DYMO's own driver / dymon) |
| `ESC C <percent>` / `ESC e` | `ESC c/d/e/g` (75 / 87.5 / 100 / 112.5 %) |
| `ESC L <u16 LE>` | `ESC L <u16 BE>`; `0` (iOS: "normal labels") → 450 default 3058, always sent |
| `ESC h` / `ESC i` | unchanged (300×300 / 300×600 dpi) |
| `ESC M`, `ESC T`, `ESC n`, `ESC q`, `ESC o` | state and log only |
| `ESC D bpp align lines dots` + bitmap | `ESC D <bytes per line>` + one `SYN` line per bitmap row |
| `ESC G` / `ESC E` | unchanged |
| `ESC Q` | end of job, printer lock released |

Locking works as on the LWW/550: while one client prints, `ESC A 1` from another one gets
status 5 ("lock not granted").

## Limitations

- `ESC V` (version) is answered in the LW550 format with firmware version 0. DYMO Connect for
  macOS asks for it before every job (without an answer it waits ~27 s), and with version 0 its
  driver keeps raster compression off. `ESC U` (NFC SKU, LW550 only) gets no reply.
- 1 bpp only, max. 672 dots wide (56 mm head, same as the LWW).
- No printer web page (port 80), no access-point mode.

## Project layout

```
dymoghost/protocol.py   LWW stream parser (ESC commands, ESC D bitmap)
dymoghost/status.py     32-byte LWW status, LW450 status decoding
dymoghost/backends.py   LW450 via usblp or libusb (port of dymon's lw450flavor), PBM output
dymoghost/server.py     TCP 9100 server, sessions, printer lock
dymoghost/mdns.py       Bonjour announcement (_pdl-datastream._tcp)
dymoghost/decode.py     decoder for raw dumps
tests/                  tests, LW450 simulator, fixtures from real LWW and DYMO Connect traffic
contrib/                systemd unit, udev rule, macOS Bonjour script
third_party/dymon       minlux/dymon (git submodule)
```

## License

MIT, see [LICENSE](LICENSE). Third-party notices and trademarks: [NOTICE.md](NOTICE.md).
