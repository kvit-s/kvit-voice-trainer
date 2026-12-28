"""Message framing, version checks, pairing and trainer file transfers."""

from __future__ import annotations

import asyncio
import json
import struct
from typing import Any

CONTROL = 0x03      # either direction: one JSON object
BULK = 0x05
HEADER = struct.Struct(">BI")
HEADER_SIZE = HEADER.size
MAX_FRAME = 1 << 20
PREAMBLE = struct.Struct(">4s5B7x")     # 16 bytes
PREAMBLE_SIZE = 16
PREAMBLE_MAGIC = b"ECHO"
PREAMBLE_DEADLINE_S = 5.0
KIND_OFFER = 0x01
KIND_ACCEPT = 0x02
KIND_REFUSE = 0x03
ROLE_VOICE = 0x01
ROLE_TRAINER = 0x03
PROTOCOL_VERSION_MIN = 2
PROTOCOL_VERSION_MAX = 2
REFUSE_TOO_OLD = 0x01       # the unit's highest version is below the bridge's lowest
REFUSE_TOO_NEW = 0x02       # the unit's lowest version is above the bridge's highest
REFUSE_NOT_ADOPTED = 0x03   # this certificate is not adopted here
REFUSE_RELEASED = 0x04      # the pairing was released; the unit un-pins
REFUSE_NO_SUCH_ROLE = 0x05  # phase 4 implements the voice role only
REFUSE_SUPERSEDED = 0x06    # not used at establishment; see SESSION_REFUSED
REFUSAL_NAMES = {
    REFUSE_TOO_OLD: "the unit speaks an older protocol than this bridge",
    REFUSE_TOO_NEW: "the unit speaks a newer protocol than this bridge",
    REFUSE_NOT_ADOPTED: "this certificate is not adopted here",
    REFUSE_RELEASED: "this pairing was released",
    REFUSE_NO_SUCH_ROLE: "this bridge does not serve that role",
    REFUSE_SUPERSEDED: "a newer session took this identity",
}


def encode_preamble(kind: int, first: int = 0, second: int = 0,
                    role: int = ROLE_VOICE, reason: int = 0) -> bytes:
    """One sixteen-byte record.

    `first` and `second` are the two version bytes, whose meaning depends on
    the kind: an offer carries the lowest and highest version the sender
    speaks, an accept carries the chosen version and a zero, and a refusal
    carries two zeros and puts its code in `reason`.
    """
    return PREAMBLE.pack(PREAMBLE_MAGIC, kind, first, second, role, reason)


class PreambleError(Exception):
    """The sixteen bytes were not a preamble, or never arrived."""


def parse_preamble(raw: bytes) -> tuple[int, int, int, int, int]:
    """`(kind, first, second, role, reason)` from sixteen bytes.

    A wrong magic raises rather than being answered. There is nothing useful to
    say to a peer that is not speaking this protocol, and a reply would only
    tell a scanner what is listening here.
    """
    if len(raw) != PREAMBLE_SIZE:
        raise PreambleError(f"a preamble is {PREAMBLE_SIZE} bytes, not {len(raw)}")
    magic, kind, first, second, role, reason = PREAMBLE.unpack(raw)
    if magic != PREAMBLE_MAGIC:
        raise PreambleError(f"preamble magic was {magic!r}, not {PREAMBLE_MAGIC!r}")
    return kind, first, second, role, reason


async def read_preamble(reader, deadline: float = PREAMBLE_DEADLINE_S):
    """Read and parse one preamble from an asyncio stream.

    The deadline is here rather than in the caller because a peer that opens a
    connection and then says nothing is the cheapest way to occupy a bridge,
    and every caller would otherwise have to remember it.
    """
    try:
        raw = await asyncio.wait_for(reader.readexactly(PREAMBLE_SIZE), deadline)
    except asyncio.IncompleteReadError as error:
        raise PreambleError(
            f"the connection closed after {len(error.partial)} bytes of a "
            f"{PREAMBLE_SIZE}-byte preamble") from error
    except TimeoutError as error:
        raise PreambleError(
            f"no preamble arrived within {deadline:.0f} s") from error
    return parse_preamble(raw)


def encode(frame_type: int, payload: bytes) -> bytes:
    return HEADER.pack(frame_type, len(payload)) + payload


def encode_control(message: dict[str, Any]) -> bytes:
    return encode(CONTROL, json.dumps(message, ensure_ascii=False).encode("utf-8"))


class FrameError(Exception):
    """The stream is not carrying frames any more."""


async def read_frame(reader) -> tuple[int, bytes]:
    """Read one frame from an asyncio stream. Raises on a closed connection."""
    header = await reader.readexactly(HEADER_SIZE)
    frame_type, length = HEADER.unpack(header)
    if length > MAX_FRAME:
        raise FrameError(f"frame of {length} bytes is not plausible")
    payload = await reader.readexactly(length) if length else b""
    return frame_type, payload


def parse_control(payload: bytes) -> dict[str, Any]:
    message = json.loads(payload.decode("utf-8"))
    if not isinstance(message, dict):
        raise FrameError("control frame did not carry a JSON object")
    return message
AEAD_CIPHERS = ("ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:"
                "ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384")
MDNS_SERVICE = "_echo-bridge._tcp"
ADOPT_CONTEXT = b"echo-adopt-v1"        # transcript prefix, 13 bytes
ADOPT_SALT_PREFIX = b"echo-adopt-v1|"   # PBKDF2 salt prefix
ATTEST_CONTEXT = b"echo-attest-v1"      # the unit's proof it holds its own key
STATUS_CONTEXT = b"echo-status-v1"      # the unit's signed adoption-state enquiry
STATE_CONTEXT = b"echo-state-v1"        # the bridge's signed answer
PAIR_HELLO = "pair-hello"       # unit:   device_id, cert, nonce, proto_min, proto_max
PAIR_OFFER = "pair-offer"       # bridge: bridge_name, bridge_id, cert, nonce, proto
PAIR_ATTEST = "pair-attest"     # unit:   attest (hex DER ECDSA over the transcript)
PAIR_PROVE = "pair-prove"       # bridge: proof (64 hex) -- only once a code is armed
PAIR_ACCEPT = "pair-accept"     # unit:   proof (64 hex) -- only after the bridge's verified
PAIR_DONE = "pair-done"         # bridge: unit_name, adopted_at
PAIR_REFUSED = "pair-refused"   # either: reason, optional retry_after_s
PAIR_STATUS = "pair-status"     # unit:   device_id, nonce, sig
PAIR_STATE = "pair-state"       # bridge: state, nonce, sig
MAX_PAIR_MESSAGE = 8192
