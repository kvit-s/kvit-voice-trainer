#!/usr/bin/env python3
"""Which command template a sentence is, and what each of its slots holds.

`docs/template-selection.md` asks whether a small recogniser can be made to
choose the command instead of transcribing it. Choosing needs a list to choose
from, and the house has never written one down: the bridge's own commands are
regular expressions and sentence tables spread across `voice_bridge/`, and the
rest is Home Assistant's grammar. This is that list, at the two levels people
actually speak in -- about a dozen templates, each with a few slots whose
values come from short lists -- plus the parser that labels a transcript with
them.

The labels are what every approach in that plan is scored against, so the
parser is deliberately literal: it reads the transcript the house acted on, or
the reference a person confirmed, and says which template and which slot
values those words name. It does not guess at mishearings. A sentence that
names no template is `none`, which is also the right answer for speech that
was not addressed to the house.

    tools/template_labels.py data/turns-20260920      # label a corpus
    tools/template_labels.py --say "switch off the counter light"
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
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60}

# The values each closed slot can take. These are the lists a selector chooses
# from, so they are kept to what this house says or plausibly would: the
# durations are the numbers people use for kitchen timers, and the devices are
# the ones the archive names plus the lights and fans Home Assistant exposes
# that a person in this house would call by name.
NUMBERS = [str(n) for n in range(1, 21)] + ["25", "30", "40", "45", "50", "60",
                                            "7.5", "23", "17"]
NUMBERS = sorted(set(NUMBERS), key=float)
UNITS = ["seconds", "minutes", "hours"]
TIMER_NAMES = ["", "tea", "egg", "pasta", "oven", "laundry", "nap"]
# This house's devices and lists come from tools/household.json, which never
# leaves this repository: the Windows trainer is published without it, and
# trains on the household's own names (--names) in any case. Without the file
# the defaults are generic examples.
_HOUSEHOLD_FILE = Path(__file__).with_name("household.json")
HOUSEHOLD = json.loads(_HOUSEHOLD_FILE.read_text()) if _HOUSEHOLD_FILE.exists() else {}
DEVICES = HOUSEHOLD.get("devices", ["kitchen light", "living room light", "bedroom light",
                                    "office light", "porch light", "light", "fan",
                                    "bedroom fan"])
STATES = ["on", "off", "up", "down"]
LISTS = HOUSEHOLD.get("lists", ["shopping", "grocery", "home"])
WHICH = ["time", "day", "date"]
WHEN = ["now", "today", "tonight", "tomorrow", "this morning",
        "this afternoon", "this evening", "tomorrow morning",
        "tomorrow afternoon", "tomorrow evening"]
DESTINATIONS = ["home", "costco", "grocery", "lists", "music", "timers",
                "weather"]
PLAYBACK = ["play", "pause", "stop", "next", "previous", "louder", "quieter",
            "mute"]
ANSWERS = ["yes", "no"]

# Slots the selector is not asked to decide, because the house can.
# "Switch on" and "switch off" are said in this house to change what the
# person can see, never to confirm it: somebody looks at a light that is on and
# asks for it off. So the state is the opposite of the device's current state,
# and the words "on" and "off" carry nothing the house does not already know.
# Recognising them anyway is how a light gets switched the wrong way. They stay
# in the labels, as what was said, and are left out of scoring and training.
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
}


def frequent(rows: list[dict], template: str, key, at_least: int = 2) -> list[str]:
    """The values of a slot this household said at least `at_least` times.

    A selector chooses among these plus `OTHER`, and hands `OTHER` to a
    transcriber: most timers in this house are one of a few durations and most
    shopping additions one of a few dozen items, so the common ones can be
    chosen and the rest written out. `key` is a slot name, or a function of the
    slots for a value made of two slots, such as a duration.
    """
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
    """Every item the house might add, as `item_key`s: every item in `rows`,
    and with `catalogue` the department catalogue the list sorter already uses
    as well. Most of the catalogue is never said in a given house -- 32 of its
    401 entries in this one's three corpora -- but 9 of the 42 items added in
    the test period were catalogue items the house had not said before."""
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


# The durations a household with no recorded commands is assumed to use most,
# which the selector chooses among; anything else it hands to Whistle to write
# out. Kept to the common ones: with 50 and 60 minutes among them a selector
# took "six minutes" for sixty and "fifteen" for fifty. This house's own most
# common durations (`frequent` over its commands) are all here.
DEFAULT_DURATIONS = ([f"{n} minutes" for n in list(range(1, 11)) + [12, 15, 20, 25, 30, 45]]
                     + ["30 seconds", "1 hours"])


def use_names(path: Path) -> dict[str, list[str]]:
    """Take the device and list names from a household's names file.

    The file is what `tools/show_settings.py --names` writes from Home
    Assistant: `devices`, `lists`, `items` and `rooms`. The device and list
    names replace this house's in place, so every module that imported
    `DEVICES` or `LISTS` sees the household's names from here on; the items are
    returned for the caller to put in its vocabulary (`item_rows`). Timer names
    stay the general ones, since Home Assistant holds nothing about them.
    """
    global _DEVICE
    names = json.loads(Path(path).read_text())
    DEVICES[:] = list(dict.fromkeys(names.get("devices") or []))
    LISTS[:] = list(dict.fromkeys(names.get("lists") or []))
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


_NUMBER = (r"(?P<number>\d+(?:\.\d+)?|(?:twenty|thirty|forty|fifty|sixty)"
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
    if match and match.group("device") == "nuke light":
        state = said.split()[1]
        return "switch", {"state": state, "device": "nook light"}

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
        r"(?P<list>shopping|costco|grocery|home|maintenance)(?: list)?(?: list)?"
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
