#!/usr/bin/env python3
"""Pair this trainer with a Show, and take the Show's Home Assistant names.

A Show takes the trained recogniser and its settings only from a trainer its
owner paired it with, and sends the names it is trained on only to that trainer
(`docs/show-customer-setup.md`, "Pairing the trainer with a Show"). This runs
the trainer's side of both:

1. it starts the voice server's pairing listener (`trainer_link/pairing.py`)
   and announces the trainer on the local network as `_kvit-trainer._tcp`, a
   name of its own, so that units looking for a voice server never find it;
2. a Show whose Trainer page is open finds it, connects and proves it holds
   its own key;
3. the person types the code the Show shows; each side proves it knows the
   code, over the connection carrying both certificates, and keeps the other's
   certificate;
4. the paired Show connects to the port after the pairing port, each side
   checking the certificate it kept, and sends the names it read from Home
   Assistant (`trainer_link/shows.py`). They are kept in `--state`/shows/<the
   Show's identifier>/names.json;
5. the trainer trains on them (`trainer_link/training.py`), running
   `--train-command` (`tools/adapt_show.py` with this Python by default) with
   `--from-snapshot` and the Show's room, and keeps the result;
6. the Show, which asks every half minute while the training runs, fetches the
   result, loads it, and says so the next time it asks.

A paired Show also asks for a newer version of its app, and gets it from the Kvit
blog through this computer or from the file given with `--update-file`
(`trainer_link/updates.py`). With `--update-file` it stops once a Show has taken
the version.

With `--problem-report FILE` it waits for each paired Show to say what it knows about
itself, writes that to the file with its own log, and stops (`trainer_link/reports.py`).

It stops once the Show holds what was trained for it, or once a training failed
and the Show was told; with `--no-train` once the names have arrived, and with
`--pair-only` once a Show is paired. The trainer's key and certificate and its
record of paired Shows are kept in `--state` as well.

    tools/trainer_pair.py --state work/trainer-state
    tools/trainer_pair.py --state work/trainer-state --code 0123456789   # no prompt
    tools/trainer_pair.py --state work/trainer-state --yes --scale 0.02 \
        --train-command 'C:/kvit-voice-trainer/kvit-voice-trainer.cmd'   # the Windows trainer
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import types
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from trainer_link import adoption, discovery, identity, pairing, shows
from trainer_link import reports as problem
from trainer_link import training as trained
from trainer_link import updates as new_versions

SERVICE_TYPE = "_kvit-trainer._tcp.local."
PORT = 10795
_LOGGER = logging.getLogger(__name__)


def trainer_identity(state: Path) -> identity.Identity:
    """The trainer's key and certificate in `state`, made on first use.

    A run stopped between writing the key and writing the certificate leaves a
    key alone, which the voice server's loader refuses. While no Show is paired
    nothing holds that key's certificate, so it is deleted and a new pair made;
    once one is, the loader's refusal stands, since a new key would leave every
    paired Show trusting a certificate the trainer no longer has.
    """
    key, cert = state / "trainer.key", state / "trainer.crt"
    if key.exists() and not cert.exists() and not paired_any(state / "paired.json"):
        _LOGGER.info("the trainer's key at %s has no certificate and no Show is paired;"
                     " making a new key", key)
        key.unlink()
    return identity.load_or_create(key, cert)


def paired_any(record: Path) -> bool:
    """Whether the record of paired Shows names one; an unreadable record counts as yes."""
    try:
        return bool(json.loads(record.read_text()).get("paired"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError, AttributeError):
        return True


@asynccontextmanager
async def session(arguments, trainings, on_names, on_asked, accept_names=None, updates=None,
                  reports=None):
    """Listen for pairing and model transfers until the console or window closes."""
    state = arguments.state.expanduser().resolve()
    state.mkdir(parents=True, exist_ok=True)
    me = trainer_identity(state)
    store = adoption.AdoptionStore(state / "paired.json")
    config = types.SimpleNamespace(
        listen_port=arguments.port + 1,
        pairing=types.SimpleNamespace(listen_host=arguments.host,
                                      listen_port=arguments.port,
                                      bridge_name=arguments.name))
    server = pairing.Server(config, me, store)
    listener = shows.Listener(me, store, state / "shows", arguments.host,
                              arguments.port + 1, on_names, trainings, on_asked, accept_names,
                              updates, reports)
    async with AsyncExitStack() as cleanup:
        await server.start()
        cleanup.push_async_callback(server.close)
        await listener.start()
        cleanup.push_async_callback(listener.close)
        if updates is not None:
            cleanup.push_async_callback(updates.close)
        announced = False
        if not arguments.no_announce:
            discovery.SERVICE_TYPE = SERVICE_TYPE
            advert = discovery.Advertisement(config, me.fingerprint)
            cleanup.push_async_callback(advert.close)
            announced = await advert.start()
        yield store, announced


def updates_for(arguments: argparse.Namespace) -> new_versions.Updates:
    return new_versions.Updates(arguments.state.expanduser().resolve() / "updates",
                                arguments.update_list)


def reports_here() -> problem.Reports:
    """Problem reports from this copy of the trainer, which keeps its log for one from now on."""
    everything = logging.getLogger()
    everything.setLevel(logging.INFO)
    everything.addHandler(problem.Keeper(logging.INFO))
    try:
        revision = (Path(__file__).resolve().parents[1] / "REVISION").read_text().strip()
    except OSError:
        revision = "from the repository"
    return problem.Reports(revision)


async def save_report(arguments, store, trainings, reports) -> int:
    """`--problem-report`: ask the paired Shows, and wait for them."""
    shown = ""
    try:
        reports.start(arguments.problem_report.expanduser(), store.adopted(), trainings)
    except OSError as error:
        print(f"Can't write the report: {error}", flush=True)
        return 1
    while True:
        reports.tick()
        if reports.line != shown:
            shown = reports.line
            print(shown, flush=True)
        if not reports.open:
            return 1 if reports.role == "error" else 0
        await asyncio.sleep(0.2)


async def run(arguments: argparse.Namespace) -> int:
    arrived: asyncio.Queue = asyncio.Queue()
    asked: asyncio.Queue = asyncio.Queue()
    trainings: dict[str, trained.Training] = {}
    running: set[asyncio.Task] = set()

    def names_arrived(device_id: str, folder: Path) -> None:
        """Start training at once, before the Show, told its names were taken, asks how it is going."""
        print(f"Saved terms from the Echo Show in {folder}.", flush=True)
        if arguments.no_train:
            arrived.put_nowait((device_id, folder))
            return
        room = json.loads((folder / "show.json").read_text()).get("room", "")
        training = trained.Training(folder, train_command(arguments), train_options(arguments))
        training.state, training.step = trained.TRAINING, "starting"
        trainings[device_id] = training
        task = asyncio.get_running_loop().create_task(training.run(room))
        running.add(task)
        task.add_done_callback(running.discard)

    def on_asked(device_id, have):
        asked.put_nowait((device_id, have))

    def accept_names(_device_id):
        return not running

    updates, reports = updates_for(arguments), reports_here()
    if arguments.update_file:
        try:
            updates.open_file(arguments.update_file.expanduser())
        except new_versions.Wrong as error:
            print(error, flush=True)
            return 1
    async with session(arguments, trainings, names_arrived, on_asked, accept_names,
                       updates, reports) as opened:
        store, announced = opened
        if arguments.problem_report:
            if store.adopted():
                return await save_report(arguments, store, trainings, reports)
            print("No Echo Show is paired with this trainer.", flush=True)
            return 1
        paired = [show.name for show in store.adopted()]
        print(f"Waiting for the Echo Show on port {arguments.port}."
              + ("" if announced else " Can't search the network.")
              + (f" Paired: {', '.join(paired)}." if paired else ""), flush=True)
        return await wait_for_show(arguments, store, trainings, arrived, asked, running, updates)


async def wait_for_show(arguments, store, trainings, arrived, asked, running, updates):
    pairing_task = asyncio.create_task(pair_shows(store, arguments))
    names_task = asyncio.create_task(arrived.get())
    asked_task = asyncio.create_task(asked.get())
    sent_task = asyncio.create_task(updates.sent.wait())
    try:
        while True:
            waiting = {pairing_task, names_task, asked_task}
            if arguments.update_file:
                waiting.add(sent_task)
            done, _ = await asyncio.wait(waiting,
                                         return_when=asyncio.FIRST_COMPLETED)
            if pairing_task in done:
                if not pairing_task.result():
                    return 1
                if arguments.pair_only:
                    return 0
                print("Waiting for terms from the Echo Show…", flush=True)
                pairing_task = asyncio.create_task(pair_shows(store, arguments, again=True))
            if sent_task in done:
                return 0
            if names_task in done:
                return 0        # only with --no-train does anything wait for names
            if asked_task in done:
                device_id, have = asked_task.result()
                training = trainings.get(device_id)
                if running:
                    asked_task = asyncio.create_task(asked.get())
                    continue
                if training is not None and training.state == trained.READY \
                        and training.result is not None and training.result["version"] == have:
                    print("The Echo Show has the new voice model.",
                          flush=True)
                    return 0
                if training is not None and training.state == trained.FAILED:
                    print("\n".join(filter(None, [training.reason, training.details])), flush=True)
                    return 1
                asked_task = asyncio.create_task(asked.get())
    finally:
        for task in (pairing_task, names_task, asked_task, sent_task, *running):
            task.cancel()
        await asyncio.gather(pairing_task, names_task, asked_task, sent_task, *running,
                             return_exceptions=True)


def train_command(arguments: argparse.Namespace) -> list[str]:
    """How to run the training script, without the arguments each training adds."""
    if arguments.train_command:
        return [arguments.train_command]
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    return [str(python), str(Path(__file__).resolve().parent / "adapt_show.py"),
            "--python", str(python)]


def train_options(arguments: argparse.Namespace) -> list[str]:
    options = ["--scale", str(arguments.scale)] if arguments.scale != 1.0 else []
    options += ["--voices", str(arguments.voices)] if arguments.voices else []
    options += ["--workers", arguments.workers] if arguments.workers else []
    options += ["--room-only"] if arguments.room_only else []
    options += ["--yes"] if arguments.yes else []
    return options


async def pair_shows(store: adoption.AdoptionStore, arguments: argparse.Namespace,
                     again: bool = False) -> bool:
    """Pair the next Show that asks: True once one is paired, False on a wrong `--code`.

    After a pairing the code given on the command line is spent, so `again`
    pairs further Shows only by asking for their codes at the prompt.
    """
    loop = asyncio.get_running_loop()
    given = "" if again else arguments.code
    while True:
        waiting = [entry for entry in store.pending() if entry.attested]
        if not waiting or (again and arguments.code):
            await asyncio.sleep(1)
            continue
        entry = waiting[0]
        code = given or await loop.run_in_executor(
            None, input, f"Echo Show found at {entry.peer}. Enter its code: ")
        result = await store.submit_code(entry.device_id, code.strip(),
                                         arguments.show_name or entry.device_id)
        print(result.describe(), flush=True)
        if result.adopted:
            return True
        if given:
            return False


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state", type=Path, required=True,
                        help="where the trainer's key and its record of paired Shows are kept")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--name", default="Kvit Voice Trainer")
    parser.add_argument("--show-name", default="", help="what to call the Show; its identifier if empty")
    parser.add_argument("--code", default="", help="the code the Show shows, instead of asking")
    parser.add_argument("--no-announce", action="store_true", help="do not announce on the network")
    parser.add_argument("--pair-only", action="store_true",
                        help="stop once a Show is paired, without waiting for its names")
    parser.add_argument("--no-train", action="store_true",
                        help="stop once a Show's names have arrived, without training on them")
    parser.add_argument("--train-command",
                        help="what trains: the Windows trainer's kvit-voice-trainer.cmd, for one;"
                             " tools/adapt_show.py with this Python if not given")
    parser.add_argument("--scale", type=float, default=1.0,
                        help="make every synthesised set this much bigger or smaller")
    parser.add_argument("--workers", default="", help='synthesis workers, or "auto"')
    parser.add_argument("--voices", type=Path, help="directory of Piper voice models")
    parser.add_argument("--room-only", action="store_true",
                        help="the Show switches its own room's devices and nothing else")
    parser.add_argument("--update-file", type=Path,
                        help="a new version of the Show's app to hand to the Show")
    parser.add_argument("--update-list", default=new_versions.SITE,
                        help="where the list of the Show's versions is read from")
    parser.add_argument("--problem-report", type=Path, metavar="FILE",
                        help="write what paired Shows and this trainer know about themselves to"
                             " FILE, and stop")
    parser.add_argument("--yes", action="store_true",
                        help="train without asking whether the names are right")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    arguments = parse_args(argv)
    # A Windows console's code page lacks characters the training prints; one
    # of them would otherwise stop whatever was printing it.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    return asyncio.run(run(arguments))


if __name__ == "__main__":
    raise SystemExit(main())
