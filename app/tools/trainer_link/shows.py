"""Where a paired Show connects to the trainer and sends its Home Assistant names.

The Show reads the names the recogniser is trained on from Home Assistant with
its own token, in the form `tools/show_settings.py --snapshot` writes, and sends
them here (`docs/show-customer-setup.md`, "Pairing the trainer with a Show",
step 4). The trainer never sees the token.

The connection is the voice server's session connection with a role of its own:

1. TLS in which each side presents the certificate the other kept when they
   paired. A Show this trainer has not paired fails the handshake, so nothing
   below reads a byte from it.
2. The sixteen-byte preamble (`protocol.py`): the Show offers its versions and
   the role `ROLE_TRAINER`; the trainer accepts or refuses as the voice server
   would, saying which.
3. The Show sends one control frame,

       {"type": "names", "room": "kitchen", "bytes": 61234, "sha256": "<hex>",
        "encoding": "gzip"}

   then the gzip-compressed JSON of the names in bulk frames, each an
   eight-byte big-endian offset followed by the bytes at that offset, in order.
4. The trainer checks the size and the SHA-256, unpacks it, checks it has the
   parts `show_settings.build` reads, keeps it, and answers with one control
   frame: `{"type": "names_received", "exposed": 112}` or
   `{"type": "names_refused", "reason": "..."}`. It then trains on them
   (`training.py`).

Or, on a connection of its own, the Show asks for what was trained for it,
saying which version it already holds:

    {"type": "result", "have": "3f0c9a1d2b4e5f60"}

and the trainer answers with how the training stands,

    {"type": "status", "state": "training", "step": "embedding synth2",
     "done": 5, "steps": 11}

(or `"idle"`, `"failed"` with a reason, or `"ready"` with the version the Show
already holds), or, when it has a version the Show does not, with

    {"type": "result", "version": "...", "files": [{"name": "selector.onnx",
     "bytes": 7080967, "sha256": "<hex>"}, ...], "settings": "<settings.conf>"}

followed by the files' bytes, one after another in that order, in bulk frames
whose offsets count from the start of the first file.

On another connection of its own the Show asks for a newer version of its app,
saying which version it is, and the trainer answers with the version list, or
"" when it has none (`updates.py`), and whether a person opened it as a file:

    {"type": "update", "have": 524156}
    {"type": "update", "list": "<latest.json>", "chosen": false}

A Show that wants none of it closes the connection. Otherwise it asks for a
version's files, and the trainer answers that it is still fetching them, that it
can't, or that they follow, one after another in that order, in bulk frames as
above. The Show checks them against the list and says it has them:

    {"type": "update_files", "files": ["echo-show-524156.apk.1", ...]}
    {"type": "update_files", "state": "sending", "bytes": 28447778}
    {"type": "update_files", "state": "kept"}

(or `"fetching"`, or `"failed"` with a reason, in place of `"sending"`). A trainer
from before 1.1 answers the first message with `names_refused`.

While somebody at the trainer waits for a problem report (`reports.py`), the
status above has `"report": true` as well, and the Show then sends one on another
connection, gzip-compressed text in bulk frames as the names are:

    {"type": "report", "bytes": 48211, "sha256": "<hex>", "encoding": "gzip"}
    {"type": "report_received"}

(or `"report_refused"` with a reason). A Show's app from before reports ignores it.

What it keeps, in the folder given for Shows, one folder per Show by its device
identifier: `names.json`, which `tools/show_settings.py --from-snapshot` and
`tools/adapt_show.py --from-snapshot` read as they are, and `show.json`, with the
room the Show is in and when the names arrived.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import os
import ssl
import time
import zlib
from collections.abc import Callable
from pathlib import Path

from . import identity as ident
from . import protocol as p
from . import reports as problem
from . import training as trained
from . import updates as new_versions

_LOGGER = logging.getLogger(__name__)

HANDSHAKE_TIMEOUT_S = 10.0
# Between one frame and the next. The Show writes the names in one go, so a
# long silence is a Show that has gone, not one that is thinking.
FRAME_TIMEOUT_S = 30.0
# Bound the upload and the expanded snapshot separately to limit memory use.
MOST_PACKED = 16 << 20
MOST_UNPACKED = 128 << 20
# The size of each bulk frame of a result, the bound the protocol reserves.
CHUNK = 16 * 1024
# The parts `tools/show_settings.py` `build` reads, and the type each must be.
PARTS = {"exposed": list, "areas": list, "devices": list, "entries": dict, "states": dict}


class Refused(Exception):
    """The names were not taken; the message is the reason sent to the Show."""


class Listener:
    """The trainer's session port, for Shows it has paired with."""

    def __init__(self, me: ident.Identity, store, folder: Path, host: str, port: int,
                 on_names: Callable[[str, Path], None] | None = None,
                 trainings: dict[str, trained.Training] | None = None,
                 on_asked: Callable[[str, str], None] | None = None,
                 accept_names: Callable[[str], bool] | None = None,
                 updates: new_versions.Updates | None = None,
                 reports: problem.Reports | None = None) -> None:
        self._me = me
        self._store = store
        self._folder = Path(folder)
        self._host = host
        self._port = port
        # Each Show's training, by its device identifier, for the result
        # requests; whoever starts trainings adds to it.
        self.trainings = trainings if trainings is not None else {}
        self._on_asked = on_asked
        self._on_names = on_names
        self._accept_names = accept_names
        self._updates = updates
        self._reports = reports
        self._server: asyncio.base_events.Server | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._connected, self._host, self._port)
        port = self._server.sockets[0].getsockname()[1]
        _LOGGER.info("listening for paired Shows on %s:%d", self._host, port)

    @property
    def port(self) -> int:
        assert self._server is not None
        return self._server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    def _context(self) -> ssl.SSLContext:
        """Read at each connection, so a Show paired a moment ago is let in."""
        bundle = "".join(show.cert for show in self._store.adopted())
        return ident.session_context(self._me, bundle)

    async def _connected(self, reader, writer) -> None:
        peer = writer.get_extra_info("peername")
        where = f"{peer[0]}:{peer[1]}" if peer else "unknown"
        try:
            await writer.start_tls(self._context(), ssl_handshake_timeout=HANDSHAKE_TIMEOUT_S)
        except (ssl.SSLError, OSError, TimeoutError) as error:
            _LOGGER.info("a connection from %s did not complete the handshake: %s", where, error)
            writer.close()
            return
        try:
            show = await self._establish(reader, writer, where)
            if show is not None:
                await self._receive(reader, writer, show, where)
        except (OSError, asyncio.IncompleteReadError, TimeoutError,
                p.FrameError, p.PreambleError, ValueError) as error:
            _LOGGER.warning("the connection from %s ended: %s", where, error)
        finally:
            writer.close()

    async def _establish(self, reader, writer, where: str):
        """The paired Show at the other end, once the preamble is accepted; None if refused."""
        der = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
        show = self._store.by_fingerprint(ident.fingerprint(der)) if der else None
        kind, lowest, highest, role, _reason = await p.read_preamble(reader)
        if kind != p.KIND_OFFER:
            _LOGGER.warning("a connection from %s opened with kind 0x%02x, not an offer",
                            where, kind)
            return None
        refusal, chosen = 0, 0
        if show is None:
            refusal = p.REFUSE_NOT_ADOPTED
        elif role != p.ROLE_TRAINER:
            refusal = p.REFUSE_NO_SUCH_ROLE
        else:
            chosen = min(highest, p.PROTOCOL_VERSION_MAX)
            if chosen < max(lowest, p.PROTOCOL_VERSION_MIN):
                refusal = (p.REFUSE_TOO_OLD if highest < p.PROTOCOL_VERSION_MIN
                           else p.REFUSE_TOO_NEW)
        if refusal:
            _LOGGER.warning("refused a connection from %s: %s", where,
                            p.REFUSAL_NAMES.get(refusal, refusal))
            writer.write(p.encode_preamble(p.KIND_REFUSE, role=role, reason=refusal))
            await writer.drain()
            return None
        writer.write(p.encode_preamble(p.KIND_ACCEPT, chosen, 0, p.ROLE_TRAINER))
        await writer.drain()
        return show

    async def _receive(self, reader, writer, show, where: str) -> None:
        frame_type, payload = await asyncio.wait_for(p.read_frame(reader), FRAME_TIMEOUT_S)
        request = p.parse_control(payload) if frame_type == p.CONTROL else {}
        if request.get("type") == "result":
            await self._send_result(writer, show, str(request.get("have", "")), where)
            return
        if request.get("type") == "update":
            await self._send_update(reader, writer, show, request.get("have"), where)
            return
        if request.get("type") == "report":
            await self._take_report(reader, writer, show, request, where)
            return
        try:
            if request.get("type") != "names":
                raise Refused(f"expected names or a result request, got {request.get('type')!r}")
            room, snapshot = await read_names(reader, request)
            if self._accept_names and not self._accept_names(show.device_id):
                raise Refused("The trainer is busy. Try again after this training finishes.")
            kept = self.keep(show, room, snapshot)
        except Refused as refusal:
            _LOGGER.warning("refused the names from %s (%s): %s", show.name, where, refusal)
            writer.write(p.encode_control({"type": "names_refused", "reason": str(refusal)}))
            await writer.drain()
            return
        exposed = len(snapshot["exposed"])
        _LOGGER.info("names from %s (%s): %d exposed entities, room %r, kept in %s",
                     show.name, where, exposed, room, kept)
        # Before the answer, so a training is under way by the time the Show,
        # told its names were taken, asks how it is going.
        if self._on_names is not None:
            self._on_names(show.device_id, kept)
        writer.write(p.encode_control({"type": "names_received", "exposed": exposed}))
        await writer.drain()

    async def _take_report(self, reader, writer, show, request: dict, where: str) -> None:
        """A problem report, taken only while somebody here waits for this Show's."""
        try:
            if self._reports is None or not self._reports.wanted(show.device_id):
                raise Refused("nobody asked for a report")
            packed = await read_packed(reader, request, "report", problem.MOST_PACKED)
            text = inflate(packed, "report", problem.MOST_UNPACKED)
            # The wait can have been given up while it arrived.
            if not self._reports.wanted(show.device_id):
                raise Refused("nobody waits for the report any more")
        except Refused as refusal:
            _LOGGER.warning("refused a report from %s (%s): %s", show.name, where, refusal)
            answer = {"type": "report_refused", "reason": str(refusal)}
        else:
            self._reports.came(show.device_id, text)
            answer = {"type": "report_received"}
        writer.write(p.encode_control(answer))
        await writer.drain()

    async def _send_result(self, writer, show, have: str, where: str) -> None:
        """What was trained for `show`, if it holds an older version; else how training stands."""
        training = self.trainings.get(show.device_id)
        if training is None:
            # A result trained before this trainer started, kept on disk.
            training = trained.Training(self._folder / show.device_id, [], [])
            if training.result is not None:
                self.trainings[show.device_id] = training
        if self._on_asked is not None:
            self._on_asked(show.device_id, have)
        result = training.result
        if training.state != trained.READY or result is None or result["version"] == have:
            status = training.status()
            if self._reports is not None and self._reports.wanted(show.device_id):
                status["report"] = True
            writer.write(p.encode_control(status))
            await writer.drain()
            return
        _LOGGER.info("sending %s version %s (%d bytes) to %s (%s), which holds %r",
                     show.name, result["version"], sum(f["bytes"] for f in result["files"]),
                     show.name, where, have)
        writer.write(p.encode_control({"type": "result", "version": result["version"],
                                       "files": result["files"],
                                       "settings": result["settings"]}))
        await self._send_files(writer, training.payload())

    async def _send_files(self, writer, paths: list[Path],
                          sent: Callable[[int], None] = lambda done: None) -> None:
        """The files' bytes, one after another, in bulk frames; `sent` hears how far it is."""
        offset = 0
        for path in paths:
            data = await asyncio.to_thread(path.read_bytes)
            for start in range(0, len(data), CHUNK):
                chunk = data[start:start + CHUNK]
                writer.write(p.encode(p.BULK, offset.to_bytes(8, "big") + chunk))
                offset += len(chunk)
                await writer.drain()
                sent(offset)

    async def _send_update(self, reader, writer, show, have: object, where: str) -> None:
        """The version list, then the files of the version the Show wants, if it wants one."""
        text, chosen = "", False
        if self._updates is not None and type(have) is int:
            text, chosen = await self._updates.offer(have)
        writer.write(p.encode_control({"type": "update", "list": text, "chosen": chosen}))
        await writer.drain()
        try:
            frame_type, payload = await asyncio.wait_for(p.read_frame(reader), FRAME_TIMEOUT_S)
        except (OSError, asyncio.IncompleteReadError, TimeoutError):
            return      # it wants none of it
        request = p.parse_control(payload) if frame_type == p.CONTROL else {}
        if request.get("type") != "update_files" or self._updates is None:
            raise p.FrameError(f"expected a request for files, got {request.get('type')!r}")
        answer = {"type": "update_files"}
        try:
            paths = await self._updates.files(request.get("files"))
        except new_versions.Wrong as error:
            _LOGGER.warning("no update for %s (%s): %s", show.name, where, error)
            writer.write(p.encode_control({**answer, "state": "failed", "reason": str(error)}))
            await writer.drain()
            return
        if paths is None:
            writer.write(p.encode_control({**answer, "state": "fetching"}))
            await writer.drain()
            return
        total = sum(path.stat().st_size for path in paths)
        _LOGGER.info("sending an update of %d bytes to %s (%s), which has version %s",
                     total, show.name, where, have)
        writer.write(p.encode_control({**answer, "state": "sending", "bytes": total}))
        kept = False
        try:
            await self._send_files(writer, paths,
                                   lambda done: self._updates.sending(done, total))
            frame_type, payload = await asyncio.wait_for(p.read_frame(reader), FRAME_TIMEOUT_S)
            kept = frame_type == p.CONTROL and p.parse_control(payload) == {
                **answer, "state": "kept"}
        finally:
            self._updates.ended(kept)

    def keep(self, show, room: str, snapshot: dict) -> Path:
        """Write the names and the room under the Show's own folder; returns the folder."""
        folder = self._folder / show.device_id
        folder.mkdir(parents=True, exist_ok=True)
        write_atomic(folder / "names.json", json.dumps(snapshot, indent=1).encode())
        write_atomic(folder / "show.json", json.dumps(
            {"device_id": show.device_id, "name": show.name, "room": room,
             "received_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
            indent=1).encode())
        return folder


async def read_names(reader, header: dict) -> tuple[str, dict]:
    """The room and the names a Show described in `header` and sent; raises Refused."""
    room = header.get("room", "")
    if not isinstance(room, str):
        raise Refused("the names' description has no room")
    return room, unpack(await read_packed(reader, header, "names", MOST_PACKED))


async def read_packed(reader, header: dict, what: str, most: int) -> bytes:
    """The gzip bytes a Show described in `header` and sent, checked; raises Refused."""
    size, digest = header.get("bytes"), header.get("sha256")
    if type(size) is not int or not 0 < size <= most:
        raise Refused(f"the {what}: size {size!r} is not between 1 and {most} bytes")
    if not isinstance(digest, str):
        raise Refused(f"the {what}: the description has no SHA-256")
    if header.get("encoding") != "gzip":
        raise Refused(f"the {what}: packed as {header.get('encoding')!r}, not gzip")
    packed = bytearray()
    while len(packed) < size:
        frame_type, payload = await asyncio.wait_for(p.read_frame(reader), FRAME_TIMEOUT_S)
        if frame_type != p.BULK or len(payload) <= 8:
            raise Refused(f"the {what}: a frame was not a bulk frame with bytes in it")
        offset = int.from_bytes(payload[:8], "big")
        if offset != len(packed) or len(packed) + len(payload) - 8 > size:
            raise Refused(f"bytes at offset {offset} after {len(packed)} of {size}")
        packed += payload[8:]
    if hashlib.sha256(packed).hexdigest() != digest.lower():
        raise Refused(f"the {what}: the SHA-256 does not match")
    return bytes(packed)


def inflate(packed: bytes, what: str, most: int) -> bytes:
    """The bytes in a gzip, no more than `most` of them; raises Refused."""
    unpacker = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        text = unpacker.decompress(packed, most)
    except zlib.error as error:
        raise Refused(f"the {what}: not gzip: {error}") from error
    if unpacker.unconsumed_tail:
        raise Refused(f"the {what}: unpacks to more than {most} bytes")
    return text


def unpack(packed: bytes) -> dict:
    """The names from their gzip bytes, with the parts the settings rules read."""
    text = inflate(packed, "names", MOST_UNPACKED)
    try:
        snapshot = json.loads(text)
    except ValueError as error:
        raise Refused(f"the names are not JSON: {error}") from error
    if not isinstance(snapshot, dict):
        raise Refused("the names are not a JSON object")
    for part, kind in PARTS.items():
        if not isinstance(snapshot.get(part), kind):
            raise Refused(f"the names have no {part!r} {kind.__name__}")
    return snapshot


def pack(snapshot: dict) -> bytes:
    """What a Show sends: the names as gzip-compressed JSON. For tests and tools."""
    return gzip.compress(json.dumps(snapshot).encode())


def write_atomic(path: Path, data: bytes) -> None:
    partial = path.with_name(path.name + ".partial")
    with open(partial, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(partial, path)
    ident.fsync_directory(path.parent)
