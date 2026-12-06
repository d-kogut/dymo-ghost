"""TCP :9100 server that speaks LabelWriter Wireless and drives a backend."""

from __future__ import annotations

import logging
import socket
import socketserver
import struct
import threading
import time
from pathlib import Path

from . import status as st
from .backends import Backend, BackendError, JobSettings
from .protocol import Command, ProtocolError, StreamParser

log = logging.getLogger("dymoghost")


class PrinterArbiter:
    """One physical printer, many TCP clients: only the lock owner may print.

    Mirrors the LWW/LW550 lock: ESC A 1 asks for the lock, a second host gets
    status 5 ("lock not granted") until the first one sends ESC Q or disconnects.
    """

    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._owner: object | None = None

    def try_acquire(self, who: object) -> bool:
        with self._cv:
            if self._owner in (None, who):
                self._owner = who
                return True
            return False

    def acquire(self, who: object, timeout: float) -> bool:
        with self._cv:
            if not self._cv.wait_for(lambda: self._owner in (None, who), timeout):
                return False
            self._owner = who
            return True

    def release(self, who: object) -> None:
        with self._cv:
            if self._owner is who:
                self._owner = None
                self._cv.notify_all()


class ServerContext:
    def __init__(
        self,
        backend: Backend,
        dump_dir: str | None = None,
        idle_timeout: float = 60.0,
        lock_timeout: float = 30.0,
    ) -> None:
        self.backend = backend
        self.arbiter = PrinterArbiter()
        self.dump_dir = Path(dump_dir) if dump_dir else None
        if self.dump_dir:
            self.dump_dir.mkdir(parents=True, exist_ok=True)
        self.idle_timeout = idle_timeout
        self.lock_timeout = lock_timeout
        self.engine = st.EngineState()  # last known printer state

    def query_engine(self) -> st.EngineState:
        """Ask the real printer. Caller must hold the arbiter lock."""
        try:
            self.engine = self.backend.query_status()
        except BackendError as e:
            log.warning("status query failed: %s", e)
            self.engine = st.EngineState.unreachable()
        return self.engine


class Session:
    """One TCP connection from a client (DYMO Connect, dymon, ...)."""

    def __init__(self, ctx: ServerContext, sock: socket.socket, peer: tuple) -> None:
        self.ctx = ctx
        self.sock = sock
        self.peer = f"{peer[0]}:{peer[1]}"
        self.parser = StreamParser()
        self.settings = JobSettings()
        self.job_active = False  # between ESC s and ESC Q
        self.backend_job_open = False
        self.backend_failed = False
        self.has_lock = False
        self.label_index = 0
        self.labels_printed = 0
        self.total_labels = 0

    # -- connection loop -------------------------------------------------------

    def run(self) -> None:
        log.info("[%s] connected", self.peer)
        self.sock.settimeout(self.ctx.idle_timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        dump = None
        if self.ctx.dump_dir:
            name = f"{time.strftime('%Y%m%d-%H%M%S')}_{self.peer.replace(':', '_')}.bin"
            dump = open(self.ctx.dump_dir / name, "wb")
            log.info("[%s] raw dump -> %s", self.peer, self.ctx.dump_dir / name)
        try:
            while True:
                try:
                    data = self.sock.recv(65536)
                except socket.timeout:
                    log.warning("[%s] idle for %.0fs, closing", self.peer, self.ctx.idle_timeout)
                    break
                if not data:
                    break
                if dump:
                    dump.write(data)
                    dump.flush()
                log.debug("[%s] <- %d bytes", self.peer, len(data))
                for cmd in self.parser.feed(data):
                    self.handle(cmd)
        except ProtocolError as e:
            log.error("[%s] protocol error: %s", self.peer, e)
        except OSError as e:
            log.warning("[%s] connection error: %s", self.peer, e)
        finally:
            if dump:
                dump.close()
            self._finish()

    def _finish(self) -> None:
        if self.parser.pending:
            log.warning("[%s] %d bytes of an incomplete command left at disconnect", self.peer, self.parser.pending)
        if self.job_active:
            log.warning("[%s] disconnected inside job %d (no ESC Q)", self.peer, self.settings.job_id)
        self._close_backend_job()
        self._release_lock()
        log.info("[%s] disconnected, %d label(s) printed", self.peer, self.total_labels)

    def _send(self, data: bytes) -> None:
        self.sock.sendall(data)

    # -- lock / backend helpers --------------------------------------------------

    def _release_lock(self) -> None:
        if self.has_lock:
            self.ctx.arbiter.release(self)
            self.has_lock = False

    def _close_backend_job(self) -> None:
        if self.backend_job_open:
            try:
                self.ctx.backend.end_job()
            except BackendError as e:
                log.warning("[%s] end_job: %s", self.peer, e)
            self.backend_job_open = False

    def _ensure_backend_job(self) -> bool:
        if not self.has_lock:
            log.info("[%s] printing without ESC A 1 - waiting for printer lock", self.peer)
            if not self.ctx.arbiter.acquire(self, self.ctx.lock_timeout):
                log.error("[%s] printer busy for %.0fs, dropping data", self.peer, self.ctx.lock_timeout)
                self.backend_failed = True
                return False
            self.has_lock = True
        if self.backend_failed:
            return False
        if not self.backend_job_open:
            try:
                log.info("[%s] start job: %s", self.peer, self.settings.describe())
                self.ctx.backend.begin_job(self.settings)
                self.backend_job_open = True
            except BackendError as e:
                log.error("[%s] cannot start job on %s: %s", self.peer, self.ctx.backend.name, e)
                self.backend_failed = True
                self.ctx.engine = st.EngineState.unreachable()
                return False
        return True

    # -- command handling --------------------------------------------------------

    def handle(self, cmd: Command) -> None:
        if cmd.code in ("D", "s", "Q", "") or not cmd.known:
            log.info("[%s] %s", self.peer, cmd.describe())
        else:
            log.debug("[%s] %s", self.peer, cmd.describe())

        if not cmd.code:
            return  # stray bytes, already logged
        if not cmd.known:
            log.warning("[%s] unknown command ESC 0x%02X - send a raw dump (--dump-raw) to analyse it",
                        self.peer, ord(cmd.code))
            return

        handler = getattr(self, f"_cmd_{_HANDLER_NAMES.get(cmd.code, '')}", None)
        if handler:
            handler(cmd)

    def _cmd_status(self, cmd: Command) -> None:
        mode = cmd.args[0]
        temp_lock = False
        if not self.has_lock:
            got = self.ctx.arbiter.try_acquire(self)
            if got and (mode == 1 or self.job_active):
                self.has_lock = True
            elif got:
                temp_lock = True  # just a status poll while the printer is free

        if self.has_lock or temp_lock:
            engine = self.ctx.query_engine()
            if temp_lock:
                self.ctx.arbiter.release(self)
            printing = self.job_active and self.labels_printed > 0
            ps = st.PRINT_PRINTING if printing else st.PRINT_IDLE
            if self.backend_failed:
                engine = st.EngineState.unreachable()
        else:
            engine = self.ctx.engine
            ps = st.PRINT_LOCK_NOT_GRANTED if mode == 1 else st.PRINT_PRINTING

        reply = st.build_status(ps, self.settings.job_id if self.job_active else 0, self.label_index, engine)
        log.debug("[%s] -> status %s", self.peer, st.describe(reply))
        if engine.reachable and not engine.paper:
            log.warning("[%s] printer reports: no paper", self.peer)
        self._send(reply)

        if mode == 0 and not self.job_active:
            self._release_lock()

    def _cmd_job_start(self, cmd: Command) -> None:
        if self.job_active:
            log.warning("[%s] new ESC s inside job %d - closing previous job", self.peer, self.settings.job_id)
            self._close_backend_job()
        self.settings = JobSettings(job_id=struct.unpack("<I", cmd.args)[0])
        self.job_active = True
        self.backend_failed = False
        self.labels_printed = 0

    def _cmd_density(self, cmd: Command) -> None:
        self._set("density", cmd.args[0])

    def _cmd_density_preset(self, cmd: Command) -> None:
        self._set("density", {"c": 75, "d": 88, "e": 100, "g": 113}[cmd.code])

    def _cmd_label_length(self, cmd: Command) -> None:
        self._set("label_length", struct.unpack("<H", cmd.args)[0])

    def _cmd_text_mode(self, cmd: Command) -> None:
        self._set("graphics_mode", False)

    def _cmd_graphics_mode(self, cmd: Command) -> None:
        self._set("graphics_mode", True)

    def _cmd_media(self, cmd: Command) -> None:
        self._set("media", cmd.args)

    def _set(self, field: str, value) -> None:
        if self.backend_job_open and getattr(self.settings, field) != value:
            log.warning("[%s] %s changed mid-job (%r) - applies to the next job", self.peer, field, value)
        setattr(self.settings, field, value)

    def _cmd_label_index(self, cmd: Command) -> None:
        self.label_index = struct.unpack("<H", cmd.args)[0]

    def _cmd_label(self, cmd: Command) -> None:
        label = cmd.label
        assert label is not None
        if label.align != 2:
            log.warning("[%s] ESC D align=%d (only 2 = bottom seen so far)", self.peer, label.align)
        if not self._ensure_backend_job():
            return
        try:
            self.ctx.backend.print_label(label)
            self.labels_printed += 1
            self.total_labels += 1
        except BackendError as e:
            log.error("[%s] print failed: %s", self.peer, e)
            self.backend_failed = True

    def _cmd_feed(self, cmd: Command) -> None:
        short = cmd.code == "G"
        if not self._ensure_backend_job():
            return
        try:
            self.ctx.backend.feed(short)
        except BackendError as e:
            log.error("[%s] feed failed: %s", self.peer, e)
            self.backend_failed = True

    def _cmd_job_end(self, cmd: Command) -> None:
        self._close_backend_job()
        self.job_active = False
        self.labels_printed = 0
        self._release_lock()

    def _cmd_version(self, cmd: Command) -> None:
        log.debug("[%s] -> version %s", self.peer, st.VERSION_REPLY)
        self._send(st.VERSION_REPLY)

    def _cmd_unsupported_query(self, cmd: Command) -> None:
        # ESC U (NFC label SKU) exists only on the LW550; its LWW reply format is unknown.
        log.warning("[%s] %s requested - not implemented, no reply sent (please share --dump-raw output)",
                    self.peer, cmd.describe())

    def _cmd_ignore(self, cmd: Command) -> None:
        pass


_HANDLER_NAMES = {
    "A": "status",
    "s": "job_start",
    "C": "density",
    "c": "density_preset",
    "d": "density_preset",
    "e": "density_preset",
    "g": "density_preset",
    "L": "label_length",
    "h": "text_mode",
    "i": "graphics_mode",
    "M": "media",
    "n": "label_index",
    "D": "label",
    "G": "feed",
    "E": "feed",
    "Q": "job_end",
    "V": "version",
    "U": "unsupported_query",
    "T": "ignore",
    "o": "ignore",
    "q": "ignore",
    "@": "ignore",
    "*": "ignore",
}


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        Session(self.server.ctx, self.request, self.client_address).run()  # type: ignore[attr-defined]


class LwwServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address: tuple[str, int], ctx: ServerContext) -> None:
        super().__init__(address, _Handler)
        self.ctx = ctx
