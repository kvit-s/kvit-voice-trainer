#!/usr/bin/env python3
"""Label a spoken command and list the choices for each part of the command.

Use `--say "switch off the desk lamp"` to label a single sentence.
The trainer replaces the default device and list names with the names
from Home Assistant before it generates practice commands.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server" / "bridge"))

WAKE_WORDS = ["jarvis", "echo", "alexa", "computer", "erko"]

# Spoken number words up to sixty, which covers every duration in the archive.
_UNITS = ["zero", "one", "two", "three", "four", "five", "six", "seven",
          "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen",
          "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
         "seventy": 70, "eighty": 80, "ninety": 90}

# Spoken timer values used for training.
NUMBERS = [str(n) for n in range(1, 21)] + ["25", "30", "40", "45", "50", "60",
                                            "7.5", "23", "17"]
NUMBERS = sorted(set(NUMBERS), key=float)
UNITS = ["seconds", "minutes", "hours"]
TIMER_NAMES = ["", "tea", "egg", "pasta", "oven", "laundry", "nap"]
# Private benchmarks can supply local names. The published trainer uses
# generic examples until it receives names from the Show or a saved snapshot.
_HOUSEHOLD_FILE = Path(__file__).with_name("household.json")
HOUSEHOLD = json.loads(_HOUSEHOLD_FILE.read_text()) if _HOUSEHOLD_FILE.exists() else {}
# The names among DEVICES that are scenes and scripts, which are started.
SCENES: list[str] = []
# The names among DEVICES that are dimmed, opened or closed, and set to a temperature.
# Empty in a home with none, whose network then has no outputs for them (HOUSE_ONLY).
DIMMABLE: list[str] = []
COVERS: list[str] = []
THERMOSTATS: list[str] = []
# Copies, since use_names replaces what they hold and HOUSEHOLD has to stay.
DEVICES = list(HOUSEHOLD.get("devices", ["desk lamp", "reading lamp", "hall light", "light", "fan"]))
STATES = ["on", "off", "up", "down"]
LISTS = list(HOUSEHOLD.get("lists", ["shopping", "errands", "supplies"]))
# A home with no to-do list still needs list names to train on: the network
# can't have an output with nothing to choose from. With these, the Show takes
# "add milk to the shopping list" for what it is, and since its settings name
# no list, it answers that it doesn't know the shopping list.
STAND_IN_LISTS = ["shopping", "grocery", "to do"]
WHICH = ["time", "day", "date"]
WHEN = ["now", "today", "tonight", "tomorrow", "this morning",
        "this afternoon", "this evening", "tomorrow morning",
        "tomorrow afternoon", "tomorrow evening"]
DESTINATIONS = ["home", "costco", "grocery", "lists", "music", "timers",
                "weather"]
PLAYBACK = ["play", "pause", "stop", "next", "previous", "louder", "quieter",
            "mute"]
ANSWERS = ["yes", "no"]
# How bright a light is or how far blinds are open, in percent. Any other number is
# written out by the transcriber.
PERCENT = [str(n) for n in range(5, 101, 5)]
LEVELS = PERCENT + ["up", "down", "open", "close"]
# What a thermostat is set to, in the unit of the home, which use_names chooses.
FAHRENHEIT = [str(n) for n in range(60, 81)]
CELSIUS = [f"{n / 2:g}" for n in range(30, 53)]
DEGREES = FAHRENHEIT + ["up", "down"]

# Slots the scores leave out: a household can have "on" and "off" both toggle.
DERIVED = {"switch": {"state"}}

# Template name -> {slot: list of values}. An open slot has `None`: the
# selector says the template and leaves the slot to a transcriber.
TEMPLATES: dict[str, dict[str, list[str] | None]] = {
    "switch": {"state": STATES, "device": DEVICES},
    "timer_set": {"number": NUMBERS, "unit": UNITS, "name": TIMER_NAMES},
    "timer_length": {"number": NUMBERS, "unit": UNITS},
    "timer_ask": {"name": TIMER_NAMES},
    "timer_cancel": {"name": TIMER_NAMES},
    "list_add": {"list": LISTS, "item": None},
    "time_date": {"which": WHICH},
    "weather": {"when": WHEN},
    "show": {"destination": DESTINATIONS},
    "playback": {"action": PLAYBACK},
    "play_music": {"query": None},
    "voices": {},
    "undo": {},
    "never_mind": {},
    "bug": {"description": None},
    "answer": {"answer": ANSWERS},
    "brightness": {"device": DIMMABLE, "level": LEVELS},
    "cover": {"device": COVERS, "level": LEVELS},
    "climate": {"device": THERMOSTATS, "degrees": DEGREES},
}

# Templates only a home with such devices is taught.
HOUSE_ONLY = {"brightness": DIMMABLE, "cover": COVERS, "climate": THERMOSTATS}


def templates() -> list[str]:
    """The templates this home's network chooses among."""
    return [name for name in TEMPLATES if HOUSE_ONLY.get(name, True)]


def frequent(rows: list[dict], template: str, key, at_least: int = 2) -> list[str]:
    """Count recurring values for a slot or a function of several slots."""
    counts: dict[str, int] = {}
    for row in rows:
        if row["template"] != template:
            continue
        value = key(row["slots"]) if callable(key) else row["slots"].get(key, "")
        if value:
            counts[value] = counts.get(value, 0) + 1
    return sorted((value for value, count in counts.items() if count >= at_least),
                  key=lambda value: -counts[value])


OTHER = "<other>"


def item_key(item: str) -> str:
    """A list item as one form, whatever number it was said in.

    "tomatoes" and "tomato", "berries" and "berry", "olives" and "olive" are
    the same thing on a shopping list, so items are compared, and chosen
    among, by this: lower case, letters only, each word made singular by the
    common English endings.
    """
    words = []
    for word in re.sub(r"[^a-z' ]", " ", item.lower()).split():
        if len(word) > 4 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 4 and word.endswith(("oes", "ches", "shes", "sses", "xes")):
            word = word[:-2]
        elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us")):
            word = word[:-1]
        words.append(word)
    return " ".join(words)


def item_vocabulary(rows: list[dict], catalogue: bool = True) -> list[str]:
    """Combine the items in the supplied examples with the optional catalogue."""
    items = {item_key(row["slots"]["item"]) for row in rows
             if row["template"] == "list_add" and row["slots"].get("item")}
    if catalogue:
        import tomllib
        words = tomllib.loads((Path(__file__).resolve().parents[1] / "server" / "bridge"
                               / "voice_bridge" / "departments.toml").read_text())["keywords"]
        items |= {item_key(word) for group in words.values() for word in group}
    return sorted(item for item in items if item)


def duration_of(slots: dict[str, str]) -> str:
    """A timer's duration as one value, '6 minutes'; empty for a bare timer."""
    number, unit = slots.get("number", ""), slots.get("unit", "")
    return f"{number} {unit}" if number and unit else ""


# Other durations pass to the transcriber.
DEFAULT_DURATIONS = ([f"{n} minutes" for n in list(range(1, 11)) + [12, 15, 20, 25, 30, 45]]
                     + ["30 seconds", "1 hours"])


def use_names(path: Path) -> dict[str, list[str]]:
    """Update the shared device and list names in place and return the snapshot names."""
    global _DEVICE
    names = json.loads(Path(path).read_text())
    DEVICES[:] = list(dict.fromkeys(names.get("devices") or []))
    SCENES[:] = [name for name in names.get("scenes") or [] if name in DEVICES]
    for kept, key in ((DIMMABLE, "dimmable"), (COVERS, "covers"), (THERMOSTATS, "thermostats")):
        kept[:] = [name for name in names.get(key) or [] if name in DEVICES]
    DEGREES[:] = (CELSIUS if names.get("degrees") == "C" else FAHRENHEIT) + ["up", "down"]
    LISTS[:] = list(dict.fromkeys(names.get("lists") or STAND_IN_LISTS))
    _DEVICE = "|".join(sorted((re.escape(d) for d in DEVICES), key=len, reverse=True))
    return names


def item_rows(items: list[str]) -> list[dict]:
    """Items as list additions, the shape `frequent` and `item_vocabulary` read."""
    return [{"template": "list_add", "slots": {"item": item}} for item in items if item]


def number_value(words: list[str]) -> str | None:
    """'twenty three' -> '23', 'seven and a half' -> '7.5', '17' -> '17'."""
    text = " ".join(words).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return str(float(text)).rstrip("0").rstrip(".")
    half = 0.0
    if text.endswith(" and a half"):
        half, text = 0.5, text[: -len(" and a half")]
    if text in ("a", "an"):
        total = 1
    elif text in _UNITS:
        total = _UNITS.index(text)
    elif text in _TENS:
        total = _TENS[text]
    else:
        parts = text.split()
        if len(parts) == 2 and parts[0] in _TENS and parts[1] in _UNITS[1:10]:
            total = _TENS[parts[0]] + _UNITS.index(parts[1])
        else:
            return None
    value = total + half
    return str(value).rstrip("0").rstrip(".") if half else str(int(value))


_NUMBER = (r"(?P<number>\d+(?:\.\d+)?|(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)"
           r"(?: (?:one|two|three|four|five|six|seven|eight|nine))?|"
           + "|".join(_UNITS[1:]) + r"|an?)(?: and a half)?")
_UNIT = r"(?P<unit>seconds?|minutes?|hours?|secs?|mins?)"
_NAME = r"(?:(?P<name>tea|egg|pasta|oven|laundry|nap) )?"
_DEVICE = "|".join(sorted((re.escape(d) for d in DEVICES), key=len, reverse=True))


def _unit(text: str) -> str:
    return {"s": "seconds", "m": "minutes", "h": "hours"}[text[0]]


def _number(match) -> str | None:
    words = match.group("number").split()
    if "and a half" in match.group(0):
        words += ["and", "a", "half"]
    return number_value(words)


def prepared(text: str) -> str:
    """A transcript as the bridge would read it: no wake word, normalised."""
    # Imported here rather than at the top. Only reading a heard transcript
    # needs them, which training never does, so the Windows trainer can carry
    # the training scripts without the installer's benchmark or the voice
    # server's code (tools/windows-trainer/README.md).
    from install_benchmark import normalise
    from voice_bridge.wake_words import strip_trailing_punctuation, strip_wake_words
    return normalise(strip_trailing_punctuation(
        strip_wake_words(text or "", WAKE_WORDS)).strip())


def list_pattern(*aliases: str) -> str:
    """Match complete list names, including names containing punctuation."""
    names = sorted(set(LISTS).union(aliases), key=lambda name: (-len(name), name))
    choices = "|".join(re.escape(name) for name in names if name) or r"(?!)"
    return rf"(?P<list>{choices})"


def one_of(names: list[str]) -> str:
    return "|".join(sorted(map(re.escape, names), key=len, reverse=True)) or r"(?!)"


def adjustment(said: str) -> tuple[str, dict[str, str]] | None:
    """A light dimmed, blinds opened or a thermostat set, in a home that has them."""
    match = re.fullmatch(rf"(?:set|dim|brighten|turn|change) (?:the )?(?P<device>{one_of(DIMMABLE)})"
                         rf"(?: brightness)?(?: up| down)? to {_NUMBER}(?: percent|%)?", said)
    if match:
        return "brightness", {"device": match.group("device"), "level": _number(match)}
    match = re.fullmatch(rf"(?P<verb>dim|brighten) (?:the )?(?P<device>{one_of(DIMMABLE)})", said)
    if match:
        return "brightness", {"device": match.group("device"),
                              "level": "down" if match.group("verb") == "dim" else "up"}
    match = re.fullmatch(rf"(?:set|open) (?:the )?(?P<device>{one_of(COVERS)}) (?:to )?{_NUMBER}"
                         r"(?: percent|%)", said)
    if match:
        return "cover", {"device": match.group("device"), "level": _number(match)}
    match = re.fullmatch(rf"(?P<verb>open|raise|close|lower|shut) (?:the )?"
                         rf"(?P<device>{one_of(COVERS)})", said)
    if match:
        return "cover", {"device": match.group("device"),
                         "level": "open" if match.group("verb") in ("open", "raise") else "close"}
    match = re.fullmatch(rf"(?:set|turn|change) (?:the )?(?P<device>{one_of(THERMOSTATS)}|temperature)"
                         rf"(?: up| down)? to {_NUMBER}(?: degrees)?", said)
    if match and THERMOSTATS:
        device = match.group("device")
        return "climate", {"device": "thermostat" if device == "temperature" else device,
                           "degrees": _number(match)}
    return None


def label(text: str) -> tuple[str, dict[str, str]]:
    """The template and slot values a sentence names, or ('none', {})."""
    said = prepared(text)
    said = re.sub(r"\b(please|can you|could you)\b", "", said)
    said = re.sub(r"\s+", " ", said).strip()
    if not said:
        return "none", {}

    # A repeated command is the same command.
    half = len(said) // 2
    if len(said) % 2 == 1 and said[:half] == said[half + 1:]:
        said = said[:half]

    if said in ("yes", "yeah", "yep", "no", "nope"):
        return "answer", {"answer": "yes" if said.startswith("y") else "no"}
    if re.fullmatch(r"(show|play|hear) (the )?voices|what voices do you have|"
                    r"voice demo", said):
        return "voices", {}
    if re.fullmatch(r"undo( that| it)?|scratch that|take (that|it) back", said):
        return "undo", {}
    if re.fullmatch(r"never ?mind|cancel( that)?|forget it", said):
        return "never_mind", {}
    if re.match(r"(report a bug|that's a bug|bug)\b", said):
        return "bug", {"description": re.sub(
            r"^(report a bug|that's a bug|bug)\b ?", "", said)}

    adjusted = adjustment(said)
    if adjusted:
        return adjusted

    # Switching a device.
    match = re.fullmatch(
        rf"(?:switch|turn) (?P<state>on|off|up|down) (?:the )?(?P<device>{_DEVICE})s?"
        rf"|(?:switch|turn) (?:the )?(?P<device2>{_DEVICE})s? (?P<state2>on|off|up|down)"
        rf"|(?P<device3>lights?|fan) (?P<state3>on|off)", said)
    if match:
        device = match.group("device") or match.group("device2") or match.group("device3")
        state = match.group("state") or match.group("state2") or match.group("state3")
        device = "light" if device == "lights" else device
        return "switch", {"state": state, "device": device}
    match = re.fullmatch(r"switch (?:on|off) (?:the )?(?P<device>[a-z' ]+?)s?", said)
    if match:
        corrected = HOUSEHOLD.get("device_corrections", {}).get(match.group("device"))
        if corrected in DEVICES:
            return "switch", {"state": said.split()[1], "device": corrected}

    # Timers. "start timer to ten seconds" was acted on as a timer start.
    match = re.fullmatch(
        rf"(?:(?:set|start) )?(?:an? )?{_NAME}timers? (?:to |for )?(?:to |for )?"
        rf"(?:what is it )?{_NUMBER} {_UNIT}", said)
    if not match:
        match = re.fullmatch(rf"(?:set|start) (?:an? )?{_NUMBER} {_UNIT} {_NAME}timer", said)
    if match:
        return "timer_set", {"number": _number(match), "unit": _unit(match.group("unit")),
                             "name": match.group("name") or ""}
    match = re.fullmatch(rf"(?:set|start) (?:an? |the )?{_NAME}timer", said)
    if match:
        return "timer_set", {"number": "", "unit": "", "name": match.group("name") or ""}
    match = re.fullmatch(rf"(?:for )?{_NUMBER} {_UNIT}", said)
    if match:
        return "timer_length", {"number": _number(match), "unit": _unit(match.group("unit"))}
    match = re.fullmatch(
        rf"how (?:long|many (?:minutes|seconds)) (?:is )?left (?:on|in) (?:the )?{_NAME}timer"
        rf"|how long (?:is )?left", said)
    if match:
        return "timer_ask", {"name": (match.group("name") or "")}
    match = re.fullmatch(rf"(?:cancel|stop) (?:the )?{_NAME}timer", said)
    if match:
        return "timer_cancel", {"name": match.group("name") or ""}

    # Lists. The item is open; the list is one of a handful.
    match = re.fullmatch(
        r"(?:add|put|what) (?P<item>.+?) (?:to|on|in) (?:the |my )?"
        rf"{list_pattern()}(?: list)?(?: list)?"
        r"|(?:add|put) (?P<item2>.+?) (?:to|on) (?:the |my )?(?P<list2>shopping) this", said)
    if match:
        return "list_add", {"list": match.group("list") or match.group("list2"),
                            "item": match.group("item") or match.group("item2")}

    # Questions.
    if re.fullmatch(r"what time is it|what's the time|what is the time", said):
        return "time_date", {"which": "time"}
    if re.fullmatch(r"what day is (it|today)", said):
        return "time_date", {"which": "day"}
    if re.fullmatch(r"what is the date|what's the date( today)?|what's today's date|"
                    r"what is today's date", said):
        return "time_date", {"which": "date"}
    match = re.fullmatch(
        r"(?:what's|what is) (?:the )?weather(?: like)?(?: (?P<when>today|tonight|tomorrow"
        r"(?: morning| afternoon| evening)?|this (?:morning|afternoon|evening)|now))?"
        r"|(?:will|is) it (?:going to )?rain(?: (?P<when2>today|tonight|tomorrow))?", said)
    if match:
        return "weather", {"when": match.group("when") or match.group("when2") or "now"}

    # Screens.
    if re.fullmatch(r"go home|(show|go to) (the )?home( screen)?", said):
        return "show", {"destination": "home"}
    match = re.fullmatch(r"(?:show|go to|open) (?:me )?(?:the |my )?(?P<what>costco|grocery|"
                         r"groceries|lists?|music|timers?|weather)(?: list)?", said)
    if match:
        what = match.group("what")
        what = {"groceries": "grocery", "list": "lists", "timer": "timers"}.get(what, what)
        return "show", {"destination": what}

    # Playback, then music by name.
    playback = {"play": "play", "resume": "play", "pause": "pause", "stop": "stop",
                "next": "next", "skip": "next", "previous": "previous",
                "go back": "previous", "louder": "louder", "volume up": "louder",
                "increase volume": "louder", "turn it up": "louder",
                "quieter": "quieter", "volume down": "quieter",
                "decrease volume": "quieter", "turn it down": "quieter",
                "mute": "mute"}
    if said in playback:
        return "playback", {"action": playback[said]}
    match = re.fullmatch(r"play (?:some )?(?P<query>.+)", said)
    if match:
        query = match.group("query")
        return "play_music", {"query": "" if query in ("music", "some music") else query}

    return "none", {}


def canonical(template: str, slots: dict[str, str]) -> str:
    """One plain sentence for a template and its slots, for matching by text."""
    s = slots
    timer = f"{s.get('name', '')} timer".strip()
    duration = f"{s.get('number', '')} {s.get('unit', '')}".strip()
    return {
        "switch": f"switch {s.get('state')} {s.get('device')}",
        "timer_set": f"set {timer} to {duration}" if duration else f"set {timer}",
        "timer_length": duration,
        "timer_ask": f"how long is left on the {timer}",
        "timer_cancel": f"cancel the {timer}",
        "list_add": f"put {s.get('item', '')} on the {s.get('list')} list",
        "time_date": {"time": "what time is it", "day": "what day is it",
                      "date": "what is the date"}.get(s.get("which"), ""),
        "weather": f"what's the weather {s.get('when')}".replace(" now", ""),
        "show": "go home" if s.get("destination") == "home"
        else f"show {s.get('destination')}",
        "playback": s.get("action", ""),
        "play_music": f"play {s.get('query') or 'music'}",
        "voices": "show voices",
        "undo": "undo that",
        "never_mind": "never mind",
        "bug": "report a bug",
        "answer": s.get("answer", ""),
        "brightness": f"set {s.get('device')} to {s.get('level')} percent",
        "cover": f"{s.get('level')} {s.get('device')}",
        "climate": f"set {s.get('device')} to {s.get('degrees')} degrees",
        "none": "",
    }[template]


def corpus_lines(corpus: Path):
    """(clip, category, said, kind) for every line of a corpus reference."""
    reference = next(corpus.glob("*.reference"))
    for line in reference.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split("\t") + ["", "", ""]
        yield parts[0], parts[1], parts[2], parts[3]


# Timers set while the system was being tested rather than used: ten- and
# twenty-second timers are what somebody sets to hear one ring, not what this
# household cooks with. They are left out of every labelled set, so they are
# neither taught as a common duration nor scored as household use.
TESTING_DURATIONS = {"10 seconds", "20 seconds"}


def label_corpus(corpus: Path) -> list[dict]:
    """One row per clip a person or the house vouched for: commands by their
    words, and silent or overheard windows as `none`. Test timers
    (`TESTING_DURATIONS`) are left out."""
    rows = []
    for clip, category, said, kind in corpus_lines(corpus):
        if category == "command" and kind in ("accepted", "confirmed") and said:
            template, slots = label(said)
            if (template in ("timer_set", "timer_length")
                    and duration_of(slots) in TESTING_DURATIONS):
                continue
        elif category in ("silence", "overheard") and kind in ("confirmed", "accepted",
                                                               "silent", ""):
            template, slots = "none", {}
        else:
            continue
        rows.append({"clip": clip, "category": category, "said": said,
                     "template": template, "slots": slots})
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("corpus", type=Path, nargs="?")
    parser.add_argument("--say", help="label one sentence and print it")
    parser.add_argument("--out", type=Path, help="write the labels as JSON lines here")
    arguments = parser.parse_args()
    if arguments.say:
        print(json.dumps(label(arguments.say)))
        return 0
    rows = label_corpus(arguments.corpus)
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["template"]] = counts.get(row["template"], 0) + 1
    out = arguments.out or arguments.corpus / "templates.jsonl"
    out.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    print(f"{out}: {len(rows)} clips")
    for name, count in sorted(counts.items(), key=lambda item: -item[1]):
        print(f"  {count:4} {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
