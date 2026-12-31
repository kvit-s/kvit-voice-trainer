"""The trainer's record of the Shows it has paired with.

The trainer pairs with a Show exactly as the voice server adopts a unit
(`docs/show-customer-setup.md`, "Pairing the trainer with a Show"): it runs the
voice server's own pairing listener, `pairing.py`, unchanged, with the code a
Show shows typed into the trainer. That listener keeps its state through the
store interface of the voice server's `adoption.py`, and this module provides
the same interface for the trainer, with the same rules where they carry the
security argument and without what only a voice server needs (releasing units,
tombstones, the house's unit sections, the administration socket):

- nothing is recorded about a Show until it has proved, with `pair-attest`,
  that it holds the key of the certificate it sent (`pairing.py` calls
  `note_pending` only then);
- a typed code is held in memory only, for ten minutes, and dropped the moment
  its exchange ends;
- wrong codes move the same waiting ladder as the voice server's, persisted with
  the pending entry so that restarting the trainer does not reset it;
- the record of a paired Show is written and fsync'ed before `pair-done` goes
  out (`complete`), so a power cut never leaves a Show pinned to a trainer that
  has no record of it.

`pairing.py` imports this module as `.adoption`, which is why it has that name
in this package; the voice server's own `adoption.py` is a different file.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import identity as ident
from . import protocol as p

_LOGGER = logging.getLogger(__name__)

STATE_VERSION = 1
STATE_ADOPTED = "adopted"

# The voice server's ladder (its adoption.py, BRIDGE_LADDER): the first three
# wrong codes cost nothing, then the waits grow to an hour.
LADDER = (0.0, 0.0, 0.0, 5.0, 30.0, 300.0, 1800.0, 3600.0)
ITERATIONS = 8000
MAX_PENDING = 8
PENDING_TTL_S = 3600.0
CODE_TTL_S = 600.0

ACCEPTED = "accepted"
WRONG_CODE = "wrong_code"
RATE_LIMITED = "rate_limited"
UNKNOWN_DEVICE = "unknown_device"
NAME_IN_USE = "name_in_use"
NO_UNIT_SECTION = "no_unit_section"
NO_ANSWER = "no_answer"


class StoreError(Exception):
    """The record on disk is not usable, and the message says how."""


@dataclass(frozen=True)
class CodeResult:
    """What submitting a code came to."""

    outcome: str
    seconds: float = 0.0
    name: str = ""

    @property
    def adopted(self) -> bool:
        return self.outcome in (ACCEPTED, NO_UNIT_SECTION)

    def describe(self) -> str:
        if self.adopted:
            return f"Paired with {self.name}."
        if self.outcome == WRONG_CODE:
            return "Incorrect code. Check the code on the Echo Show."
        if self.outcome == RATE_LIMITED:
            return (f"Too many attempts. Try again in {self.seconds:.0f} "
                    + ("second." if f"{self.seconds:.0f}" == "1" else "seconds."))
        if self.outcome == UNKNOWN_DEVICE:
            return "The Echo Show stopped waiting. Open Settings → Trainer on it again."
        return "The Echo Show didn't finish pairing. Try again."


@dataclass
class PairedShow:
    """One Show this trainer has paired with."""

    device_id: str
    name: str
    cert: str
    fingerprint: str
    cn: str
    state: str = STATE_ADOPTED
    adopted_at: str = ""
    last_seen: str = ""
    protocol: int = p.PROTOCOL_VERSION_MAX

    def as_state(self) -> dict:
        return {"device_id": self.device_id, "name": self.name, "cert": self.cert,
                "fingerprint": self.fingerprint, "cn": self.cn, "state": self.state,
                "adopted_at": self.adopted_at, "last_seen": self.last_seen,
                "protocol": self.protocol}

    @classmethod
    def from_state(cls, raw: dict) -> PairedShow:
        return cls(device_id=str(raw["device_id"]), name=str(raw["name"]),
                   cert=str(raw["cert"]), fingerprint=str(raw["fingerprint"]),
                   cn=str(raw.get("cn", "")), state=str(raw.get("state", STATE_ADOPTED)),
                   adopted_at=str(raw.get("adopted_at", "")),
                   last_seen=str(raw.get("last_seen", "")),
                   protocol=int(raw.get("protocol", p.PROTOCOL_VERSION_MAX)))


@dataclass
class PendingShow:
    """One Show waiting for somebody to type its code."""

    fingerprint: str
    device_id: str
    cert: str
    attested: bool = False
    first_seen: str = ""
    last_seen: str = ""
    peer: str = ""
    proto_min: int = p.PROTOCOL_VERSION_MIN
    proto_max: int = p.PROTOCOL_VERSION_MAX
    wrong_codes: int = 0
    next_attempt_at: str | None = None

    def as_state(self) -> dict:
        return {key: getattr(self, key) for key in (
            "fingerprint", "device_id", "cert", "attested", "first_seen", "last_seen",
            "peer", "proto_min", "proto_max", "wrong_codes", "next_attempt_at")}

    @classmethod
    def from_state(cls, raw: dict) -> PendingShow:
        return cls(fingerprint=str(raw["fingerprint"]), device_id=str(raw["device_id"]),
                   cert=str(raw["cert"]), attested=bool(raw.get("attested")),
                   first_seen=str(raw.get("first_seen", "")),
                   last_seen=str(raw.get("last_seen", "")), peer=str(raw.get("peer", "")),
                   proto_min=int(raw.get("proto_min", p.PROTOCOL_VERSION_MIN)),
                   proto_max=int(raw.get("proto_max", p.PROTOCOL_VERSION_MAX)),
                   wrong_codes=int(raw.get("wrong_codes", 0)),
                   next_attempt_at=raw.get("next_attempt_at"))


@dataclass
class Armed:
    """A typed code, held in memory only, waiting for its Show."""

    fingerprint: str
    device_id: str
    code: str
    unit_name: str
    expires_at: float
    answered: asyncio.Future = field(repr=False, default=None)  # type: ignore[assignment]


class AdoptionStore:
    """The interface `pairing.py` reads and writes, kept in one JSON file."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self.iterations = ITERATIONS
        self._units: dict[str, PairedShow] = {}
        self._pending: dict[str, PendingShow] = {}
        self._armed: dict[str, Armed] = {}
        self._waiters: list[asyncio.Future] = []
        self._load()
        # A previous run may still have attempt limits for a Show. Wait for
        # it to connect again before asking the person for its code.
        self._previous = set(self._pending)

    # -- the file -------------------------------------------------------------

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text())
            self._units = {u["fingerprint"]: PairedShow.from_state(u)
                           for u in raw.get("paired", [])}
            self._pending = {e["fingerprint"]: PendingShow.from_state(e)
                             for e in raw.get("pending", [])}
        except (OSError, ValueError, KeyError) as unreadable:
            raise StoreError(f"{self._path} is not a record this trainer can read: "
                             f"{unreadable}") from unreadable

    def _save(self) -> None:
        """The whole record, replaced in one step and fsync'ed."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"version": STATE_VERSION,
                           "paired": [u.as_state() for u in self._units.values()],
                           "pending": [e.as_state() for e in self._pending.values()]},
                          indent=1) + "\n"
        partial = self._path.with_name(self._path.name + ".partial")
        with open(partial, "w") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(partial, self._path)
        ident.fsync_directory(self._path.parent)

    # -- what pairing.py reads ------------------------------------------------

    def adopted(self) -> list[PairedShow]:
        return list(self._units.values())

    def tombstones(self) -> list[PairedShow]:
        return []

    def by_fingerprint(self, fingerprint: str) -> PairedShow | None:
        return self._units.get(fingerprint)

    def pending(self) -> list[PendingShow]:
        self.sweep()
        return [entry for fp, entry in self._pending.items() if fp not in self._previous]

    def note_pending(self, fingerprint: str, device_id: str, cert_pem: str,
                     peer: str, proto_min: int, proto_max: int) -> PendingShow | None:
        """A Show that has attested and waits for its code; None when no slot may be given."""
        self.sweep()
        self._previous.discard(fingerprint)
        existing = self._pending.get(fingerprint)
        if existing is not None:
            existing.last_seen = _now()
            existing.peer, existing.cert = peer, cert_pem
            existing.proto_min, existing.proto_max = proto_min, proto_max
            self._save()
            return existing
        if len(self._pending) >= MAX_PENDING:
            # A cache, not a queue: the oldest entry nobody has typed a code
            # for gives up its slot, and one somebody is typing for never does.
            free = [e for e in self._pending.values() if e.fingerprint not in self._armed]
            if not free:
                _LOGGER.warning("every pending slot has a code typed for it; refusing "
                                "another Show rather than spoiling one of those")
                return None
            del self._pending[min(free, key=lambda e: e.first_seen).fingerprint]
        now = _now()
        entry = PendingShow(fingerprint=fingerprint, device_id=device_id, cert=cert_pem,
                            first_seen=now, last_seen=now, peer=peer,
                            proto_min=proto_min, proto_max=proto_max)
        self._pending[fingerprint] = entry
        self._save()
        _LOGGER.info("Show %s is waiting to be paired, from %s", device_id, peer)
        return entry

    def mark_attested(self, fingerprint: str) -> None:
        entry = self._pending.get(fingerprint)
        if entry is not None and not entry.attested:
            entry.attested = True
            self._save()

    def sweep(self) -> None:
        cutoff = time.time() - PENDING_TTL_S
        stale = [f for f, e in self._pending.items() if _epoch(e.last_seen) < cutoff]
        for fingerprint in stale:
            del self._pending[fingerprint]
        if stale:
            self._save()

    # -- a typed code ---------------------------------------------------------

    async def submit_code(self, device_id: str, code: str, unit_name: str) -> CodeResult:
        """Arm a typed code and wait for the exchange it belongs to."""
        from .pairing import valid_code  # imported here: pairing reads this module

        if not valid_code(code):
            return CodeResult(WRONG_CODE)
        matches = [e for e in self._pending.values() if e.device_id == device_id]
        if len(matches) != 1 or not matches[0].attested:
            # None, or two claiming one identifier: picking one would hand the
            # trainer's proof to whichever the code was not meant for.
            return CodeResult(UNKNOWN_DEVICE)
        entry = matches[0]
        waiting = self.wait_seconds(entry.fingerprint)
        if waiting > 0:
            return CodeResult(RATE_LIMITED, seconds=waiting)
        loop = asyncio.get_running_loop()
        answered: asyncio.Future = loop.create_future()
        armed = Armed(fingerprint=entry.fingerprint, device_id=entry.device_id, code=code,
                      unit_name=unit_name, expires_at=loop.time() + CODE_TTL_S,
                      answered=answered)
        self._armed[entry.fingerprint] = armed
        self._wake_waiters()
        try:
            return await asyncio.wait_for(answered, CODE_TTL_S)
        except TimeoutError:
            return CodeResult(NO_ANSWER, name=unit_name)
        finally:
            if self._armed.get(entry.fingerprint) is armed:
                del self._armed[entry.fingerprint]

    def armed_for(self, fingerprint: str) -> Armed | None:
        armed = self._armed.get(fingerprint)
        if armed is None:
            return None
        if armed.expires_at <= asyncio.get_running_loop().time():
            del self._armed[fingerprint]
            _finish(armed, CodeResult(NO_ANSWER, name=armed.unit_name))
            return None
        return armed

    async def wait_armed(self, fingerprint: str, timeout: float) -> Armed | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            armed = self.armed_for(fingerprint)
            if armed is not None:
                return armed
            left = deadline - loop.time()
            if left <= 0:
                return None
            waiter: asyncio.Future = loop.create_future()
            self._waiters.append(waiter)
            try:
                await asyncio.wait_for(waiter, left)
            except TimeoutError:
                return None
            finally:
                if waiter in self._waiters:
                    self._waiters.remove(waiter)

    def _wake_waiters(self) -> None:
        for waiter in list(self._waiters):
            if not waiter.done():
                waiter.set_result(None)

    def answer(self, fingerprint: str, result: CodeResult) -> None:
        armed = self._armed.pop(fingerprint, None)
        if armed is not None:
            _finish(armed, result)

    def complete(self, fingerprint: str, unit_name: str) -> PairedShow:
        """Write the pairing record, fsync'ed, before pair-done goes out."""
        entry = self._pending.get(fingerprint)
        if entry is None:
            raise StoreError(f"nothing is pending under {fingerprint}")
        certificate = ident.check_unit_certificate(entry.cert, entry.device_id)
        now = _now()
        unit = PairedShow(device_id=entry.device_id, name=unit_name, cert=entry.cert,
                          fingerprint=fingerprint, cn=ident.common_name(certificate),
                          adopted_at=now, last_seen=now,
                          protocol=min(entry.proto_max, p.PROTOCOL_VERSION_MAX))
        self._units[fingerprint] = unit
        del self._pending[fingerprint]
        self._save()
        _LOGGER.info("paired with %s as %s (%s)", entry.device_id, unit_name, fingerprint)
        return unit

    def result_for(self, unit: PairedShow) -> CodeResult:
        return CodeResult(ACCEPTED, name=unit.name)

    # -- the wrong-code ladder ------------------------------------------------

    def wait_seconds(self, fingerprint: str) -> float:
        entry = self._pending.get(fingerprint)
        if entry is None or not entry.next_attempt_at:
            return 0.0
        return max(0.0, _epoch(entry.next_attempt_at) - time.time())

    def note_wrong_code(self, fingerprint: str) -> float:
        entry = self._pending.get(fingerprint)
        if entry is None:
            return 0.0
        entry.wrong_codes += 1
        delay = LADDER[min(entry.wrong_codes, len(LADDER)) - 1]
        entry.next_attempt_at = _stamp(time.time() + delay) if delay else None
        self._save()
        return delay


def _finish(armed: Armed, result: CodeResult) -> None:
    if armed.answered is not None and not armed.answered.done():
        armed.answered.set_result(result)


def _now() -> str:
    return _stamp(time.time())


def _stamp(epoch: float) -> str:
    return datetime.datetime.fromtimestamp(
        epoch, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch(stamp: str | None) -> float:
    if not stamp:
        return 0.0
    try:
        return datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.UTC).timestamp()
    except ValueError:
        return 0.0
