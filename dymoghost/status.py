"""32-byte LabelWriter Wireless status reply (answer to ESC A).

Layout follows the LW550 Technical Reference plus what a real LWW sends
(third_party/dymon/doc/wireshark/dymo_status.txt). Idle LWW with paper:

    00 00 00 00 00 00 00 01 | 00 00 08 00 00 00 00 00 | 00 00 00 00 01 01 00 00 | 00 00 00 02 02 00 00 00

    byte 0      print status: 0 idle, 1 printing, 2 error, 4 busy (wake-up), 5 lock not granted
    byte 1..4   job id (u32 LE) of the running job
    byte 5..6   label index (u16 LE)
    byte 7      top of form (LWW: 1 when idle at TOF)
    byte 8      print head status (0 ok)
    byte 10     main bay / media status: 8 = media ok, 2 = no media, 9 = jammed
    byte 15     paper out flag (LWW; dymon checks status[15] != 0)
    byte 20,21  always 1 on a real LWW
    byte 27,28  always 2 on a real LWW
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

STATUS_LEN = 32

PRINT_IDLE = 0
PRINT_PRINTING = 1
PRINT_ERROR = 2
PRINT_BUSY = 4
PRINT_LOCK_NOT_GRANTED = 5

MEDIA_UNKNOWN = 0
MEDIA_NONE = 2
MEDIA_OK = 8
MEDIA_JAMMED = 9


@dataclass
class EngineState:
    """State of the physical printer, as far as we know it."""

    reachable: bool = True
    paper: bool = True
    top_of_form: bool = True
    jam: bool = False
    error: bool = False

    @classmethod
    def from_lw450(cls, b: int) -> "EngineState":
        """Decode the single LW450 status byte (LW450 Technical Reference, ESC A)."""
        return cls(
            reachable=True,
            paper=not (b & 0x20),
            top_of_form=bool(b & 0x02),
            jam=bool(b & 0x40),
            error=bool(b & 0x80),
        )

    @classmethod
    def unreachable(cls) -> "EngineState":
        return cls(reachable=False, paper=False, top_of_form=False, error=True)


# Reply to ESC V, in the LW550 layout (Technical Reference, "ESC V"): hardware version
# (16 bytes), firmware version (16 bytes: "FWAP" + major + minor + release MMYY) and the
# USB product id (2 bytes). The macOS DYMO filter (raster2dymolw) asks for it before every
# job and, with no answer, waits ~27 s. It reads this firmware version as 0 and therefore
# keeps raster compression off ("compression is not supported"), which the parser relies on.
VERSION_REPLY = b"dymo-ghost".ljust(16, b"\0") + b"FWAP" + b"0000" + b"0000" + b"0000" + b"\0\0"


def build_status(print_status: int, job_id: int, label_index: int, engine: EngineState) -> bytes:
    s = bytearray(STATUS_LEN)
    if print_status != PRINT_LOCK_NOT_GRANTED and (not engine.reachable or engine.error or engine.jam):
        print_status = PRINT_ERROR
    s[0] = print_status
    struct.pack_into("<I", s, 1, job_id & 0xFFFFFFFF)
    struct.pack_into("<H", s, 5, label_index & 0xFFFF)
    s[7] = 1 if engine.top_of_form else 0
    s[8] = 0  # print head ok
    if not engine.reachable:
        s[10] = MEDIA_UNKNOWN
    elif engine.jam:
        s[10] = MEDIA_JAMMED
    elif not engine.paper:
        s[10] = MEDIA_NONE
    else:
        s[10] = MEDIA_OK
    s[15] = 0 if engine.paper else 1
    s[20] = 1
    s[21] = 1
    s[27] = 2
    s[28] = 2
    return bytes(s)


def describe(status: bytes) -> str:
    names = {0: "idle", 1: "printing", 2: "error", 3: "cancel", 4: "busy", 5: "lock-not-granted"}
    job = struct.unpack_from("<I", status, 1)[0]
    idx = struct.unpack_from("<H", status, 5)[0]
    return (
        f"{names.get(status[0], status[0])} job={job} index={idx} media={status[10]} "
        f"paper_out={status[15]} [{status.hex(' ')}]"
    )
