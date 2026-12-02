"""mDNS/Bonjour advertisement as a LabelWriter Wireless.

What we know about discovery:
  * DYMO's SDK (same .NET code base as DYMO Connect Mobile) browses
    `_pdl-datastream._tcp.local.` (Zeroconf library, constant `SvcName`) and
    references the TXT key `usb_MDL` and the string "LabelWriter Wireless".
  * A real LWW answers as host `DYMOLWW<6 hex>.local` (dymon pcaps: DYMOLWW10A952).
  * The LW550 Technical Reference names network printers
    "<model> on <hostname>", e.g. "DYMO LabelWriter 550 Turbo on DYMOLW550T<MAC>E".
Everything else (exact instance name and TXT set of a real LWW) is a best guess
and can be overridden from the command line.
"""

from __future__ import annotations

import hashlib
import logging
import socket
import uuid

log = logging.getLogger("dymoghost.mdns")

SERVICE_TYPE = "_pdl-datastream._tcp.local."
MODEL = "LabelWriter Wireless"


def default_serial() -> str:
    """6 hex digits from this machine's MAC, like the suffix of DYMOLWW10A952.

    Must be stable across restarts (the app remembers the printer), so when no
    real MAC is available fall back to a hash of the host name.
    """
    node = uuid.getnode()
    random_node = (node >> 40) & 1  # uuid sets the multicast bit on a random fallback
    if not random_node and node & 0xFFFFFF:
        return f"{node & 0xFFFFFF:06X}"
    return hashlib.sha1(socket.gethostname().encode()).hexdigest()[:6].upper()


def detect_ip() -> str:
    """IPv4 of the interface the kernel would use for mDNS multicast (no packet is sent)."""
    for target in (("224.0.0.251", 5353), ("10.255.255.255", 1)):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(target)
            ip = s.getsockname()[0]
            if ip and not ip.startswith(("0.", "127.")):
                return ip
        except OSError:
            pass
        finally:
            s.close()
    raise RuntimeError("cannot detect LAN IP address, pass --advertise-ip")


def default_txt() -> dict[str, str]:
    # Bonjour Printing Specification keys, filled like a DYMO USB device ID
    return {
        "txtvers": "1",
        "qtotal": "1",
        "ty": f"DYMO {MODEL}",
        "product": f"(DYMO {MODEL})",
        "usb_MFG": "DYMO",
        "usb_MDL": MODEL,
    }


class MdnsAdvertiser:
    def __init__(self, instance: str, hostname: str, ip: str, port: int, txt: dict[str, str]) -> None:
        self.instance = instance
        self.hostname = hostname
        self.ip = ip
        self.port = port
        self.txt = txt
        self._zc = None
        self._info = None

    def start(self) -> None:
        from zeroconf import IPVersion, ServiceInfo, Zeroconf

        self._info = ServiceInfo(
            SERVICE_TYPE,
            f"{self.instance}.{SERVICE_TYPE}",
            addresses=[socket.inet_aton(self.ip)],
            port=self.port,
            properties=self.txt,
            server=f"{self.hostname}.local.",
        )
        self._zc = Zeroconf(interfaces=[self.ip], ip_version=IPVersion.V4Only)
        self._zc.register_service(self._info, allow_name_change=True)
        log.info('mDNS: "%s" %s -> %s.local (%s:%d)', self._info.name.removesuffix("." + SERVICE_TYPE),
                 SERVICE_TYPE, self.hostname, self.ip, self.port)
        log.info("mDNS TXT: %s", " ".join(f"{k}={v}" for k, v in self.txt.items()))

    def stop(self) -> None:
        if self._zc:
            try:
                self._zc.unregister_service(self._info)
            finally:
                self._zc.close()
                self._zc = None
