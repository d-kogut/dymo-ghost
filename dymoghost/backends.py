"""Output backends: physical LabelWriter 450 on USB, or PBM files for dry runs.

The LW450 path is a port of dymon's `lw450flavor` code (third_party/dymon/src/dymon/
dymon.cpp + dymon_usb_linux.cpp): same job preamble, ESC D <bytes-per-line>,
one SYN-prefixed raster line per bitmap row, ESC G between labels, ESC E at the
end, and a 1-byte ESC A status read through the usblp device.
"""

from __future__ import annotations

import errno
import logging
import os
import select
import struct
import time
from dataclasses import dataclass
from pathlib import Path

from .protocol import Label
from .status import EngineState

log = logging.getLogger("dymoghost.backend")

LW450_MAX_BYTES_PER_LINE = 84  # 672 dots print head


class BackendError(Exception):
    def __init__(self, message: str, errno_: int | None = None) -> None:
        super().__init__(message)
        self.errno = errno_


def device_gone(e: BackendError) -> bool:
    """The handle points at a device that was unplugged or switched off and on."""
    return e.errno in (errno.ENODEV, errno.ENOENT)


@dataclass
class JobSettings:
    """Print job header values collected from the LWW stream."""

    job_id: int = 0
    density: int = 100  # percent (LWW ESC C)
    label_length: int | None = None  # LWW ESC L, 300 dpi lines
    graphics_mode: bool = False  # ESC i (300x600) instead of ESC h (300x300)
    media: bytes = b""

    def describe(self) -> str:
        mode = "graphics 300x600" if self.graphics_mode else "text 300x300"
        return (
            f"job={self.job_id} density={self.density}% mode={mode} "
            f"label_length={self.label_length} media={self.media.hex() or '-'}"
        )


class Backend:
    name = "base"

    def begin_job(self, settings: JobSettings) -> None:
        raise NotImplementedError

    def print_label(self, label: Label) -> None:
        raise NotImplementedError

    def feed(self, short: bool) -> None:
        raise NotImplementedError

    def end_job(self) -> None:
        raise NotImplementedError

    def query_status(self) -> EngineState:
        raise NotImplementedError

    def close(self) -> None:
        """Release the device for good (process shutdown)."""


# --- LabelWriter 450 encoding --------------------------------------------------


def lw450_density(percent: int) -> bytes:
    """LW450 has 4 fixed strobe levels: 75 / 87.5 / 100 / 112.5 %."""
    if percent <= 81:
        return b"\x1bc"
    if percent <= 93:
        return b"\x1bd"
    if percent <= 106:
        return b"\x1be"
    return b"\x1bg"


LW450_DEFAULT_LABEL_LENGTH = 3058  # power-on default, 10.2" max. search for the TOF hole


def lw450_label_length(lww_value: int | None) -> int:
    """Map LWW ESC L to the LW450 value.

    DYMO Label (desktop) sends the max. feed distance in 300 dpi lines (e.g. 600
    for 25 mm labels) - same meaning as on the LW450. DYMO Connect iOS sends 0
    ("normal die-cut stock", LW550 style), which on a LW450 would mean "feed 0
    lines to find the next label", so 0 / missing -> LW450 default. 0x8000..0xFFFF
    = continuous on both.
    """
    if not lww_value:
        return LW450_DEFAULT_LABEL_LENGTH
    return lww_value & 0xFFFF


def encode_lw450_job_header(settings: JobSettings) -> bytes:
    out = bytearray()
    out += b"\x1bQ\x00\x00"  # sent by DYMO's own driver at job start (see dymon)
    out += b"\x1bB\x00"  # dot tab 0: bitmap starts at dot 0, like on the LWW
    # always sent: the LW450 keeps the last value until power-off
    out += b"\x1bL" + struct.pack(">H", lw450_label_length(settings.label_length))  # LW450: big endian
    out += lw450_density(settings.density)
    out += b"\x1bi" if settings.graphics_mode else b"\x1bh"
    return bytes(out)


def encode_lw450_label(label: Label) -> bytes:
    if label.bpp != 1:
        raise BackendError(f"unsupported bitmap depth bpp={label.bpp} (LW450 is 1 bpp)")
    bpl = label.bytes_per_line
    use = min(bpl, LW450_MAX_BYTES_PER_LINE)
    if bpl > use:
        log.warning("label is %d dots wide, LW450 head has 672 - cropping", label.dots)
    if use == 0 or label.lines == 0:
        return b""
    out = bytearray(b"\x1bD" + bytes([use]))
    for row in label.rows():
        out += b"\x16"
        out += row[:use]
    return bytes(out)


class Transport:
    """Bidirectional byte pipe to the printer (bulk OUT / bulk IN)."""

    name = "transport"

    def open(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def write(self, data: bytes, timeout: float | None = None) -> None:
        """timeout=None: wait as long as the printer needs (it throttles while printing)."""
        raise NotImplementedError

    def read(self, size: int, timeout: float) -> bytes:
        """Returns b"" on timeout."""
        raise NotImplementedError


class UsblpTransport(Transport):
    """Linux usblp character device, e.g. /dev/usb/lp0 (what dymon uses)."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.name = path
        self._fd: int | None = None

    def open(self) -> None:
        try:
            self._fd = os.open(self.path, os.O_RDWR)
        except OSError as e:
            raise BackendError(f"cannot open {self.path}: {e.strerror}", e.errno) from e

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def write(self, data: bytes, timeout: float | None = None) -> None:
        view = memoryview(data)
        try:
            while view:
                if timeout is not None and not select.select([], [self._fd], [], timeout)[1]:
                    raise BackendError(f"write to {self.path} timed out - printer not accepting data")
                n = os.write(self._fd, view)
                view = view[n:]
        except (OSError, TypeError) as e:
            raise BackendError(f"write to {self.path} failed: {e}", getattr(e, "errno", None)) from e

    def read(self, size: int, timeout: float) -> bytes:
        try:
            if not select.select([self._fd], [], [], timeout)[0]:
                return b""
            return os.read(self._fd, size)
        except (OSError, TypeError) as e:
            raise BackendError(f"read from {self.path} failed: {e}", getattr(e, "errno", None)) from e


class LibusbTransport(Transport):
    """Direct USB access through libusb (pyusb) - no usblp driver needed.

    Used where /dev/usb/lpN doesn't exist, e.g. OrbStack USB passthrough
    (only /dev/bus/usb is available there), and to find the printer by its USB id
    on whatever port it is plugged into.

    Every open() starts a new libusb context, which scans the bus from scratch.
    libusb's own device list only learns about re-plugged devices from udev or
    netlink hotplug events, and those don't reach a container: with one shared
    context a printer that was switched off and on was never found again.
    """

    LW450_PIDS = (0x0020, 0x0021, 0x0022)  # 450, 450 Turbo, 450 Twin Turbo

    def __init__(self, vid: int = 0x0922, pid: int | None = None) -> None:
        self.vid = vid
        self.pid = pid
        self.name = f"usb:{vid:04x}:{pid:04x}" if pid else f"usb:{vid:04x}:LW450"
        self._dev = None
        self._intf = None
        self._ep_out = None
        self._ep_in = None
        self._backend = None  # libusb context of the open device

    @staticmethod
    def _fresh_backend():
        """A pyusb libusb1 backend with its own libusb context (= a new bus scan)."""
        import usb.backend.libusb1 as libusb1

        shared = libusb1.get_backend()
        if shared is None:
            return None
        return type(shared)(shared.lib)  # pyusb's _LibUSB(lib): libusb_init() on a new context

    def open(self) -> None:
        try:
            import usb.core
            import usb.util
        except ImportError as e:
            raise BackendError("pyusb is not installed (pip install pyusb, apt install libusb-1.0-0)") from e
        try:
            backend = self._fresh_backend()
            if backend is None:
                raise usb.core.NoBackendError("No backend available")
            if self.pid:
                dev = usb.core.find(idVendor=self.vid, idProduct=self.pid, backend=backend)
            else:
                dev = usb.core.find(
                    custom_match=lambda d: d.idVendor == self.vid and d.idProduct in self.LW450_PIDS,
                    backend=backend,
                )
            if dev is None:
                raise BackendError(f"no USB device {self.name} found")
            try:
                cfg = dev.get_active_configuration()
            except usb.core.USBError:
                dev.set_configuration()
                cfg = dev.get_active_configuration()
            intf = usb.util.find_descriptor(cfg, bInterfaceClass=7) or cfg[(0, 0)]  # 7 = printer class
            try:
                if dev.is_kernel_driver_active(intf.bInterfaceNumber):
                    dev.detach_kernel_driver(intf.bInterfaceNumber)
            except (NotImplementedError, usb.core.USBError):
                pass
            usb.util.claim_interface(dev, intf.bInterfaceNumber)
            direction = usb.util.endpoint_direction
            self._ep_out = usb.util.find_descriptor(intf, custom_match=lambda e: direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT)
            self._ep_in = usb.util.find_descriptor(intf, custom_match=lambda e: direction(e.bEndpointAddress) == usb.util.ENDPOINT_IN)
            if self._ep_out is None:
                raise BackendError("printer interface has no bulk OUT endpoint")
            self._dev, self._intf, self._backend = dev, intf, backend
        except usb.core.NoBackendError as e:
            raise BackendError("libusb not found (apt install libusb-1.0-0 / brew install libusb)") from e
        except usb.core.USBError as e:
            raise BackendError(f"cannot open {self.name}: {e}", e.errno) from e

    def close(self) -> None:
        if self._dev is not None:
            import usb.util

            try:
                usb.util.release_interface(self._dev, self._intf.bInterfaceNumber)
            except Exception:  # device may be gone already
                pass
            usb.util.dispose_resources(self._dev)
            self._dev = None
            self._backend = None  # libusb_exit() of its context when collected

    def write(self, data: bytes, timeout: float | None = None) -> None:
        import usb.core

        if self._dev is None:
            raise BackendError("device not open")
        try:
            # default is generous: the printer throttles bulk OUT while it prints
            self._ep_out.write(data, timeout=60_000 if timeout is None else max(1, int(timeout * 1000)))
        except usb.core.USBError as e:
            raise BackendError(f"USB write failed: {e}", e.errno) from e

    def read(self, size: int, timeout: float) -> bytes:
        import usb.core

        if self._dev is None or self._ep_in is None:
            return b""
        try:
            return bytes(self._ep_in.read(max(size, self._ep_in.wMaxPacketSize), timeout=max(1, int(timeout * 1000))))
        except usb.core.USBTimeoutError:
            return b""
        except usb.core.USBError as e:
            if e.errno == 110:  # ETIMEDOUT on some libusb versions
                return b""
            raise BackendError(f"USB read failed: {e}", e.errno) from e


def make_transport(device: str) -> Transport:
    """'/dev/usb/lp0' -> usblp; 'usb' or 'usb:0922:0020' -> libusb."""
    if device == "usb" or device.startswith("usb:"):
        parts = device.split(":")[1:]
        vid = int(parts[0], 16) if parts else 0x0922
        pid = int(parts[1], 16) if len(parts) > 1 else None
        return LibusbTransport(vid, pid)
    return UsblpTransport(device)


class Lw450Backend(Backend):
    """LabelWriter 450 over a USB transport (usblp device or libusb).

    The device stays open between jobs and status queries, and a status query is
    one ESC A plus one read. DYMO Connect polls the status about every 30 s per phone;
    opening, claiming and releasing the device and cancelling a "drain" read on each
    poll (what dymon never does) is the pattern a LW450 hung under twice, after about
    an hour of idle polling. On any USB error the handle is dropped and opened again
    on the next call, so unplugging and re-plugging the printer still works.
    """

    def __init__(self, transport: Transport, status_timeout: float = 1.0) -> None:
        self.transport = transport
        self.name = f"lw450({transport.name})"
        self.status_timeout = status_timeout
        self._open = False
        self._status_timeout_warned = False

    def _ensure_open(self) -> None:
        if not self._open:
            self.transport.open()
            self._open = True

    def _drop(self) -> None:
        if self._open:
            try:
                self.transport.close()
            except Exception:  # the device may already be gone
                pass
            self._open = False

    def _write(self, data: bytes, timeout: float | None = None, reopen_if_gone: bool = False) -> None:
        while True:
            self._ensure_open()
            try:
                self.transport.write(data, timeout)
                return
            except BackendError as e:
                self._drop()
                if not (reopen_if_gone and device_gone(e)):
                    raise
                reopen_if_gone = False  # once
                log.info("LW450 was switched off/on or re-plugged - opening it again")

    def begin_job(self, settings: JobSettings) -> None:
        # a job starts from a clean state, so a stale handle is simply replaced
        self._write(encode_lw450_job_header(settings), reopen_if_gone=True)

    def print_label(self, label: Label) -> None:
        self._write(encode_lw450_label(label))

    def feed(self, short: bool) -> None:
        self._write(b"\x1bG" if short else b"\x1bE")

    def end_job(self) -> None:
        pass  # keep the device open for the next status query or job

    def close(self) -> None:
        self._drop()

    def query_status(self) -> EngineState:
        for attempt in (1, 2):
            try:
                self._ensure_open()
            except BackendError as e:
                log.warning("%s", e)
                return EngineState.unreachable()
            try:
                # Short timeouts: clients (DYMO Connect) drop a printer whose status reply
                # is slow. No "drain" read before ESC A: a reply that came late is read by
                # the next query instead, so the newest byte of what arrives is the answer.
                self.transport.write(b"\x1bA", timeout=self.status_timeout)
                b = self.transport.read(64, self.status_timeout)
                break
            except BackendError as e:
                self._drop()
                if attempt == 1 and device_gone(e):
                    # stale handle after a power cycle: open the new device and ask again;
                    # a hung printer (timeout) is reported at once instead
                    log.info("LW450 was switched off/on or re-plugged - opening it again")
                    continue
                log.warning("LW450 status query failed: %s", e)
                return EngineState.unreachable()
        if not b:
            if not self._status_timeout_warned:
                log.warning("LW450 did not answer ESC A within %.1fs - assuming ready", self.status_timeout)
                self._status_timeout_warned = True
            return EngineState()
        self._status_timeout_warned = False
        state = EngineState.from_lw450(b[-1])
        log.debug("LW450 status byte 0x%02X -> %s", b[-1], state)
        return state


def lw450_backend(device: str, status_timeout: float = 1.0) -> Lw450Backend:
    """Backend for a device spec: /dev/usb/lpN (usblp) or usb[:VID:PID] (libusb)."""
    return Lw450Backend(make_transport(device), status_timeout)


# --- PBM files (dry run / debugging) ---------------------------------------------


class PbmDirBackend(Backend):
    """Writes every label as a P4 PBM; print it later with `dymon_pbm --model 450`."""

    name = "pbm-dir"

    def __init__(self, directory: str) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._settings = JobSettings()
        self._count = 0

    def begin_job(self, settings: JobSettings) -> None:
        self._settings = settings
        self._count = 0

    def print_label(self, label: Label) -> None:
        self._count += 1
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = self.dir / f"{stamp}_job{self._settings.job_id}_label{self._count}.pbm"
        comment = f"dymo-ghost {self._settings.describe()} bpp={label.bpp} align={label.align}"
        path.write_bytes(label.to_pbm(comment))
        log.info("saved %s (%dx%d)", path, label.dots, label.lines)

    def feed(self, short: bool) -> None:
        pass

    def end_job(self) -> None:
        pass

    def query_status(self) -> EngineState:
        return EngineState()


class TeeBackend(Backend):
    """Send everything to several backends; status comes from the first one."""

    def __init__(self, *backends: Backend) -> None:
        self.backends = backends
        self.name = "+".join(b.name for b in backends)

    def _all(self, fn) -> None:
        # a failing printer must not stop the PBM copy (and vice versa)
        first_error = None
        for b in self.backends:
            try:
                fn(b)
            except BackendError as e:
                first_error = first_error or e
        if first_error:
            raise first_error

    def begin_job(self, settings: JobSettings) -> None:
        self._all(lambda b: b.begin_job(settings))

    def print_label(self, label: Label) -> None:
        self._all(lambda b: b.print_label(label))

    def feed(self, short: bool) -> None:
        self._all(lambda b: b.feed(short))

    def end_job(self) -> None:
        self._all(lambda b: b.end_job())

    def query_status(self) -> EngineState:
        return self.backends[0].query_status()

    def close(self) -> None:
        for b in self.backends:
            b.close()
