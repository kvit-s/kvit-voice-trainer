"""A problem report: one text file about a paired Show that somebody can send for help.

Nothing is collected until somebody clicks "Save problem report…" in the trainer
(or runs it with `--problem-report FILE`). Then each paired Show that asks how its
training stands is told that a report is wanted (`"report": true` beside the
status), and sends one on a connection of its own (`shows.py`). A Show asks every
five minutes, or as soon as its Trainer page is opened.

The Show leaves out its tokens and passwords, and has no recordings to send
(`show/app/src/com/echoha/show/ProblemReport.java`). This adds what the trainer
knows: its version, the computer's system, how training stands, and its own log
since it was opened. The file is written where the person chose and stays there.
"""

from __future__ import annotations

import collections
import logging
import platform
import re
import time
from pathlib import Path

_LOGGER = logging.getLogger(__name__)

# A Show that never answers is off, or its app is from before reports.
WAIT_S = 6 * 60.0
MOST_PACKED = 4 << 20
MOST_UNPACKED = 32 << 20

ABOUT = """\
Kvit Voice Trainer problem report

This file can help find out what's wrong with an Echo Show. Read it before you
send it. It has the names of your devices, lists and rooms, commands the Echo
Show understood recently, and addresses on your home network. It has no
recordings, passwords or access tokens.
"""
ASK = "Open Settings → Trainer on the Echo Show."
NO_ANSWER = "Saved, but the Echo Show didn't answer. Check that it's on and up to date."

# This trainer's own lines since it was opened, for the report.
_kept: collections.deque[str] = collections.deque(maxlen=3000)


def note(line: str) -> None:
    _kept.append(f"{time.strftime('%m-%d %H:%M:%S')} {line}")


class Keeper(logging.Handler):
    """Keeps what the trainer logs, as well as wherever else it goes."""

    def emit(self, record: logging.LogRecord) -> None:
        note(f"{record.levelname}: {self.format(record)}")


def readable(packed_text: bytes) -> str:
    """A Show's text without the control characters a terminal or an editor would act on."""
    text = packed_text.decode("utf-8", errors="replace")
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", text)


class Reports:
    """Whether a report is wanted, from which Shows, and the file it goes in."""

    def __init__(self, revision: str = "") -> None:
        self._revision = revision
        self._path: Path | None = None
        self._waiting: dict[str, str] = {}
        self._came: dict[str, tuple[str, str]] = {}
        self._until = 0.0
        self._training: dict = {}
        self.line, self.role = "", "muted"

    @property
    def open(self) -> bool:
        """Whether Shows are still being waited for."""
        return self._path is not None

    def start(self, path: Path, shows: list, trainings: dict) -> None:
        """Write the trainer's part now, and wait for each paired Show's. Raises OSError."""
        self._path, self._came = Path(path), {}
        self._waiting = {show.device_id: show.name for show in shows}
        self._training = trainings
        self._until = time.monotonic() + WAIT_S
        try:
            self._write()
        except OSError:
            self._path = None
            raise
        self._say("Waiting for the Echo Show. " + ASK)

    def cancel(self) -> None:
        """Stop waiting. The file keeps what is in it."""
        self._path = None
        self._say("")

    def wanted(self, device_id: str) -> bool:
        return self.open and device_id in self._waiting

    def came(self, device_id: str, text: bytes) -> None:
        """A Show's part has arrived."""
        self._came[device_id] = (self._waiting.pop(device_id), readable(text))
        self._save()

    def tick(self) -> None:
        """Give up on the Shows that haven't answered in time."""
        if self.open and time.monotonic() > self._until:
            self._until = float("inf")
            answered = bool(self._came)
            self._save(over=True)
            if self.role != "error":
                self._say("Saved. Another Echo Show didn't answer." if answered else NO_ANSWER,
                          "muted" if answered else "error")

    def _save(self, over: bool = False) -> None:
        try:
            self._write()
        except OSError as error:
            _LOGGER.warning("the problem report could not be written: %s", error)
            self._path = None
            self._say("Couldn't save the report. Select another folder.", "error")
            return
        if self._waiting and not over:
            self._say("Saved. Waiting for another Echo Show. " + ASK)
            return
        name, self._path = self._path.name, None
        self._say(f"Saved as {name}. Read it before you send it.", "accent")

    def _say(self, line: str, role: str = "muted") -> None:
        self.line, self.role = line, role
        if line:
            _LOGGER.info("problem report: %s", line)

    def _write(self) -> None:
        assert self._path is not None
        parts = [ABOUT, "Made: " + time.strftime("%Y-%m-%d %H:%M:%S %z")]
        for name, text in self._came.values():
            parts.append(f"\n######## Echo Show {name}\n\n{text}")
        for name in self._waiting.values():
            parts.append(f"\n######## Echo Show {name}\n\nNo answer.")
        parts.append("\n######## Trainer\n")
        parts.append(f"Trainer: {self._revision or 'unknown'}\n"
                     f"System: {platform.platform()} on {platform.machine()}, "
                     f"Python {platform.python_version()}")
        for device_id, job in self._training.items():
            parts.append(f"Training for {device_id}: {job.state} {job.step} {job.reason} "
                         f"{job.details}".rstrip())
        parts.append("\n== Log ==\n" + "\n".join(_kept))
        # The person's own folder name is in most paths a training prints.
        text = "\n".join(parts).replace(str(Path.home()), "~") + "\n"
        self._path.write_text(text, encoding="utf-8")
