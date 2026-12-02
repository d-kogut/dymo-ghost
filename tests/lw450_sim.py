"""Fake LabelWriter 450 on a pseudo-terminal - for testing without hardware.

    python3 tests/lw450_sim.py OUT_DIR        # prints the device path to use

Use the printed path as `dymo-ghost --device <path>` (or `dymon_pbm --usb <path>
--model 450`). The simulator decodes the LW450 command stream, answers ESC A
with 0x03 (ready + top of form) and writes each label as P4 PBM.
"""

from __future__ import annotations

import os
import pty
import select
import sys
import threading
import tty
from dataclasses import dataclass, field
from pathlib import Path

# parameter bytes after "ESC <code>" on a LW450
LW450_PARAMS = {
    "Q": 2, "B": 1, "D": 1, "L": 2, "q": 1, "f": 2,
    "A": 0, "E": 0, "G": 0, "@": 0, "*": 0, "V": 0,
    "h": 0, "i": 0, "c": 0, "d": 0, "e": 0, "g": 0,
}


@dataclass
class Lw450Label:
    bytes_per_line: int
    dot_tab: int
    rows: list[bytes] = field(default_factory=list)

    def to_pbm(self) -> bytes:
        return f"P4\n{self.bytes_per_line * 8} {len(self.rows)}\n".encode() + b"".join(self.rows)


class Lw450Decoder:
    def __init__(self) -> None:
        self.buf = bytearray()
        self.bpl = 84
        self.dot_tab = 0
        self.commands: list[tuple[str, bytes]] = []
        self.labels: list[Lw450Label] = []
        self._current: Lw450Label | None = None

    def feed(self, data: bytes) -> list[str]:
        """Returns events: 'status' (ESC A, needs a reply) / 'label' (label finished)."""
        self.buf += data
        events = []
        while self.buf:
            b0 = self.buf[0]
            if b0 == 0x16:  # SYN + one raster line
                if len(self.buf) < 1 + self.bpl:
                    break
                if self._current is None:
                    self._current = Lw450Label(self.bpl, self.dot_tab)
                self._current.rows.append(bytes(self.buf[1 : 1 + self.bpl]))
                del self.buf[: 1 + self.bpl]
                continue
            if b0 == 0x17:
                raise ValueError("ETB (compressed raster) not supported by the simulator")
            if b0 != 0x1B:
                raise ValueError(f"unexpected byte 0x{b0:02X} in LW450 stream")
            if len(self.buf) < 2:
                break
            code = chr(self.buf[1])
            n = LW450_PARAMS.get(code)
            if n is None:
                raise ValueError(f"unknown LW450 command ESC {code!r}")
            if len(self.buf) < 2 + n:
                break
            args = bytes(self.buf[2 : 2 + n])
            del self.buf[: 2 + n]
            self.commands.append((code, args))
            if code == "D":
                self.bpl = args[0]
            elif code == "B":
                self.dot_tab = args[0]
            elif code == "A":
                events.append("status")
            elif code in "GE" and self._current is not None:
                self.labels.append(self._current)
                self._current = None
                events.append("label")
        return events


class Lw450Simulator:
    def __init__(self, out_dir: str | None = None, status_byte: int = 0x03) -> None:
        self.master, self.slave = pty.openpty()
        tty.setraw(self.slave)
        self.path = os.ttyname(self.slave)
        self.status_byte = status_byte
        self.out_dir = Path(out_dir) if out_dir else None
        self.decoder = Lw450Decoder()
        self.raw = bytearray()
        self.error: Exception | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "Lw450Simulator":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(2)
        os.close(self.master)
        os.close(self.slave)

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                if not select.select([self.master], [], [], 0.1)[0]:
                    continue
                data = os.read(self.master, 65536)
                self.raw += data
                for ev in self.decoder.feed(data):
                    if ev == "status":
                        os.write(self.master, bytes([self.status_byte]))
                    elif ev == "label" and self.out_dir:
                        n = len(self.decoder.labels)
                        path = self.out_dir / f"lw450_label{n}.pbm"
                        path.write_bytes(self.decoder.labels[-1].to_pbm())
                        print(f"label {n} -> {path}", flush=True)
        except Exception as e:  # surfaced by tests
            self.error = e


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "."
    Path(out).mkdir(parents=True, exist_ok=True)
    sim = Lw450Simulator(out).start()
    print(sim.path, flush=True)
    try:
        sim._thread.join()
    except KeyboardInterrupt:
        pass
