#!/usr/bin/env python3
"""Score command choices against the template labels, for every method alike.

`tools/template_labels.py` labels each clip of a corpus with the template it is
and the values of its slots. This scores two kinds of answer against those
labels in the same columns, which is what lets a transcriber and a selector be
compared on one table:

- **A transcript**, from a `bench_stt.py` result file. It is read into a
  template the way a lenient closed-set reader would: the exact parse first,
  and if that finds nothing, the closest command sentence by text, provided it
  is close enough. Every engine's transcript goes through the same reader, so
  none of them is helped more than another.
- **A choice**, from a selector: a JSON-lines file of
  `{"clip", "template", "slots"}`, as `tools/template_select.py` writes.

A command is **right** when the template and every closed slot match; open
slots (a list item, a music query) are reported separately, since a selector
leaves them to a transcriber. A switch's on or off is not scored, because the
house takes it from the device's current state (`DERIVED` in
`template_labels.py`); the `wrong way` column still counts how often a method
heard the opposite word, which is what switching by the word would cost. It is **no action** when the answer is `none`,
and **wrong** otherwise. A switch with the right device and the opposite
state is counted on its own, because a light switched the wrong way is the
mistake a household notices most. Clips labelled `none` are scored on whether
the method acted on them anyway.

    tools/template_eval.py data/turns-20261003 \
        --results data/turns-20261003/results --choices data/turns-20261003/choices
"""

from __future__ import annotations

import argparse
import difflib
import functools
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from template_labels import (DERIVED, DEVICES, TEMPLATES,  # noqa: E402
                             canonical, item_key, label, prepared)

# How close a transcript has to be to a command sentence, as difflib's ratio,
# before the reader will call it that command. Chosen on the earlier corpus.
CLOSE_ENOUGH = 0.75


def _sentences() -> list[tuple[str, str, dict[str, str]]]:
    """Every closed command as a plain sentence, with a few common phrasings."""
    out = []
    for state in ("on", "off"):
        for device in DEVICES:
            slots = {"state": state, "device": device}
            out += [(f"switch {state} {device}", "switch", slots),
                    (f"turn {state} the {device}", "switch", slots),
                    (f"{device} {state}", "switch", slots)]
    numbers = TEMPLATES["timer_set"]["number"]
    words = {"1": "one", "2": "two", "3": "three", "4": "four", "5": "five",
             "6": "six", "7": "seven", "8": "eight", "9": "nine", "10": "ten",
             "11": "eleven", "12": "twelve", "13": "thirteen", "14": "fourteen",
             "15": "fifteen", "16": "sixteen", "17": "seventeen",
             "18": "eighteen", "19": "nineteen", "20": "twenty",
             "23": "twenty three", "25": "twenty five", "30": "thirty",
             "40": "forty", "45": "forty five", "50": "fifty", "60": "sixty",
             "7.5": "seven and a half"}
    for number in numbers:
        for unit in ("seconds", "minutes"):
            spoken = f"{words.get(number, number)} {unit}"
            for name in TEMPLATES["timer_set"]["name"]:
                timer = f"{name} timer".strip()
                slots = {"number": number, "unit": unit, "name": name}
                out.append((f"set {timer} to {spoken}", "timer_set", slots))
            out.append((spoken, "timer_length", {"number": number, "unit": unit}))
    for template, slots_list in TEMPLATES.items():
        if template in ("switch", "timer_set", "timer_length", "list_add",
                        "play_music", "bug"):
            continue
        names = list(slots_list)
        if not names:
            out.append((canonical(template, {}), template, {}))
            continue
        for value in slots_list[names[0]]:
            slots = {names[0]: value}
            out.append((canonical(template, slots), template, slots))
    return out


SENTENCES = _sentences()
_LIST_WORDS = r"(?P<list>shopping|costco|cost co|grocery|groceries|home|maintenance)"


@functools.lru_cache(maxsize=None)
def read_transcript(text: str) -> tuple[str, dict[str, str]]:
    """The command a transcript names, read leniently."""
    template, slots = label(text)
    if template != "none":
        return template, slots
    said = prepared(text)
    if not said:
        return "none", {}
    # A list addition has an open item, so it is recognised by its frame.
    match = re.search(rf"\b(?:add|put|at|ad|but|what|and)\b (?P<item>.+?) "
                      rf"(?:to|on|in|under|onto) (?:the |my )?{_LIST_WORDS}", said)
    if match:
        found = match.group("list").replace("cost co", "costco").replace(
            "groceries", "grocery")
        return "list_add", {"list": found, "item": match.group("item")}
    best, score = None, 0.0
    matcher = difflib.SequenceMatcher(None, "", said)
    for sentence, template, slots in SENTENCES:
        matcher.set_seq1(sentence)
        if matcher.real_quick_ratio() <= score or matcher.quick_ratio() <= score:
            continue
        ratio = matcher.ratio()
        if ratio > score:
            best, score = (template, slots), ratio
    if best and score >= CLOSE_ENOUGH:
        return best
    return "none", {}


def closed(template: str, slots: dict[str, str]) -> dict[str, str]:
    """Only the slots a selector is expected to fill: not the open ones, and
    not the ones the house derives itself (`DERIVED`), such as a switch's
    state, which is the opposite of what the device is doing now."""
    kinds = TEMPLATES.get(template, {})
    derived = DERIVED.get(template, set())
    return {name: slots.get(name, "") for name, values in kinds.items()
            if values is not None and name not in derived}


def score(labels: list[dict], answers: dict[str, tuple[str, dict]]) -> dict:
    counts = {"commands": 0, "right": 0, "template right": 0, "wrong": 0,
              "no action": 0, "wrong way": 0, "not run": 0,
              "non-commands": 0, "acted on non-command": 0,
              "items": 0, "items right": 0}
    mistakes = []
    for row in labels:
        clip = row["clip"]
        if clip not in answers:
            counts["not run"] += 1
            continue
        template, slots = answers[clip]
        if row["template"] == "none":
            counts["non-commands"] += 1
            if template != "none":
                counts["acted on non-command"] += 1
                mistakes.append((clip, row["said"], "none", template, slots))
            continue
        counts["commands"] += 1
        if template == row["template"]:
            counts["template right"] += 1
        if template == "none":
            counts["no action"] += 1
            mistakes.append((clip, row["said"], row["template"], template, slots))
        elif (template == row["template"]
              and closed(template, slots) == closed(row["template"], row["slots"])):
            counts["right"] += 1
        else:
            counts["wrong"] += 1
            mistakes.append((clip, row["said"], row["template"], template, slots))
        if (template == row["template"] == "switch"
                and slots.get("device") == row["slots"].get("device")
                and slots.get("state") in ("on", "off")
                and slots.get("state") != row["slots"].get("state")):
            counts["wrong way"] += 1
        if row["template"] == "list_add" and template == "list_add":
            counts["items"] += 1
            counts["items right"] += (item_key(slots.get("item", ""))
                                      == item_key(row["slots"].get("item", "")))
    return {"counts": counts, "mistakes": mistakes}


def answers_from(path: Path) -> dict[str, tuple[str, dict]]:
    if path.suffix == ".jsonl":
        answers = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            answers[row["clip"]] = (row["template"], row.get("slots", {}))
        return answers
    result = json.loads(path.read_text(encoding="utf-8"))
    return {row["clip"]: read_transcript(row.get("heard", ""))
            for row in result.get("clips", []) if "heard" in row}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("corpus", type=Path)
    parser.add_argument("--results", type=Path, action="append", default=[],
                        help="a directory of bench_stt.py result files")
    parser.add_argument("--choices", type=Path, action="append", default=[],
                        help="a directory of selector .jsonl files")
    parser.add_argument("--mistakes", action="store_true")
    parser.add_argument("--json", type=Path)
    arguments = parser.parse_args()

    labels = [json.loads(line) for line in
              (arguments.corpus / "templates.jsonl").read_text().splitlines()]
    files = []
    for directory in arguments.results:
        files += sorted(directory.glob("*.json"))
    for directory in arguments.choices:
        files += sorted(directory.glob("*.jsonl"))
    table = {}
    for path in files:
        table[path.stem] = score(labels, answers_from(path))

    commands = sum(1 for row in labels if row["template"] != "none")
    others = len(labels) - commands
    print(f"{arguments.corpus.name}: {commands} commands, {others} clips that are not one\n")
    print(f"{'method':38} {'right':>9} {'wrong':>6} {'none':>5} {'wrong way':>9} "
          f"{'template':>9} {'acted on non-command':>21} {'items':>7}")
    for name, result in sorted(table.items(), key=lambda item: -item[1]["counts"]["right"]):
        c = result["counts"]
        print(f"{name:38} {c['right']:4}/{c['commands']:<4} {c['wrong']:6} "
              f"{c['no action']:5} {c['wrong way']:9} {c['template right']:9} "
              f"{c['acted on non-command']:12}/{c['non-commands']:<8} "
              f"{c['items right']:3}/{c['items']:<3}")
        if arguments.mistakes:
            for clip, said, want, got, slots in result["mistakes"]:
                print(f"      {said!r:44.44} wanted {want:12} got {got} {slots}")
    if arguments.json:
        arguments.json.write_text(json.dumps(
            {name: result["counts"] for name, result in table.items()}, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
