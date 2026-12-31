"""New versions of the Show's app, handed to a paired Show over its connection.

A Show reads the version list on the Kvit blog once a day and downloads a newer
version itself. A Show that can't reach the internet gets the same list and the
same files from here instead: from the blog, when this computer can reach it, or
from an update file somebody opens. The list says what is in a version:

    {"app": {"version": 524156, "sha256": "...", "size": 28447778,
             "parts": [{"file": "echo-show-524156.apk.1", "sha256": "...",
                        "size": 20971520}, ...],
             "groups": {"everyone": "2027-01-06"}},
     "units": {"K7M4-2QXD": {"version": ..., ...}}}

An update file is a ZIP of that list, as `latest.json`, and the files it names.
`latest.json` itself opens too, when those files are beside it.

Nothing is fetched until a paired Show asks. The Show decides what it takes: it
reads the list by its own rules, checks every file against it, and installs only
packages signed with the key it already has.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import importlib
import json
import logging
import os
import re
import shutil
import ssl
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

_LOGGER = logging.getLogger(__name__)

SITE = "https://blog.kvit.app/echo-show/latest.json"
LIST = "latest.json"
LONGEST_LIST = 64 * 1024
LARGEST_VERSION = 200 << 20
BLOCK = 1 << 16
TIMEOUT_S = 20.0
# How long a list that was read stands, and how soon after a failure to try again.
LIST_STANDS_S = 60 * 60.0
RETRY_S = 60.0
PLAIN_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
CHECKSUM = re.compile(r"[0-9a-f]{64}")
NEXT = "On the Echo Show, open Settings → Device options and tap Check for updates."


class Wrong(Exception):
    """An update that can't be used; the message says why."""


# English whatever the computer's language, like the rest of the window.
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")

DAMAGED = "This update file is damaged. Download it again."
NOT_ONE = "This file isn't an update for the Echo Show."


def entries(listed: dict) -> list[dict]:
    """The version for every Show, then those for single Shows."""
    return [listed["app"], *listed.get("units", {}).values()]


def parts(entry: dict) -> list[dict]:
    return entry.get("parts", [entry])


def newest(listed: dict) -> int:
    return max(entry["version"] for entry in entries(listed))


def read_list(data: bytes) -> dict:
    """The version list in `data`, with every field used here checked; raises Wrong."""
    if len(data) > LONGEST_LIST:
        _LOGGER.info("updates: the version list is longer than %d bytes", LONGEST_LIST)
        raise Wrong(DAMAGED)
    try:
        listed = json.loads(data.decode())
        for entry in entries(listed):
            if type(entry["version"]) is not int or entry["version"] <= 0:
                raise ValueError("a version isn't a number")
            total = 0
            for part in parts(entry):
                if not PLAIN_NAME.fullmatch(part["file"]) or part["file"] == LIST:
                    raise ValueError(f"unusable file name {part['file']!r}")
                if type(part["size"]) is not int or part["size"] <= 0:
                    raise ValueError("a size isn't a number")
                if not CHECKSUM.fullmatch(part["sha256"].lower()):
                    raise ValueError("a checksum isn't SHA-256")
                total += part["size"]
            if total > LARGEST_VERSION:
                raise ValueError("a version is too large")
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        _LOGGER.info("updates: the version list can't be read: %r", error)
        raise Wrong(DAMAGED) from error
    return listed


def copy_checked(source, part: dict, into: Path,
                 stopped: threading.Event | None = None) -> None:
    """Write `part` from the open file `source` into the folder, only if it matches the list."""
    partial = into / (part["file"] + ".partial")
    digest, got = hashlib.sha256(), 0
    try:
        with partial.open("wb") as handle:
            while block := source.read(BLOCK):
                if stopped is not None and stopped.is_set():
                    raise Wrong("The trainer was closed.")
                got += len(block)
                if got > part["size"]:
                    break
                digest.update(block)
                handle.write(block)
        if got != part["size"] or digest.hexdigest() != part["sha256"].lower():
            _LOGGER.info("updates: %s doesn't match the version list", part["file"])
            raise Wrong(DAMAGED)
        os.replace(partial, into / part["file"])
    finally:
        partial.unlink(missing_ok=True)


def holds(folder: Path, part: dict) -> bool:
    """Whether the folder has `part`, whole."""
    path = folder / part["file"]
    if not path.is_file() or path.stat().st_size != part["size"]:
        return False
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest() == part["sha256"].lower()


def tls_context(address: str) -> ssl.SSLContext | None:
    """The system's certificates, or the ones Python brings where it finds none (a Mac)."""
    if not address.startswith("https://"):
        return None
    context = ssl.create_default_context()
    if not context.cert_store_stats()["x509_ca"]:
        for name in ("certifi", "pip._vendor.certifi"):
            try:
                context.load_verify_locations(importlib.import_module(name).where())
                break
            except (ImportError, OSError):
                continue
    return context


def reach(address: str):
    """Open `address`. The blog's host refuses Python's own name for itself."""
    request = urllib.request.Request(address, headers={"User-Agent": "kvit-voice-trainer"})
    return urllib.request.urlopen(request, timeout=TIMEOUT_S, context=tls_context(address))


class Updates:
    """What this computer has for Shows, and how handing it over stands."""

    def __init__(self, folder: Path, site: str = SITE) -> None:
        self._folder = Path(folder)
        self._site = site
        self._listed: tuple[bytes, dict] | None = None
        self._tried = -LIST_STANDS_S
        self._opened: tuple[bytes, dict] | None = None
        self._offered: tuple[dict, Path] | None = None
        self._reading = asyncio.Lock()
        self._fetching: asyncio.Task | None = None
        self._stopped = threading.Event()
        shutil.rmtree(self._folder / "opened", ignore_errors=True)
        # For the window and the terminal: a line, and whether it is good or bad news.
        self.line, self.role = NEXT, "muted"
        self.sent = asyncio.Event()

    def _say(self, line: str, role: str = "muted") -> None:
        if line != self.line and role != "progress":
            _LOGGER.info("updates: %s", line)
        self.line, self.role = line, "muted" if role == "progress" else role

    # ---- an update file -------------------------------------------------------

    def open_file(self, path: Path) -> int:
        """Check an update file and keep a copy of it; the newest version in it. Raises Wrong."""
        path = Path(path)
        incoming, into = self._folder / "opening", self._folder / "opened"
        shutil.rmtree(incoming, ignore_errors=True)
        incoming.mkdir(parents=True)
        try:
            data = self._unpack(path, incoming)
            listed = read_list(data)
            whole = [entry["version"] for entry in entries(listed)
                     if all((incoming / part["file"]).is_file() for part in parts(entry))]
            if not whole:
                raise Wrong("Some update files are missing. Put them all in one folder.")
            self._opened = None
            shutil.rmtree(into, ignore_errors=True)
            os.replace(incoming, into)
        except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as error:
            _LOGGER.info("updates: %s can't be opened: %r", path, error)
            raise Wrong("Can't open this update file. Download it again.") from error
        finally:
            shutil.rmtree(incoming, ignore_errors=True)
        self._opened = (data, listed)
        self._say(f"Version {max(whole)} is ready. On the Echo Show, tap Check for updates.",
                  "accent")
        return max(whole)

    def _unpack(self, path: Path, into: Path) -> bytes:
        """The list in `path`; the files it names, checked, go into the folder."""
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as bundle:
                if LIST not in bundle.namelist():
                    raise Wrong(NOT_ONE)
                with bundle.open(LIST) as source:
                    data = source.read(LONGEST_LIST + 1)
                for part in self._named(read_list(data)):
                    if part["file"] in bundle.namelist():
                        with bundle.open(part["file"]) as source:
                            copy_checked(source, part, into)
            return data
        with path.open("rb") as source:
            data = source.read(LONGEST_LIST + 1)
        try:
            listed = read_list(data)
        except Wrong as error:
            raise Wrong(NOT_ONE) from error
        for part in self._named(listed):
            beside = path.with_name(part["file"])
            if beside.is_file():
                with beside.open("rb") as source:
                    copy_checked(source, part, into)
        return data

    @staticmethod
    def _named(listed: dict) -> list[dict]:
        """Every file the list names, once."""
        return list({part["file"]: part for entry in entries(listed)
                     for part in parts(entry)}.values())

    # ---- what a Show asks for -------------------------------------------------

    async def offer(self, have: int) -> tuple[str, bool]:
        """The list for a Show that has version `have`, and whether somebody opened it as a file.

        "" when there is none: the file's, else the blog's, read again after an hour.
        """
        if self._opened is not None:
            (data, listed), folder = self._opened, self._folder / "opened"
        else:
            async with self._reading:
                await self._read_site()
            if self._listed is None:
                return "", False
            (data, listed), folder = self._listed, self._folder / "site"
        self._offered = (listed, folder)
        general = listed["app"]
        if have >= newest(listed):
            self._say(f"Your Echo Show is up to date (version {have}).", "accent")
        elif self._opened is None and have < general["version"] and self._later(general):
            self._say(f"Version {general['version']} is available from {self._later(general)}.")
        elif have >= general["version"]:
            # What is newer is for single Shows, and this one knows whether it is one.
            self._say(f"Your Echo Show has version {have}.", "accent")
        return data.decode(), self._opened is not None

    @staticmethod
    def _later(entry: dict) -> str:
        """The day a version comes out for everybody, as "January 6", or "" when it is out."""
        groups = entry.get("groups")
        date = groups.get("everyone") if isinstance(groups, dict) else None
        today = datetime.date.today()
        if not isinstance(date, str) or date <= today.isoformat():
            return ""
        try:
            day = datetime.date.fromisoformat(date)
        except ValueError:
            return date
        return f"{MONTHS[day.month - 1]} {day.day}" + (f", {day.year}" if day.year > today.year + 1
                                                       else "")

    async def _read_site(self) -> None:
        stands = LIST_STANDS_S if self._listed else RETRY_S
        if time.monotonic() - self._tried < stands:
            return
        try:
            def fetch() -> bytes:
                with reach(self._site) as source:
                    return source.read(LONGEST_LIST + 1)
            data = await asyncio.to_thread(fetch)
            self._listed = (data, read_list(data))
        except (OSError, ValueError, Wrong) as error:
            _LOGGER.info("updates: %s could not be read: %s", self._site, error)
            if self._listed is None:
                self._say("Can't check for updates without internet. Open an update file instead.",
                          "error")
        self._tried = time.monotonic()

    async def files(self, names: object) -> list[Path] | None:
        """Where the files a Show asked for are; None while they are being fetched. Raises Wrong."""
        if self._offered is None:
            raise Wrong("nothing was offered")
        listed, folder = self._offered
        known = {part["file"]: part for part in self._named(listed)}
        if (not isinstance(names, list) or not names
                or any(not isinstance(name, str) or name not in known for name in names)):
            raise Wrong("the list names no such files")
        wanted = [known[name] for name in names]
        if self._fetching is not None:
            if not self._fetching.done():
                return None
            task, self._fetching = self._fetching, None
            if error := task.exception():
                self._say("Couldn't download the update. The trainer tries again soon.", "error")
                raise Wrong(str(error))
        missing = [part for part in wanted
                   if not await asyncio.to_thread(holds, folder, part)]
        if not missing:
            return [folder / name for name in names]
        if folder.name == "opened":
            self._say("This update isn't for your Echo Show. Open another file.", "error")
            raise Wrong("the update file doesn't have it")
        self._say("Downloading the update…")
        self._fetching = asyncio.create_task(
            asyncio.to_thread(self._fetch, missing, set(known), folder))
        return None

    def _fetch(self, missing: list[dict], known: set[str], folder: Path) -> None:
        """Download files from the blog, and delete those of versions it no longer lists."""
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.iterdir():
            if old.name not in known:
                old.unlink()
        for part in missing:
            with reach(urllib.parse.urljoin(self._site, part["file"])) as source:
                copy_checked(source, part, folder, self._stopped)

    def sending(self, done: int, total: int) -> None:
        self._say(f"Sending the update to your Echo Show… {100 * done // total}%", "progress")

    def ended(self, kept: bool) -> None:
        """The Show has the whole update and checked it, or the connection ended before that."""
        if kept:
            self._say("Update sent. To install it now, tap Install update on the Echo Show.",
                      "accent")
            self.sent.set()
        else:
            self._say("Couldn't send the update. The Echo Show tries again soon.", "error")

    async def close(self) -> None:
        """End a download that is under way."""
        self._stopped.set()
        if self._fetching is not None:
            self._fetching.cancel()
            await asyncio.gather(self._fetching, return_exceptions=True)
