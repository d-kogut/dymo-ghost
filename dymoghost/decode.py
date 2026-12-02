"""Decode a raw LWW client stream (from --dump-raw or Wireshark "Follow TCP Stream -> Raw").

    python3 -m dymoghost.decode dump.bin [--pbm-dir out/]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .protocol import ProtocolError, StreamParser


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python3 -m dymoghost.decode", description=__doc__.splitlines()[0])
    p.add_argument("dump", help="raw client->printer bytes")
    p.add_argument("--pbm-dir", help="write every ESC D bitmap as PBM here")
    args = p.parse_args(argv)

    data = Path(args.dump).read_bytes()
    parser = StreamParser()
    try:
        commands = parser.feed(data)
    except ProtocolError as e:
        print(f"protocol error: {e}", file=sys.stderr)
        return 1

    labels = 0
    for cmd in commands:
        print(cmd.describe())
        if cmd.label and args.pbm_dir:
            labels += 1
            out = Path(args.pbm_dir)
            out.mkdir(parents=True, exist_ok=True)
            path = out / f"{Path(args.dump).stem}_label{labels}.pbm"
            path.write_bytes(cmd.label.to_pbm())
            print(f"    -> {path}")
    if parser.pending:
        print(f"<{parser.pending} bytes of an incomplete command at the end>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
