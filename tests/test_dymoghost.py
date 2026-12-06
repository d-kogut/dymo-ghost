"""Tests: python3 -m unittest discover -s tests -v

The optional dymon test needs the dymon_pbm binary: DYMON_PBM=/path/to/dymon_pbm
(it always talks to port 9100, so that port must be free on 127.0.0.1).
"""

from __future__ import annotations

import os
import random
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from lw450_sim import Lw450Decoder, Lw450Simulator  # noqa: E402

from dymoghost import status as st  # noqa: E402
from dymoghost.backends import (  # noqa: E402
    BackendError,
    JobSettings,
    LibusbTransport,
    Lw450Backend,
    Transport,
    lw450_backend,
    encode_lw450_job_header,
    encode_lw450_label,
)
from dymoghost.protocol import StreamParser  # noqa: E402
from dymoghost.server import LwwServer, ServerContext  # noqa: E402

try:
    import usb.backend.libusb1  # noqa: F401
    import usb.core  # noqa: F401

    HAVE_PYUSB = True
except ImportError:
    HAVE_PYUSB = False

FIX = ROOT / "tests" / "fixtures"
DYMON_DOC = ROOT / "third_party" / "dymon" / "doc"

# real LabelWriter Wireless traffic, DYMO Label desktop -> printer (dymon pcaps)
DESKTOP_3 = (FIX / "lww_desktop_3labels.bin").read_bytes()
DESKTOP_3_REPLIES = [bytes.fromhex(x) for x in (FIX / "lww_desktop_3labels_replies.txt").read_text().split()]


def pbm_rows(path: Path) -> tuple[int, int, list[bytes]]:
    data = path.read_bytes()
    tokens, pos = [], 0
    while len(tokens) < 3:  # magic, width, height (skip comments)
        while data[pos : pos + 1].isspace():
            pos += 1
        if data[pos : pos + 1] == b"#":
            pos = data.index(b"\n", pos) + 1
            continue
        end = pos
        while not data[end : end + 1].isspace():
            end += 1
        tokens.append(data[pos:end])
        pos = end
    pos += 1
    w, h = int(tokens[1]), int(tokens[2])
    bpl = (w + 7) // 8
    return w, h, [data[pos + i * bpl : pos + (i + 1) * bpl] for i in range(h)]


class ProtocolTests(unittest.TestCase):
    def test_parses_real_desktop_job(self):
        cmds = StreamParser().feed(DESKTOP_3)
        self.assertEqual(
            [c.code for c in cmds],
            list("AsCLhMhnDGAnDGAnDGAEQ"),
        )
        labels = [c.label for c in cmds if c.label]
        self.assertEqual(len(labels), 3)
        for lb in labels:
            self.assertEqual((lb.bpp, lb.align, lb.lines, lb.dots), (1, 2, 156, 272))
            self.assertEqual(len(lb.data), 156 * 34)
        self.assertEqual(cmds[1].describe(), "ESC s job_id=3")
        self.assertEqual(cmds[3].describe(), "ESC L label_length=600")

    def test_packet_boundaries_do_not_matter(self):
        expected = [c.describe() for c in StreamParser().feed(DESKTOP_3)]
        rnd = random.Random(1)
        for _ in range(5):
            parser, got, pos = StreamParser(), [], 0
            while pos < len(DESKTOP_3):
                n = rnd.randint(1, 700)
                got += [c.describe() for c in parser.feed(DESKTOP_3[pos : pos + n])]
                pos += n
            self.assertEqual(got, expected)
            self.assertEqual(parser.pending, 0)

    def test_unknown_command_is_reported_not_fatal(self):
        cmds = StreamParser().feed(b"\x1bZ\x01\x02\x1bA\x01")
        self.assertEqual([(c.code, c.known) for c in cmds], [("Z", False), ("", True), ("A", True)])


class IosTrafficTests(unittest.TestCase):
    """Real DYMO Connect for iOS streams captured by dymoghost --dump-raw (2026-12-02)."""

    def test_status_poll(self):
        cmds = StreamParser().feed((FIX / "ios_dymo_connect_status_poll.bin").read_bytes())
        self.assertEqual([c.describe() for c in cmds], ["ESC A 0 (status request, lock=release)"])

    def test_text_and_graphics_jobs(self):
        cases = {
            "ios_dymo_connect_99014_text.bin": ("h", 1109, 608),  # 54x101 mm, 300x300
            "ios_dymo_connect_30252_graphics.bin": ("i", 1926, 304),  # 28x89 mm, 300x600
        }
        for name, (mode, lines, dots) in cases.items():
            parser = StreamParser()
            cmds = parser.feed((FIX / name).read_bytes())
            self.assertEqual("".join(c.code for c in cmds), f"Ase{mode}MLnDGAEQ", name)
            self.assertTrue(all(c.known for c in cmds))
            self.assertEqual(parser.pending, 0)
            label = cmds[7].label
            self.assertEqual((label.bpp, label.align, label.lines, label.dots), (1, 2, lines, dots))
            self.assertEqual(cmds[5].describe(), "ESC L label_length=0")


class StatusTests(unittest.TestCase):
    def test_idle_status_matches_real_lww(self):
        # first reply of the real printer: idle, previous label index 1, paper ok
        self.assertEqual(st.build_status(st.PRINT_IDLE, 0, 1, st.EngineState()), DESKTOP_3_REPLIES[0])

    def test_printing_status_layout(self):
        s = st.build_status(st.PRINT_PRINTING, 3, 2, st.EngineState(top_of_form=False))
        self.assertEqual(s, DESKTOP_3_REPLIES[2])  # 01 03000000 0200 00 ...

    def test_paper_out_from_lw450_byte(self):
        engine = st.EngineState.from_lw450(0x20)  # LW450: bit 5 = no paper
        s = st.build_status(st.PRINT_IDLE, 0, 0, engine)
        self.assertEqual(s[15], 1)  # what dymon checks for LWW
        self.assertEqual(s[10], st.MEDIA_NONE)


class Lw450EncodingTests(unittest.TestCase):
    def test_roundtrip_through_lw450_stream(self):
        labels = [c.label for c in StreamParser().feed(DESKTOP_3) if c.label]
        settings = JobSettings(job_id=3, density=100, label_length=600)
        stream = encode_lw450_job_header(settings)
        for lb in labels:
            stream += encode_lw450_label(lb) + b"\x1bG"
        stream += b"\x1bE"
        dec = Lw450Decoder()
        dec.feed(stream)
        self.assertEqual(dec.commands[:5], [("Q", b"\0\0"), ("B", b"\0"), ("L", b"\x02\x58"), ("e", b""), ("h", b"")])
        self.assertEqual(len(dec.labels), 3)
        for lb, out in zip(labels, dec.labels):
            self.assertEqual(out.rows, list(lb.rows()))

    def test_density_and_mode_mapping(self):
        hdr = encode_lw450_job_header(JobSettings(density=75, graphics_mode=True))
        self.assertTrue(hdr.endswith(b"\x1bc\x1bi"))

    def test_label_length_mapping(self):
        def lw450_L(value):
            hdr = encode_lw450_job_header(JobSettings(label_length=value))
            return hdr[hdr.index(b"\x1bL") + 2 :][:2]

        self.assertEqual(lw450_L(600), b"\x02\x58")  # DYMO Label desktop: max. feed distance, big endian
        self.assertEqual(lw450_L(0), (3058).to_bytes(2, "big"))  # DYMO Connect iOS: 0 = normal labels
        self.assertEqual(lw450_L(None), (3058).to_bytes(2, "big"))  # always reset stale printer state
        self.assertEqual(lw450_L(0xFFFF), b"\xff\xff")  # continuous


class FakeTransport(Transport):
    """Records USB calls; answers ESC A with the queued status bytes."""

    name = "fake"

    def __init__(self):
        self.calls, self.replies, self.fail_next_write, self.fail_errno = [], [], False, None

    def open(self):
        self.calls.append("open")

    def close(self):
        self.calls.append("close")

    def write(self, data, timeout=None):
        self.calls.append(("write", bytes(data)))
        if self.fail_next_write:
            self.fail_next_write = False
            raise BackendError("USB write failed", self.fail_errno)

    def read(self, size, timeout):
        self.calls.append(("read", size))
        return self.replies.pop(0) if self.replies else b""


class Lw450UsbUsageTests(unittest.TestCase):
    """The LW450 hung twice under per-poll open/close plus a cancelled drain read."""

    def test_polling_keeps_device_open_and_never_reads_before_asking(self):
        t = FakeTransport()
        backend = Lw450Backend(t)
        for _ in range(5):
            t.replies.append(b"\x03")
            self.assertTrue(backend.query_status().paper)
        self.assertEqual(t.calls.count("open"), 1)
        self.assertNotIn("close", t.calls)
        polls = t.calls[1:]
        self.assertEqual(polls[0::2], [("write", b"\x1bA")] * 5)  # every poll starts with ESC A

    def test_jobs_do_not_close_the_device(self):
        t = FakeTransport()
        backend = Lw450Backend(t)
        backend.begin_job(JobSettings())
        backend.feed(short=False)
        backend.end_job()
        t.replies.append(b"\x03")
        backend.query_status()
        self.assertEqual(t.calls.count("open"), 1)
        self.assertNotIn("close", t.calls)

    def test_error_drops_handle_and_next_call_reopens(self):
        t = FakeTransport()
        backend = Lw450Backend(t)
        t.replies.append(b"\x03")
        backend.query_status()
        t.fail_next_write = True
        self.assertFalse(backend.query_status().reachable)  # e.g. printer unplugged
        t.replies.append(b"\x03")
        self.assertTrue(backend.query_status().reachable)  # plugged in again
        self.assertEqual(t.calls.count("open"), 2)
        self.assertEqual(t.calls.count("close"), 1)

    def test_power_cycled_printer_is_reopened_within_the_same_poll(self):
        t = FakeTransport()
        backend = Lw450Backend(t)
        t.replies.append(b"\x03")
        backend.query_status()
        t.fail_next_write, t.fail_errno = True, 19  # ENODEV: stale handle after a power cycle
        t.replies.append(b"\x03")
        state = backend.query_status()
        self.assertTrue(state.reachable and state.paper)  # the client never sees an error
        self.assertEqual(t.calls.count("open"), 2)

    def test_hung_printer_timeout_is_not_retried(self):
        t = FakeTransport()
        backend = Lw450Backend(t)
        t.replies.append(b"\x03")
        backend.query_status()
        t.fail_next_write, t.fail_errno = True, 110  # ETIMEDOUT: printer not accepting data
        self.assertFalse(backend.query_status().reachable)
        self.assertEqual(t.calls.count("open"), 1)  # no second, equally slow attempt

    def test_job_after_power_cycle_starts_on_the_new_device(self):
        t = FakeTransport()
        backend = Lw450Backend(t)
        t.replies.append(b"\x03")
        backend.query_status()
        t.fail_next_write, t.fail_errno = True, 19
        backend.begin_job(JobSettings())  # must not raise
        self.assertEqual(t.calls.count("open"), 2)
        self.assertEqual(t.calls[-1][0], "write")

    def test_late_reply_newest_byte_wins(self):
        t = FakeTransport()
        backend = Lw450Backend(t)
        t.replies.append(b"\x03\x23")  # stale "ready" + current "no paper"
        self.assertFalse(backend.query_status().paper)


@unittest.skipUnless(HAVE_PYUSB, "pyusb not installed")
class LibusbHotplugTests(unittest.TestCase):
    """A printer switched off and on must be found again without restarting the process."""

    def test_each_open_scans_the_bus_with_a_new_libusb_context(self):
        from unittest import mock

        created = []

        class FakeLibUSB:
            def __init__(self, lib):
                self.lib = lib
                created.append(self)

        shared = FakeLibUSB("libusb-1.0")
        created.clear()
        used = []

        def fake_find(**kw):
            used.append(kw["backend"])
            return None  # printer not on the bus right now

        with mock.patch("usb.backend.libusb1.get_backend", return_value=shared), mock.patch(
            "usb.core.find", side_effect=fake_find
        ):
            transport = LibusbTransport()
            for _ in range(2):
                with self.assertRaises(BackendError):
                    transport.open()
        self.assertEqual(len(created), 2)  # one new context per open
        self.assertIsNot(used[0], used[1])
        self.assertNotIn(shared, used)  # never the process-wide context with a stale device list


class EmulatorEndToEndTests(unittest.TestCase):
    """LWW client -> dymoghost (TCP) -> LW450 stream on a pty -> simulator."""

    def start_server(self, port=0):
        self.sim = Lw450Simulator().start()
        self.addCleanup(self.sim.stop)
        ctx = ServerContext(lw450_backend(self.sim.path, status_timeout=2.0))
        server = LwwServer(("127.0.0.1", port), ctx)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def wait_for(self, predicate, timeout=5.0):
        # the simulator thread reads the pty asynchronously
        end = time.time() + timeout
        while not predicate() and time.time() < end and not self.sim.error:
            time.sleep(0.05)
        self.assertIsNone(self.sim.error)

    def wait_labels(self, n):
        self.wait_for(lambda: len(self.sim.decoder.labels) >= n)
        return self.sim.decoder.labels

    def test_real_desktop_job(self):
        port = self.start_server()
        with socket.create_connection(("127.0.0.1", port)) as s:
            for i in range(0, len(DESKTOP_3), 1460):  # same segmentation as in the pcap
                s.sendall(DESKTOP_3[i : i + 1460])
            s.shutdown(socket.SHUT_WR)
            replies = b""
            while chunk := s.recv(4096):
                replies += chunk
        self.assertEqual(len(replies), 4 * 32)
        status = [replies[i : i + 32] for i in range(0, len(replies), 32)]
        self.assertEqual([x[0] for x in status], [0, 1, 1, 1])  # same as the real printer
        self.assertEqual([x[5] for x in status], [0, 1, 2, 3])
        self.assertEqual([x[10] for x in status], [8, 8, 8, 8])

        labels = self.wait_labels(3)
        sent = [c.label for c in StreamParser().feed(DESKTOP_3) if c.label]
        self.assertEqual(len(labels), 3)
        for lb, out in zip(sent, labels):
            self.assertEqual(out.rows, list(lb.rows()))
        self.wait_for(lambda: self.sim.decoder.commands[-1][0] == "E")
        codes = [c for c, _ in self.sim.decoder.commands]
        self.assertEqual(codes[:5], ["A", "Q", "B", "L", "e"])  # status query, then job preamble
        self.assertEqual(codes[-2:], ["A", "E"])  # status after last label, final form feed

    def test_real_ios_job(self):
        port = self.start_server()
        data = (FIX / "ios_dymo_connect_99014_text.bin").read_bytes()
        with socket.create_connection(("127.0.0.1", port)) as s:
            s.sendall(data)
            s.shutdown(socket.SHUT_WR)
            replies = b""
            while chunk := s.recv(4096):
                replies += chunk
        self.assertEqual(len(replies), 2 * 32)
        self.assertEqual([replies[0], replies[32]], [st.PRINT_IDLE, st.PRINT_PRINTING])
        self.assertEqual(replies[33:37], data[5:9])  # job id echoed back
        labels = self.wait_labels(1)
        self.assertEqual(labels[0].bytes_per_line, 76)  # 608 dots
        self.assertEqual(len(labels[0].rows), 1109)
        self.wait_for(lambda: self.sim.decoder.commands[-1][0] == "E")
        self.assertIn(("L", (3058).to_bytes(2, "big")), self.sim.decoder.commands)

    def test_version_reply_for_macos_driver(self):
        # macOS DYMO Connect asks ESC V before every job and waits ~27 s without an answer
        port = self.start_server()
        with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
            s.sendall(b"\x1bV")
            reply = b""
            while len(reply) < 34:
                reply += s.recv(64)
        self.assertEqual(len(reply), 34)
        self.assertEqual(reply[16:20], b"FWAP")
        self.assertEqual(reply[20:32], b"0" * 12)  # firmware 0: the filter keeps compression off

    def test_second_client_waits_for_lock(self):
        port = self.start_server()
        a = socket.create_connection(("127.0.0.1", port))
        b = socket.create_connection(("127.0.0.1", port))
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        a.sendall(b"\x1bA\x01")
        self.assertEqual(a.recv(32)[0], st.PRINT_IDLE)  # A holds the lock
        b.sendall(b"\x1bA\x01")
        self.assertEqual(b.recv(32)[0], st.PRINT_LOCK_NOT_GRANTED)
        a.sendall(b"\x1bs\x01\0\0\0\x1bQ")  # A: empty job, releases lock
        time.sleep(0.2)
        b.sendall(b"\x1bA\x01")
        self.assertEqual(b.recv(32)[0], st.PRINT_IDLE)

    @unittest.skipUnless(os.environ.get("DYMON_PBM"), "set DYMON_PBM=/path/to/dymon_pbm")
    def test_dymon_net_client(self):
        """dymon (tested against a real LWW) prints through the emulator; compare with dymon --model 450."""
        pbm = DYMON_DOC / "eagle_25x25.pbm"
        w, h, rows = pbm_rows(pbm)
        self.start_server(port=9100)
        r = subprocess.run([os.environ["DYMON_PBM"], "--net", "127.0.0.1", "--copies", "3", str(pbm)],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        via_emulator = self.wait_labels(3)
        for lb in via_emulator:
            self.assertEqual(lb.rows, rows)

        # reference: dymon's own LW450 USB code path on a second simulated printer
        ref = Lw450Simulator().start()
        self.addCleanup(ref.stop)
        r = subprocess.run([os.environ["DYMON_PBM"], "--usb", ref.path, "--model", "450", "--copies", "3", str(pbm)],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        end = time.time() + 5
        while len(ref.decoder.labels) < 3 and time.time() < end:
            time.sleep(0.05)
        self.assertEqual([lb.rows for lb in ref.decoder.labels], [lb.rows for lb in via_emulator])


if __name__ == "__main__":
    unittest.main()
