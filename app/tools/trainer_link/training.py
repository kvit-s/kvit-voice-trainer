"""Training a recogniser for one paired Show, and the result the Show fetches.

When a Show's names arrive (`shows.py`), the trainer runs the training script
on them (`tools/adapt_show.py`, or the Windows trainer's command, which runs
the same script with its own Python, voices and Whistle). That script reads
the names with `--from-snapshot`, synthesises and embeds the training sets,
trains the selector, exports it, and writes the settings block for the Show's
room. What the Show loads from it is three files of `work/model` and that
block:

- `selector.onnx`, the trained network;
- `labels.tsv`, its value lists;
- `keywords.txt`, the phrases Whistle is steered towards;
- `settings.conf`'s `alone_devices`, `alone_lists`, `alone_media_player` and
  `alone_weather`.

The result is described in `result.json` beside the names, with each file's
size and SHA-256 and a version computed from all four, so a trainer started
again still serves it and a Show can say which version it already holds.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

_LOGGER = logging.getLogger(__name__)

FILES = ("selector.onnx", "labels.tsv", "keywords.txt")
# The steps adapt_show.py announces with "=== <step>" on a run without --test:
# reading Home Assistant, four sets synthesised and four embedded, training,
# exporting.
STEPS = 11
STARTED = re.compile(r"^=== (?P<step>.+?)(?P<ended>: \d+ s)?$")

IDLE, TRAINING, READY, FAILED = "idle", "training", "ready", "failed"


class Training:
    """One Show's training, in that Show's folder: names.json in, result.json out."""

    def __init__(self, folder: Path, command: list[str], options: list[str]) -> None:
        self.folder = Path(folder)
        self.command = list(command)
        self.options = list(options)
        self.state = IDLE
        self.step = ""
        self.done = 0
        self.reason = ""
        self.result: dict | None = None
        kept = self.folder / "result.json"
        if kept.exists():
            try:
                self.result = json.loads(kept.read_text())
                self.state = READY
            except ValueError:
                self.result = None

    def status(self) -> dict:
        """What a Show asking for its result is told while there is none to send."""
        status = {"type": "status", "state": self.state}
        if self.state == TRAINING:
            status.update(step=self.step, done=self.done, steps=STEPS)
        elif self.state == FAILED:
            status["reason"] = self.reason
        elif self.result is not None:
            status["version"] = self.result["version"]
        return status

    async def run(self, room: str) -> bool:
        """Train on the names in this folder for `room`; True once a result is kept.

        Whatever goes wrong ends as a failure the Show is told about, rather
        than as a training that never finishes.
        """
        self._process = None
        try:
            return await self._run(room)
        except asyncio.CancelledError:
            await self._stop()
            self._failed("Training stopped.")
            raise
        except Exception as error:
            _LOGGER.exception("training: stopped by an error")
            await self._stop()
            return self._failed(f"the trainer stopped: {error!r}")

    async def _stop(self) -> None:
        """Stop the training script and its children, including the speech workers."""
        process = self._process
        if process is None or process.returncode is not None:
            return
        try:
            if os.name == "nt":
                kill = await asyncio.create_subprocess_exec(
                    str(Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"),
                    "/PID", str(process.pid), "/T", "/F",
                    creationflags=subprocess.CREATE_NO_WINDOW)
                if await kill.wait() and process.returncode is None:
                    process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await process.wait()

    async def _run(self, room: str) -> bool:
        work = self.folder / "work"
        self.state, self.step, self.done, self.reason = TRAINING, "starting", 0, ""
        if not room:
            return self._failed("the Show has no room; choose one when signing in to"
                                " Home Assistant on it")
        # A cancelled export must never be offered under the previous version.
        (self.folder / "result.json").unlink(missing_ok=True)
        self.result = None
        command = [*self.command, "--from-snapshot", str(self.folder / "names.json"),
                   "--room", room, "--work", str(work), "--fresh", *self.options]
        _LOGGER.info("training: %s", " ".join(command))
        started = time.monotonic()
        try:
            flags = ({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt"
                     else {"start_new_session": True})
            process = await asyncio.create_subprocess_exec(
                *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT, **flags)
        except OSError as error:
            return self._failed(f"the training could not start: {error}")
        self._process = process
        last: list[str] = []
        assert process.stdout is not None
        while True:
            raw = await process.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").rstrip()
            echo(line)
            last = (last + [line])[-5:]
            moved = STARTED.match(line)
            if moved and not moved.group("ended"):
                self.step = moved.group("step")
                self.done += 1
        code = await process.wait()
        if code != 0:
            return self._failed(f"the training stopped (exit {code}): " + " / ".join(last))
        try:
            self.result = describe(work, self.folder / "result.json")
        except OSError as error:
            return self._failed(f"the training left no result: {error}")
        self.state = READY
        _LOGGER.info("training: done in %.1f min, version %s",
                     (time.monotonic() - started) / 60, self.result["version"])
        return True

    def _failed(self, reason: str) -> bool:
        self.state, self.reason = FAILED, reason
        _LOGGER.error("training: %s", reason)
        return False

    def payload(self) -> list[Path]:
        """The result's files, in the order their bytes are sent."""
        assert self.result is not None
        return [self.folder / "work" / "model" / item["name"] for item in self.result["files"]]


def echo(line: str) -> None:
    """Print a line of the training's output on a console that may not hold every character.

    A Windows console writes in its own code page, which has no ✅, and PyTorch's
    exporter prints one.
    """
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "ascii"
        print(line.encode(encoding, errors="replace").decode(encoding), flush=True)


def describe(work: Path, into: Path) -> dict:
    """Describe what a training in `work` made, keep the description in `into`."""
    files = []
    for name in FILES:
        data = (work / "model" / name).read_bytes()
        files.append({"name": name, "bytes": len(data),
                      "sha256": hashlib.sha256(data).hexdigest()})
    settings = (work / "settings.conf").read_text()
    whole = hashlib.sha256(json.dumps([files, settings]).encode()).hexdigest()
    result = {"version": whole[:16], "files": files, "settings": settings,
              "made_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    partial = into.with_name(into.name + ".partial")
    partial.write_text(json.dumps(result, indent=1))
    os.replace(partial, into)
    return result
