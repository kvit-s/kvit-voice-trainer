#!/usr/bin/env python3
"""Adapt an Echo Show working alone to a Home Assistant, in one command.

Step 3 of `docs/echo-show-standalone-plan.md`. A Show working alone needs two
things that belong to its household: the settings that say which device and
list names it may act on and what each one is (`alone_devices` and the rest of
`satellite.conf`), and a recogniser trained on those names (the selector
network, its value lists and the keywords Whistle is steered towards). This
makes both from the household's Home Assistant and, given a Show, puts them on
it:

1. reads Home Assistant (`tools/show_settings.py`): the settings block for the
   Show's room and every name in the house;
2. shows the names, and waits for a yes, since a name a person never says is
   one more thing for the recogniser to mistake a command for;
3. synthesises the four training sets of `docs/template-selection.md`, "How it
   was run", with the household's names instead of this house's
   (`tools/template_synth.py --names`);
4. embeds them with Whistle's encoder (`tools/whistle_embed.py`);
5. trains the selector on them (`tools/template_select.py train --names`), and
   scores it on any `--test` sets given;
6. exports it for the Show (`tools/export_selector.py`) and writes the keyword
   list with the household's names in it;
7. with `--show`, copies the network, its value lists and the keywords into the
   Show's recogniser directory and the settings block into its
   `satellite.conf`, keeping a copy of what was there in `/data/local/tmp/`,
   and restarts the application.

Each step runs in the environment it needs, which are three on this PC: Piper
and Whistle's package (`--speech-python`), PyTorch with ONNX (`--torch-python`),
and the bridge's, for the `websockets` library (`--bridge-python`);
`docs/template-selection.md` says how they were made. `--python` runs every step
with one interpreter instead, which is how the Windows trainer built by
`tools/windows-trainer/build.sh` runs it. A step whose output is already in the
working directory is not run again, so a run that stopped part-way goes on from
where it stopped; `--fresh` starts again. Every step's time is printed and kept
in `timings.json`. `NEEDLE_TELEMETRY=0`, `CACTUS_TELEMETRY=0` and
`DO_NOT_TRACK=1` are set for every step, because Whistle's Python packages
otherwise send usage counts to their maker.

`--from-snapshot` reads Home Assistant from a file `tools/show_settings.py
--snapshot` wrote instead of over the network, so no token is needed; that is
how the trainer would get a household's names from its Show.

    tools/adapt_show.py --token-file ha-token \\
        --room office --room-only --work work/adapt-office --show 192.168.1.50

With no `--url`, Home Assistant is the address in `tools/household.json`, the
file that holds this house's own names and stays in this repository, or
`http://homeassistant.local:8123`, Home Assistant's usual address, without it.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path.home() / "selector-work"

# The four synthesised sets: name, count, seed and the options each was made
# with (docs/template-selection.md, "How it was run").
SETS = [("synth", 20000, 20261004, []),
        ("synth2", 4000, 20261005, []),
        ("synth3", 13320, 20261006, ["--list-only"]),
        ("synth4", 4000, 20261007, ["--list-only", "--outside"])]

APP_FILES = "/data/data/com.echoha.show/files"
RECOGNISER = APP_FILES + "/recogniser"
SETTINGS_KEYS = ("alone_devices", "alone_lists", "alone_media_player", "alone_weather")


def run(step: str, command: list, timings: dict, env: dict | None = None,
        capture: Path | None = None) -> None:
    """Run one step, print how long it took and keep it in *timings*."""
    print(f"\n=== {step}", flush=True)
    started = time.monotonic()
    environment = dict(os.environ, NEEDLE_TELEMETRY="0", CACTUS_TELEMETRY="0",
                       DO_NOT_TRACK="1", **(env or {}))
    if capture is None:
        result = subprocess.run([str(part) for part in command], cwd=REPO, env=environment)
    else:
        with capture.open("w") as out:
            result = subprocess.run([str(part) for part in command], cwd=REPO,
                                    env=environment, stdout=out)
    if result.returncode != 0:
        raise SystemExit(f"{step} failed (exit {result.returncode})")
    timings[step] = round(time.monotonic() - started, 1)
    print(f"=== {step}: {timings[step]:.0f} s", flush=True)


def household_home_assistant() -> str:
    """This house's Home Assistant from tools/household.json, or the usual address."""
    path = REPO / "tools" / "household.json"
    if path.exists():
        return json.loads(path.read_text()).get("home_assistant", "http://homeassistant.local:8123")
    return "http://homeassistant.local:8123"


def available_memory() -> int:
    """Bytes of memory free for new work now, or 0 where that cannot be read."""
    if sys.platform == "win32":
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                        ("total", ctypes.c_ulonglong), ("available", ctypes.c_ulonglong),
                        ("total_page", ctypes.c_ulonglong), ("available_page", ctypes.c_ulonglong),
                        ("total_virtual", ctypes.c_ulonglong),
                        ("available_virtual", ctypes.c_ulonglong),
                        ("available_extended", ctypes.c_ulonglong)]

        status = Status()
        status.length = ctypes.sizeof(Status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.available)
        return 0
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0


def workers(value: str) -> int:
    """The synthesis worker count: a number, or "auto" for what this machine can hold.

    Each worker holds about 1.75 GB (docs/template-selection.md, "What training
    costs"), so "auto" takes one per 2 GB of the memory free now, and leaves one
    processor thread for whoever is using the machine.
    """
    if value != "auto":
        return int(value)
    memory = available_memory()
    by_memory = int(memory / 2e9) if memory else 4
    return max(1, min((os.cpu_count() or 2) - 1, by_memory))


def keywords(names: dict) -> list[str]:
    """Whistle's keyword list with the household's names in place of this house's.

    The general phrases are `TEMPLATE_KEYWORDS` in `server/stt/bench_stt.py`,
    read without importing that module; the device names and list phrases in it
    are this house's and are replaced by the names file's.
    """
    extracted = REPO / "tools" / "template_keywords.json"
    phrases: list[str] = []
    if extracted.exists():
        # The Windows trainer carries the list on its own rather than the
        # benchmark it lives in (tools/windows-trainer/build.sh writes it).
        phrases = list(json.loads(extracted.read_text()))
    else:
        tree = ast.parse((REPO / "server" / "stt" / "bench_stt.py").read_text())
        for node in tree.body:
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and getattr(node.targets[0], "id", "") == "TEMPLATE_KEYWORDS"):
                phrases = list(ast.literal_eval(node.value))
    sys.path.insert(0, str(REPO / "tools"))
    from template_labels import DEVICES, LISTS
    house = set(DEVICES)
    general = [phrase for phrase in phrases if phrase not in house
               and not any(re.search(rf"\b{re.escape(name)} list\b", phrase, re.I)
                           for name in LISTS)]
    lists = [f"{name} list" for name in names.get("lists", [])]
    return list(dict.fromkeys(general + names.get("devices", []) + lists))


def replace_settings(conf: str, block: str) -> str:
    """*conf* with the four alone_* settings taken from *block*.

    A setting written over several lines with a trailing backslash is replaced
    whole; one that was not there is added at the end.
    """
    def entries(text: str) -> list[tuple[str, str]]:
        out, lines = [], text.splitlines(keepends=True)
        i = 0
        while i < len(lines):
            line = lines[i]
            key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
            chunk = line
            while chunk.rstrip("\n").endswith("\\") and i + 1 < len(lines):
                i += 1
                chunk += lines[i]
            out.append((key, chunk))
            i += 1
        return out

    wanted = {key: chunk for key, chunk in entries(block) if key in SETTINGS_KEYS}
    done, out = set(), []
    for key, chunk in entries(conf):
        if key in wanted:
            if key not in done:
                out.append(wanted[key] if wanted[key].endswith("\n") else wanted[key] + "\n")
                done.add(key)
            continue
        out.append(chunk)
    text = "".join(out)
    for key in SETTINGS_KEYS:
        if key in wanted and key not in done:
            text += ("" if text.endswith("\n") else "\n") + wanted[key]
    return text


def adb(show: str, *command: str, check: bool = True) -> str:
    result = subprocess.run(["adb", "-s", show, *command], capture_output=True, text=True)
    if check and result.returncode != 0:
        raise SystemExit(f"adb {' '.join(command)} failed: {result.stderr.strip()}")
    return result.stdout


def send(show: str, model: Path, block: str, restart: bool, timings: dict) -> None:
    """Put the network, its value lists, the keywords and the settings on the Show."""
    print(f"\n=== sending to {show}", flush=True)
    started = time.monotonic()
    if ":" not in show:
        show += ":5555"
    subprocess.run(["adb", "connect", show], capture_output=True)
    owner = adb(show, "shell", f"ls -ldn {APP_FILES}").split()
    uid = f"{owner[2]}:{owner[3]}"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = f"/data/local/tmp/adapt-backup-{stamp}"
    adb(show, "shell", f"mkdir -p {backup} && cp {RECOGNISER}/selector.onnx "
                       f"{RECOGNISER}/labels.tsv {RECOGNISER}/keywords.txt "
                       f"{APP_FILES}/satellite.conf {backup}/")
    print(f"what was there is kept in {backup} on the Show")
    staging = f"/data/local/tmp/adapt-{stamp}"
    adb(show, "shell", f"mkdir -p {staging}")
    for name in ("selector.onnx", "labels.tsv", "keywords.txt"):
        adb(show, "push", str(model / name), f"{staging}/{name}")
    conf = adb(show, "shell", f"cat {APP_FILES}/satellite.conf")
    updated = model.parent / "satellite.conf"
    updated.write_text(replace_settings(conf, block))
    adb(show, "push", str(updated), f"{staging}/satellite.conf")
    # cat into the existing files keeps their owner and their SELinux label;
    # a copied file would be root's and unreadable to the application.
    adb(show, "shell", " && ".join(
        [f"cat {staging}/{name} > {RECOGNISER}/{name}"
         for name in ("selector.onnx", "labels.tsv", "keywords.txt")]
        + [f"cat {staging}/satellite.conf > {APP_FILES}/satellite.conf",
           f"chown {uid} {RECOGNISER}/* {APP_FILES}/satellite.conf",
           f"rm -r {staging}"]))
    if restart:
        adb(show, "shell", "am force-stop com.echoha.show; "
                           "am startservice -n com.echoha.show/.android.SatelliteService")
        print("restarted the application")
    timings["send"] = round(time.monotonic() - started, 1)
    print(f"=== sending: {timings['send']:.0f} s", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default=household_home_assistant())
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--from-snapshot", type=Path,
                        help="read Home Assistant from this file show_settings.py "
                             "--snapshot wrote, instead of over the network")
    parser.add_argument("--room", required=True, help="the Show's room, by area id or name")
    parser.add_argument("--room-only", action="store_true",
                        help="the Show switches its own room's devices and nothing else")
    parser.add_argument("--allow", action="append", default=[])
    parser.add_argument("--leave-out", action="append", default=[])
    parser.add_argument("--work", type=Path, default=None,
                        help="where everything is made; ~/selector-work/adapt-<room> by default")
    parser.add_argument("--voices", type=Path, default=WORK / "voices")
    parser.add_argument("--speech-python", type=Path, default=WORK / "env-speech/bin/python")
    parser.add_argument("--torch-python", type=Path, default=WORK / "env-torch/bin/python")
    parser.add_argument("--bridge-python", type=Path,
                        default=REPO / "server/bridge/.venv/bin/python")
    parser.add_argument("--python", type=Path,
                        help="run every step with this interpreter instead of the three above")
    parser.add_argument("--workers", type=workers, default=10,
                        help='synthesis workers, each holding about 1.75 GB, or "auto"')
    parser.add_argument("--scale", type=float, default=1.0,
                        help="make every synthesised set this much bigger or smaller")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--cpu", action="store_true",
                        help="train on the processor even with a graphics card")
    parser.add_argument("--test", action="append", default=[],
                        help="embeddings.npz:templates.jsonl to score the selector on")
    parser.add_argument("--fallback", action="append", default=[],
                        help="a bench_stt.py result for a --test set, whose transcripts "
                             "fill what the selector leaves to Whistle, as on the Show")
    parser.add_argument("--yes", action="store_true", help="do not wait to be shown the names")
    parser.add_argument("--fresh", action="store_true", help="make every step again")
    parser.add_argument("--show", help="the Show to send it to, by its debugging address")
    parser.add_argument("--no-restart", action="store_true")
    arguments = parser.parse_args()
    if not arguments.token_file and not arguments.from_snapshot:
        parser.error("give --token-file to read Home Assistant, or --from-snapshot")
    # Every step runs in the repository, so a path given relative to where this
    # was started has to be made absolute first.
    for key in ("token_file", "from_snapshot", "work", "voices"):
        if getattr(arguments, key) is not None:
            setattr(arguments, key, getattr(arguments, key).expanduser().resolve())
    if arguments.python:
        arguments.speech_python = arguments.torch_python = arguments.python
        arguments.bridge_python = arguments.python
    print(f"synthesis workers: {arguments.workers}", flush=True)

    work = (arguments.work or WORK / f"adapt-{arguments.room.lower().replace(' ', '-')}").expanduser()
    work.mkdir(parents=True, exist_ok=True)
    timings: dict[str, float] = {}
    started = time.monotonic()

    def needed(path: Path) -> bool:
        return arguments.fresh or not path.exists()

    # 1. Home Assistant
    names_file, block_file = work / "names.json", work / "settings.conf"
    if needed(names_file) or needed(block_file):
        command = [arguments.bridge_python, "tools/show_settings.py", "--room", arguments.room,
                   "--names", names_file]
        if arguments.from_snapshot:
            command += ["--from-snapshot", arguments.from_snapshot]
        else:
            command += ["--url", arguments.url, "--token-file", arguments.token_file,
                        "--snapshot", work / "home-assistant.json"]
        command += ["--room-only"] if arguments.room_only else []
        for entity in arguments.allow:
            command += ["--allow", entity]
        for entity in arguments.leave_out:
            command += ["--leave-out", entity]
        run("reading Home Assistant", command, timings, capture=block_file)
    names = json.loads(names_file.read_text())
    block = block_file.read_text()

    # 2. The names, for somebody to look at
    print(f"\n{len(names['devices'])} device names: " + ", ".join(names["devices"]))
    print(f"\n{len(names['lists'])} list names: " + ", ".join(names["lists"]))
    print(f"\n{len(names['items'])} items on the lists, and {len(names['rooms'])} rooms")
    print(f"\nthe settings block is in {block_file}")
    if not arguments.yes:
        answer = input("\nTrain a recogniser on these names? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("Nothing was trained. Change the names in Home Assistant -- an alias, or "
                  "what is exposed to its voice assistant -- and run this again.")
            return 1

    # 3 and 4. The synthesised sets, and Whistle's rows for each
    for name, count, seed, options in SETS:
        out = work / name
        if needed(out / "templates.jsonl"):
            run(f"synthesising {name}",
                [arguments.speech_python, "tools/template_synth.py", "--voices", arguments.voices,
                 "--out", out, "--count", max(1, round(count * arguments.scale)),
                 "--seed", seed, "--workers", arguments.workers, "--names", names_file,
                 *options], timings)
        if needed(work / f"{name}.npz"):
            run(f"embedding {name}",
                [arguments.speech_python, "tools/whistle_embed.py", out, work / f"{name}.npz"],
                timings)

    # 5. The selector
    checkpoint = work / "choices" / f"selector-seed{arguments.seed}.pt"
    if needed(checkpoint):
        command = [arguments.torch_python, "tools/template_select.py", "train",
                   "--names", names_file, "--item-vocabulary", "--seed", arguments.seed,
                   "--name", "selector", "--out", work / "choices"]
        for name, *_ in [SETS[2], SETS[3], SETS[0], SETS[1]]:
            command += ["--train", f"{work / name}.npz:{work / name}/templates.jsonl"]
        for test in arguments.test:
            command += ["--test", test]
        for fallback in arguments.fallback:
            command += ["--fallback", fallback]
        run("training" + (" on the processor" if arguments.cpu else ""), command, timings,
            env={"CUDA_VISIBLE_DEVICES": ""} if arguments.cpu else None)
        for test in arguments.test:
            corpus = Path(test.partition(".npz:")[2]).parent
            run(f"scoring on {corpus.name}",
                [sys.executable, "tools/template_eval.py", corpus,
                 "--choices", work / "choices" / corpus.name], timings)

    # 6. The files the Show loads
    model = work / "model"
    if needed(model / "selector.onnx"):
        run("exporting", [arguments.torch_python, "tools/export_selector.py", checkpoint,
                          "--out", model], timings)
    (model / "keywords.txt").write_text("\n".join(keywords(names)) + "\n")

    # 7. The Show
    if arguments.show:
        send(arguments.show, model, block, not arguments.no_restart, timings)

    # Merged with what earlier runs in this directory took, so a run that went
    # on from where another stopped still leaves the time of every step.
    kept = work / "timings.json"
    every = {} if arguments.fresh or not kept.exists() else json.loads(kept.read_text())
    every.pop("total", None)
    every.update(timings)
    every["total"] = round(sum(every.values()), 1)
    kept.write_text(json.dumps(every, indent=1) + "\n")
    print(f"\ndone in {(time.monotonic() - started) / 60:.1f} min; the network, its value lists and the "
          f"keywords are in {model}, the settings block in {block_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
