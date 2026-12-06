"""python3 -m dymoghost - LabelWriter Wireless emulator for a USB LabelWriter 450."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys

from . import __version__
from .backends import lw450_backend, PbmDirBackend, TeeBackend
from .mdns import MdnsAdvertiser, default_serial, default_txt, detect_ip
from .server import LwwServer, ServerContext

log = logging.getLogger("dymoghost")


def env(name: str, default=None):
    return os.environ.get(name, default)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="dymo-ghost",
        description="Emulate a DYMO LabelWriter Wireless on TCP 9100 + mDNS and print on a USB LabelWriter 450.",
    )
    out = p.add_argument_group("output")
    out.add_argument("--device", default=env("DYMOGHOST_DEVICE"),
                     help="LW450: /dev/usb/lpN (usblp) or usb / usb:0922:0020 (libusb, e.g. OrbStack) "
                          "[env DYMOGHOST_DEVICE, default /dev/usb/lp0 unless --pbm-dir only]")
    out.add_argument("--pbm-dir", default=env("DYMOGHOST_PBM_DIR"),
                     help="also save every label as PBM here; without --device: dry run, no printer [env DYMOGHOST_PBM_DIR]")
    out.add_argument("--status-timeout", type=float, default=float(env("DYMOGHOST_STATUS_TIMEOUT", "1.0")),
                     help="max. seconds for a LW450 status query (default 1.0)")

    net = p.add_argument_group("network")
    net.add_argument("--bind", default=env("DYMOGHOST_BIND", "0.0.0.0"), help="listen address (default 0.0.0.0)")
    net.add_argument("--port", type=int, default=int(env("DYMOGHOST_PORT", "9100")), help="TCP port (default 9100)")
    net.add_argument("--idle-timeout", type=float, default=60.0, help="close silent connections after N s")

    md = p.add_argument_group("mDNS / Bonjour")
    md.add_argument("--no-mdns", action="store_true", default=env("DYMOGHOST_NO_MDNS") == "1",
                    help="don't advertise (e.g. when avahi publishes the service) [env DYMOGHOST_NO_MDNS=1]")
    md.add_argument("--serial", default=env("DYMOGHOST_SERIAL"),
                    help="6 hex digits for the DYMOLWWxxxxxx name (default: from this host's MAC)")
    md.add_argument("--hostname", default=env("DYMOGHOST_HOSTNAME"), help="mDNS host name without .local (default DYMOLWW<serial>)")
    md.add_argument("--instance-name", default=env("DYMOGHOST_INSTANCE"),
                    help='Bonjour instance name (default "DYMO LabelWriter Wireless on <hostname>")')
    md.add_argument("--advertise-ip", default=env("DYMOGHOST_ADVERTISE_IP"), help="IPv4 to advertise (default: autodetect)")
    md.add_argument("--txt", action="append", default=[], metavar="KEY=VALUE",
                    help="add/override a TXT record entry; empty value removes the key (repeatable)")

    dbg = p.add_argument_group("debugging")
    dbg.add_argument("--dump-raw", default=env("DYMOGHOST_DUMP_DIR"),
                     help="save the raw bytes of every TCP connection here [env DYMOGHOST_DUMP_DIR]")
    dbg.add_argument("-v", "--debug", action="store_true", default=env("DYMOGHOST_DEBUG") == "1",
                     help="log every command and status reply [env DYMOGHOST_DEBUG=1]")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p.parse_args(argv)


def build_backend(args: argparse.Namespace):
    backends = []
    device = args.device or (None if args.pbm_dir else "/dev/usb/lp0")
    if device:
        backends.append(lw450_backend(device, args.status_timeout))
    if args.pbm_dir:
        backends.append(PbmDirBackend(args.pbm_dir))
    return backends[0] if len(backends) == 1 else TeeBackend(*backends)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    if not args.debug:
        logging.getLogger("zeroconf").setLevel(logging.WARNING)

    backend = build_backend(args)
    ctx = ServerContext(backend, dump_dir=args.dump_raw, idle_timeout=args.idle_timeout)
    server = LwwServer((args.bind, args.port), ctx)
    log.info("dymo-ghost %s listening on %s:%d, backend %s", __version__, args.bind, args.port, backend.name)

    adv = None
    if not args.no_mdns:
        serial = (args.serial or default_serial()).upper()
        hostname = args.hostname or f"DYMOLWW{serial}"
        instance = args.instance_name or f"DYMO LabelWriter Wireless on {hostname}"
        txt = default_txt()
        for item in args.txt:
            key, _, value = item.partition("=")
            if value:
                txt[key] = value
            else:
                txt.pop(key, None)
        adv = MdnsAdvertiser(instance, hostname, args.advertise_ip or detect_ip(), args.port, txt)
        adv.start()

    def _stop(signum, frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        log.info("shutting down")
        if adv:
            adv.stop()
        # don't cut a USB transfer in half: wait until no session uses the printer
        if not ctx.arbiter.acquire(object(), timeout=5.0):
            log.warning("printer still in use after 5s, exiting anyway")
        server.server_close()
        backend.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
