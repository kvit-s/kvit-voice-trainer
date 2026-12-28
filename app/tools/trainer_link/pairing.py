"""Pair a Show and verify the status of an existing pairing."""

from __future__ import annotations

import asyncio
import binascii
import hashlib
import hmac
import logging
import secrets
import ssl
import struct
import time
from collections import deque
from dataclasses import dataclass
from . import identity as ident
from . import protocol as p
from .adoption import AdoptionStore, CodeResult, WRONG_CODE

_LOGGER = logging.getLogger(__name__)
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 10
PER_SOURCE_PER_MINUTE = 6
IN_TOTAL_PER_MINUTE = 30
RATE_WINDOW_S = 60.0
EXCHANGE_DEADLINE_S = 600.0
MESSAGE_DEADLINE_S = 60.0


class PairingError(Exception):
    """This exchange cannot go on, and the message is what the log gets."""


class Refuse(PairingError):
    """...and this is what the peer is told before the connection closes."""

    def __init__(self, reason: str, retry_after_s: float = 0.0) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after_s = retry_after_s


def normalise(code: str) -> str:
    """The code as it was printed, whatever a person typed.

    A code is read off a label under a kitchen cupboard and typed into a phone,
    so case, the hyphen that splits it into two groups of five, and the three
    substitutions a reader makes without noticing -- I and L for 1, O for 0 --
    all have to survive. Anything left outside the alphabet after that is not a
    code, and saying so is not a leak: it is a statement about the shape of
    what was typed and not about the secret.
    """
    folded = code.upper().replace("-", "").replace(" ", "").replace("_", "")
    folded = folded.replace("I", "1").replace("L", "1").replace("O", "0")
    if len(folded) != CODE_LENGTH:
        raise ValueError(f"an adoption code is {CODE_LENGTH} characters, and that "
                         f"is {len(folded)}")
    for character in folded:
        if character not in ALPHABET:
            raise ValueError(f"{character!r} is not one of the characters an "
                             f"adoption code is printed from")
    return folded


def valid_code(code: str) -> bool:
    try:
        normalise(code)
    except ValueError:
        return False
    return True


def derive(code: str, device_id: str, iterations: int) -> bytes:
    """The key both sides derive from the printed code.

    Salted with the device identifier, so a table precomputed for one unit is
    useless against the next.

    **Where this runs matters.** Gate 0 measured the unit's pure-Python PBKDF2
    at 351 microseconds an iteration on its Cortex-A8, so the shipped 8000
    iterations cost it 2.83 seconds of its single core. On the unit that runs
    on the pairing thread, never the audio loop and never the frame reader; on
    this side it runs through `asyncio.to_thread`, so the event loop keeps
    serving every other room in the house while it happens.

    The iteration count is not what protects the code -- the bridge's ladder
    and the code's own fifty bits are -- so it is only there to make an offline
    grind of a captured proof expensive, and 8000 against 20000 moves that by
    1.3 bits while costing the unit 4.3 seconds it does not have.
    """
    return hashlib.pbkdf2_hmac("sha256", normalise(code).encode("ascii"),
                               p.ADOPT_SALT_PREFIX + device_id.encode("ascii"),
                               iterations, 32)


def transcript(device_id: str, unit_nonce: bytes, bridge_nonce: bytes,
               unit_der: bytes, bridge_der: bytes, version: int) -> bytes:
    """The 158 bytes both sides sign and prove over.

    Fixed-length throughout, so there is no ambiguity about where one field
    ends and the next begins -- which is what stops a certificate hash from
    being read as part of a nonce by a peer that was told different lengths.
    """
    return (p.ADOPT_CONTEXT                             # 13
            + binascii.unhexlify(device_id)             # 16
            + unit_nonce                                # 32
            + bridge_nonce                              # 32
            + hashlib.sha256(unit_der).digest()         # 32
            + hashlib.sha256(bridge_der).digest()       # 32
            + struct.pack(">B", version))               # 1


def proof(key: bytes, party: bytes, transcript_bytes: bytes) -> bytes:
    return hmac.new(key, party + transcript_bytes, hashlib.sha256).digest()


@dataclass
class Exchange:
    """What one pairing connection has established so far.

    Kept as an object rather than as locals so that the ordering rules above
    are checkable from outside: `tests/test_pairing.py` drives an exchange and
    asserts that nothing was recorded and no proof was sent while `attested`
    was false.
    """

    device_id: str = ""
    fingerprint: str = ""
    cert_pem: str = ""
    unit_der: bytes = b""
    unit_nonce: bytes = b""
    bridge_nonce: bytes = b""
    version: int = p.PROTOCOL_VERSION_MAX
    attested: bool = False
    peer: str = ""


class Server:
    """Listen for pairing requests and signed status enquiries."""

    def __init__(self, config, identity: ident.Identity, store: AdoptionStore) -> None:
        self._config = config
        self._identity = identity
        self._store = store
        self._context = ident.pairing_context(identity)
        self._server: asyncio.Server | None = None
        self._per_source: dict[str, deque[float]] = {}
        self._all: deque[float] = deque()
        self._connections: set[asyncio.Task] = set()

    @property
    def port(self) -> int:
        return self._config.pairing.listen_port

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._on_connect, self._config.pairing.listen_host,
            self._config.pairing.listen_port)
        _LOGGER.info("pairing listening on %s:%d as %s",
                     self._config.pairing.listen_host,
                     self._config.pairing.listen_port, self._identity.describe())

    async def close(self) -> None:
        if self._server is None:
            return
        self._server.close()
        for task in list(self._connections):
            task.cancel()
        await self._server.wait_closed()

    # -- rate limiting, before anything is parsed -------------------------

    def _allow(self, source: str) -> bool:
        now = time.monotonic()
        for stamps in list(self._per_source.values()):
            while stamps and stamps[0] < now - RATE_WINDOW_S:
                stamps.popleft()
        self._per_source = {host: stamps for host, stamps in self._per_source.items()
                            if stamps}
        while self._all and self._all[0] < now - RATE_WINDOW_S:
            self._all.popleft()
        mine = self._per_source.setdefault(source, deque())
        if len(mine) >= PER_SOURCE_PER_MINUTE or len(self._all) >= IN_TOTAL_PER_MINUTE:
            return False
        mine.append(now)
        self._all.append(now)
        return True

    # -- one connection ----------------------------------------------------

    async def _on_connect(self, reader, writer) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._connections.add(task)
        peer = writer.get_extra_info("peername")
        source = peer[0] if peer else "unknown"
        try:
            if not self._allow(source):
                _LOGGER.warning("refusing a pairing connection from %s: over the "
                                "rate limit of %d per source and %d in total per "
                                "minute", source, PER_SOURCE_PER_MINUTE,
                                IN_TOTAL_PER_MINUTE)
                # Closed without a TLS handshake, which is the point of counting
                # here: a flood costs an accept rather than a key agreement.
                writer.close()
                return
            await writer.start_tls(self._context)
            await asyncio.wait_for(self._exchange(reader, writer, source),
                                   EXCHANGE_DEADLINE_S)
        except asyncio.CancelledError:
            raise
        except Refuse as error:
            # Told rather than dropped. A unit that is left waiting cannot say
            # anything useful to the person standing beside it, and "wrong
            # code, try again in N seconds" is the whole difference between a
            # setup page that explains itself and one that does not.
            _LOGGER.info("pairing connection from %s refused: %s", source, error)
            try:
                await send_refusal(writer, error.reason, error.retry_after_s)
            except (OSError, ConnectionError):
                pass
        except (TimeoutError, ConnectionError, OSError, EOFError,
                ssl.SSLError) as error:
            # `EOFError` is here for `asyncio.IncompleteReadError`, which is
            # what `readexactly` raises when a peer hangs up between messages
            # and which inherits from `EOFError` rather than from any of the
            # connection errors. A buyer walking away from the setup page, a
            # unit rebooting mid-exchange and a rate-limited client giving up
            # all produce it, and without this line each one is logged as a
            # bridge failure with a full traceback.
            _LOGGER.info("pairing connection from %s ended: %s", source, error)
        except PairingError as error:
            _LOGGER.info("pairing connection from %s ended: %s", source, error)
        except Exception:                          # noqa: BLE001
            _LOGGER.exception("pairing connection from %s failed", source)
        finally:
            if task is not None:
                self._connections.discard(task)
            try:
                writer.close()
            except OSError:
                pass

    async def _exchange(self, reader, writer, source: str) -> None:
        message = await self._read(reader)
        kind = message.get("type")

        if kind == p.PAIR_STATUS:
            # The signed adoption-state enquiry, which is a different
            # conversation on the same port: one message each way, no code, and
            # nothing recorded.
            await self._answer_status(writer, message)
            return
        if kind != p.PAIR_HELLO:
            raise Refuse("that is not how an adoption begins")

        state = await self._hello(writer, message, source)
        await self._attest(reader, state)
        await self._prove(reader, writer, state)

    # -- step 1 and 2: hello and offer ------------------------------------

    async def _hello(self, writer, message: dict, source: str) -> Exchange:
        state = Exchange(peer=source)
        state.device_id = str(message.get("device_id", ""))
        state.cert_pem = str(message.get("cert", ""))
        try:
            certificate = ident.check_unit_certificate(state.cert_pem, state.device_id)
        except ident.IdentityError as error:
            raise Refuse(str(error)) from error
        state.unit_der = ident.der_of(state.cert_pem)
        state.fingerprint = ident.fingerprint(state.unit_der)
        state.unit_nonce = _nonce(message.get("nonce"))
        proto_min = int(message.get("proto_min", p.PROTOCOL_VERSION_MIN))
        proto_max = int(message.get("proto_max", p.PROTOCOL_VERSION_MAX))

        held = self._store.by_fingerprint(state.fingerprint)
        if held is not None and held.state == "adopted":
            # Never creates or touches a pending entry: a pending entry may not
            # modify an adopted record, and the unit's answer is to use the
            # session port it already has a place on.
            raise Refuse("already adopted")

        chosen = min(proto_max, p.PROTOCOL_VERSION_MAX)
        if chosen < max(proto_min, p.PROTOCOL_VERSION_MIN):
            raise Refuse(
                f"no protocol version in common: the unit speaks "
                f"{proto_min}-{proto_max} and this bridge speaks "
                f"{p.PROTOCOL_VERSION_MIN}-{p.PROTOCOL_VERSION_MAX}")
        state.version = chosen
        state.bridge_nonce = _fresh_nonce()

        _LOGGER.info("unit %s (%s) asked to be adopted, from %s",
                     state.device_id, ident.common_name(certificate), source)
        # Nothing is recorded yet. The offer carries no proof, because no code
        # has been typed and because a proof handed to an unattested peer is
        # the whole of the attack `pair-attest` exists to stop.
        await self._send(writer, p.PAIR_OFFER,
                         bridge_name=self._config.pairing.bridge_name,
                         bridge_id=self._identity.bridge_id,
                         cert=self._identity.cert_pem,
                         nonce=state.bridge_nonce.hex(),
                         proto=state.version)
        return state

    # -- step 3: the unit proves it holds its own key ---------------------

    async def _attest(self, reader, state: Exchange) -> None:
        message = await self._read(reader)
        if message.get("type") != p.PAIR_ATTEST:
            raise Refuse("the unit did not attest, so nothing is recorded for it")
        try:
            signature = bytes.fromhex(str(message.get("attest", "")))
        except ValueError as error:
            raise Refuse("the attestation is not hexadecimal") from error
        certificate = ident.check_unit_certificate(state.cert_pem, state.device_id)
        message_bytes = p.ATTEST_CONTEXT + self._transcript(state)
        if not ident.verify(certificate, signature, message_bytes):
            raise Refuse("the attestation does not verify against the certificate "
                         "it arrived with")
        state.attested = True

        entry = self._store.note_pending(state.fingerprint, state.device_id,
                                         state.cert_pem, state.peer,
                                         p.PROTOCOL_VERSION_MIN, state.version)
        if entry is None:
            raise Refuse("pending list full")
        self._store.mark_attested(state.fingerprint)

    # -- steps 4 to 6: the code, both proofs, and the record --------------

    async def _prove(self, reader, writer, state: Exchange) -> None:
        armed = await self._store.wait_armed(state.fingerprint, EXCHANGE_DEADLINE_S)
        if armed is None:
            raise PairingError("nobody typed a code for this unit before the "
                               "exchange timed out")

        waiting = self._store.wait_seconds(state.fingerprint)
        if waiting > 0:
            self._store.answer(state.fingerprint,
                               CodeResult("rate_limited", seconds=waiting))
            raise Refuse("wrong code", retry_after_s=waiting)

        transcript_bytes = self._transcript(state)
        # In a thread, so that the two-to-three seconds this costs does not
        # stop the event loop serving every other room in the house.
        key = await asyncio.to_thread(derive, armed.code, state.device_id,
                                      self._store.iterations)
        await self._send(writer, p.PAIR_PROVE,
                         proof=proof(key, b"bridge", transcript_bytes).hex())

        message = await self._read(reader)
        kind = message.get("type")
        if kind == p.PAIR_REFUSED:
            # The unit did not recognise the proof, so the code was wrong. It
            # says so rather than falling silent, which is what lets the owner
            # be told "that code was wrong" instead of watching nothing happen.
            delay = self._store.note_wrong_code(state.fingerprint)
            self._store.answer(state.fingerprint,
                               CodeResult(WRONG_CODE, seconds=delay))
            raise PairingError(
                f"the unit refused this bridge's proof ({message.get('reason')}), "
                f"so the code was wrong; the next attempt waits {delay:.0f} s")
        if kind != p.PAIR_ACCEPT:
            raise Refuse("the unit did not answer the proof")

        try:
            offered = bytes.fromhex(str(message.get("proof", "")))
        except ValueError as error:
            raise Refuse("the unit's proof is not hexadecimal") from error
        expected = proof(key, b"unit", transcript_bytes)
        if not hmac.compare_digest(offered, expected):
            delay = self._store.note_wrong_code(state.fingerprint)
            self._store.answer(state.fingerprint,
                               CodeResult(WRONG_CODE, seconds=delay))
            raise Refuse("wrong code", retry_after_s=delay)

        try:
            unit = self._store.complete(state.fingerprint, armed.unit_name)
        except OSError as error:
            # A full disk is the realistic one. The adoption is abandoned
            # before `pair-done`, so the unit is never left pinned to a bridge
            # that failed to record it.
            self._store.answer(state.fingerprint, CodeResult("no_answer"))
            raise Refuse(f"the adoption could not be recorded: {error}") from error

        result = self._store.result_for(unit)
        await self._send(writer, p.PAIR_DONE, unit_name=unit.name,
                         adopted_at=unit.adopted_at)
        self._store.answer(state.fingerprint, result)

    def _transcript(self, state: Exchange) -> bytes:
        return transcript(state.device_id, state.unit_nonce, state.bridge_nonce,
                          state.unit_der, self._identity.der, state.version)

    # -- the signed adoption-state enquiry ---------------------------------

    async def _answer_status(self, writer, message: dict) -> None:
        """Tell a unit, in a form it can check, whether this bridge holds it.

        The trigger on the unit is three session handshakes in a row that
        failed against a candidate whose advertised fingerprint matched its
        pin. Refusal code 0x03 is unreachable in that case, because the
        handshake dies before the preamble, so this is how the unit learns the
        truth without trusting a bare TLS alert -- which anybody on the network
        can produce at will.

        The unit signs the question, so only a unit can ask about its own
        state. When this bridge holds no certificate for the identifier it
        answers `unknown` without verifying, which reveals only that it does
        not know an identifier the asker already had.
        """
        device_id = str(message.get("device_id", ""))
        if not ident.is_device_id(device_id):
            raise Refuse("that is not a device identifier")
        nonce = _nonce(message.get("nonce"))

        record = None
        for unit in self._store.adopted() + self._store.tombstones():
            if unit.device_id == device_id:
                record = unit
                break

        if record is None:
            state = "unknown"
        else:
            try:
                signature = bytes.fromhex(str(message.get("sig", "")))
            except ValueError as error:
                raise Refuse("the enquiry's signature is not hexadecimal") from error
            certificate = ident.check_unit_certificate(record.cert, device_id)
            asked = p.STATUS_CONTEXT + binascii.unhexlify(device_id) + nonce
            if not ident.verify(certificate, signature, asked):
                raise Refuse("the enquiry is not signed by the unit it asks about")
            state = "adopted" if record.state == "adopted" else "released"

        answer = (p.STATE_CONTEXT + binascii.unhexlify(device_id) + nonce
                  + state.encode("ascii"))
        await self._send(writer, p.PAIR_STATE, state=state, nonce=nonce.hex(),
                         sig=self._identity.sign(answer).hex())
        _LOGGER.info("answered a signed adoption-state enquiry for %s: %s",
                     device_id, state)

    # -- frames ------------------------------------------------------------

    async def _read(self, reader, deadline: float = MESSAGE_DEADLINE_S) -> dict:
        """One control message, with the payload capped before it is allocated.

        `protocol.read_frame` allows a megabyte, which is right for audio and
        wrong for a listener anybody on the network may connect to. Everything
        in this exchange is a nonce, a certificate or a signature.
        """
        header = await asyncio.wait_for(reader.readexactly(p.HEADER_SIZE), deadline)
        frame_type, length = p.HEADER.unpack(header)
        if length > p.MAX_PAIR_MESSAGE:
            raise Refuse(f"a pairing message of {length} bytes is not one")
        payload = await asyncio.wait_for(reader.readexactly(length), deadline) \
            if length else b""
        if frame_type != p.CONTROL:
            raise Refuse(f"frame type 0x{frame_type:02x} has no meaning here")
        return p.parse_control(payload)

    async def _send(self, writer, kind: str, **fields) -> None:
        message = {"type": kind}
        message.update(fields)
        writer.write(p.encode_control(message))
        await writer.drain()


async def send_refusal(writer, reason: str, retry_after_s: float = 0.0) -> None:
    message: dict = {"type": p.PAIR_REFUSED, "reason": reason}
    if retry_after_s:
        message["retry_after_s"] = round(retry_after_s, 1)
    writer.write(p.encode_control(message))
    await writer.drain()


def _nonce(value) -> bytes:
    if not isinstance(value, str) or len(value) != 64:
        raise Refuse("a nonce is 32 bytes as 64 hexadecimal characters")
    try:
        return bytes.fromhex(value)
    except ValueError as error:
        raise Refuse("the nonce is not hexadecimal") from error


def _fresh_nonce() -> bytes:
    """Fresh per connection attempt, which is what stops a replay.

    A captured `pair-accept` is a proof over a transcript that contains both
    nonces, so presenting it against a new exchange fails: the bridge computes
    its expectation over the nonces of the exchange in front of it.
    """
    return secrets.token_bytes(32)
