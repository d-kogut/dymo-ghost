"""LabelWriter Wireless (LWW) ESC protocol - incremental stream parser.

The LWW speaks the same command set as the LabelWriter 550 (TCP port 9100):

    ESC A m            status request, 32-byte reply (m: 1=lock, 0=release, 2=keep lock)
    ESC s j0..j3       start of print job (job id, u32 LE)
    ESC C d            print density in percent (0x64 = 100 %)
    ESC L l0 l1        max. label length in 300 dpi lines (u16 LE)
    ESC h / ESC i      text mode 300x300 / graphics mode 300x600
    ESC M m0..m7       media type
    ESC n i0 i1        label index (u16 LE)
    ESC D bpp align w0..w3 h0..h3 <data>
                       label bitmap: w = number of lines, h = dots per line,
                       data = w * ceil(h*bpp/8) bytes, line by line, MSB = dot 0
    ESC G              short form feed (next label to print head)
    ESC E              form feed (to tear position)
    ESC Q              end of print job

References: third_party/dymon/protocol.md, third_party/dymon/doc/cmd_status.md,
third_party/dymon/doc/LW 550 Technical Reference.pdf
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

ESC = 0x1B

# Number of parameter bytes that follow "ESC <code>". ESC D is handled separately
# because its payload length depends on its header.
PARAM_LEN: dict[str, int] = {
    "A": 1,  # status request
    "C": 1,  # print density [%]
    "E": 0,  # form feed (tear position)
    "G": 0,  # short form feed
    "L": 2,  # max. label length
    "M": 8,  # media type
    "Q": 0,  # end of print job
    "T": 1,  # content type / speed (LW550)
    "U": 0,  # SKU info request (LW550, NFC)
    "V": 0,  # print engine version request (LW550)
    "c": 0,  # density light (LW450 style)
    "d": 0,  # density medium
    "e": 0,  # density normal / reset density
    "g": 0,  # density dark
    "h": 0,  # text mode 300x300 dpi
    "i": 0,  # graphics mode 300x600 dpi
    "n": 2,  # label index
    "o": 1,  # label count (LW550)
    "q": 1,  # output tray / roll (twin printers)
    "s": 4,  # start of print job (job id)
    "@": 0,  # restart print engine
    "*": 0,  # restore factory settings
}

LOCK_MODES = {0: "release", 1: "request", 2: "keep"}

D_HEADER_LEN = 10  # bpp(1) align(1) lines(4) dots(4)
MAX_LABEL_BYTES = 32 * 1024 * 1024  # sanity limit for a single ESC D payload


class ProtocolError(Exception):
    pass


@dataclass
class Label:
    """One label bitmap as received with ESC D."""

    bpp: int
    align: int
    lines: int  # print lines, i.e. bitmap rows (label length direction)
    dots: int  # dots per line, i.e. bitmap columns (across the print head)
    data: bytes

    @property
    def bytes_per_line(self) -> int:
        return (self.dots * self.bpp + 7) // 8

    def rows(self):
        bpl = self.bytes_per_line
        for i in range(self.lines):
            yield self.data[i * bpl : (i + 1) * bpl]

    def to_pbm(self, comment: str | None = None) -> bytes:
        """P4 PBM - the same layout dymon uses for LWW bitmaps (row = print line)."""
        header = b"P4\n"
        if comment:
            for line in comment.splitlines():
                header += b"# " + line.encode("utf-8", "replace") + b"\n"
        header += f"{self.dots} {self.lines}\n".encode()
        return header + self.data


@dataclass
class Command:
    code: str  # command letter after ESC; "" for bytes outside of any command
    args: bytes  # parameter bytes (without ESC + code, without raster payload)
    known: bool = True
    label: Label | None = None

    def describe(self) -> str:
        if not self.code:
            return f"<{len(self.args)} stray bytes {self.args[:16].hex(' ')}>"
        if not self.known:
            return f"ESC {self.code!r} (0x{ord(self.code):02X}) UNKNOWN"
        a = self.args
        c = self.code
        if c == "A":
            return f"ESC A {a[0]} (status request, lock={LOCK_MODES.get(a[0], '?')})"
        if c == "s":
            return f"ESC s job_id={struct.unpack('<I', a)[0]}"
        if c == "C":
            return f"ESC C density={a[0]}%"
        if c == "L":
            return f"ESC L label_length={struct.unpack('<H', a)[0]}"
        if c == "n":
            return f"ESC n label_index={struct.unpack('<H', a)[0]}"
        if c == "D" and self.label:
            lb = self.label
            return (
                f"ESC D bpp={lb.bpp} align={lb.align} lines={lb.lines} dots={lb.dots} "
                f"({len(lb.data)} bytes raster)"
            )
        return f"ESC {c}" + (f" {a.hex(' ')}" if a else "")


class StreamParser:
    """Feed raw TCP bytes, get complete commands back.

    Partial commands stay buffered until the rest arrives, so packet boundaries
    don't matter. Raster payload of ESC D is consumed by length, never scanned
    for ESC bytes.
    """

    def __init__(self) -> None:
        self._buf = bytearray()

    @property
    def pending(self) -> int:
        return len(self._buf)

    def feed(self, data: bytes) -> list[Command]:
        self._buf += data
        out: list[Command] = []
        while True:
            cmd = self._next()
            if cmd is None:
                return out
            out.append(cmd)

    def _next(self) -> Command | None:
        buf = self._buf
        if not buf:
            return None

        if buf[0] != ESC:
            # Bytes outside of a command. A real printer ignores them; we report them.
            end = buf.find(b"\x1b")
            n = len(buf) if end < 0 else end
            stray = bytes(buf[:n])
            del buf[:n]
            return Command("", stray)

        if len(buf) < 2:
            return None
        code = chr(buf[1])

        if code == "D":
            if len(buf) < 2 + D_HEADER_LEN:
                return None
            bpp, align, lines, dots = struct.unpack_from("<BBII", buf, 2)
            size = lines * ((dots * max(bpp, 1) + 7) // 8)
            if size > MAX_LABEL_BYTES:
                raise ProtocolError(f"ESC D too large: {lines} lines x {dots} dots x {bpp} bpp")
            total = 2 + D_HEADER_LEN + size
            if len(buf) < total:
                return None
            args = bytes(buf[2 : 2 + D_HEADER_LEN])
            data = bytes(buf[2 + D_HEADER_LEN : total])
            del buf[:total]
            return Command("D", args, label=Label(bpp, align, lines, dots, data))

        n = PARAM_LEN.get(code)
        if n is None:
            # Unknown command: its length is unknown too. Drop ESC + code; any
            # parameter bytes show up as stray bytes until the next ESC.
            del buf[:2]
            return Command(code, b"", known=False)

        if len(buf) < 2 + n:
            return None
        args = bytes(buf[2 : 2 + n])
        del buf[: 2 + n]
        return Command(code, args)
