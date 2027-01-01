#!/usr/bin/env python3
"""Generate practice commands and background conversation using Piper voices.

The trainer chooses a command, fills in values from Home Assistant and
adds simulated room noise and reverberation to the generated speech.

    tools/template_synth.py --voices <dir of .onnx voices> --out <dir> --count 20000
"""

from __future__ import annotations

import os

# Before numpy or onnxruntime is imported: each worker is one thread, and the
# number of workers decides how much of the machine a run takes.
for _variable in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ[_variable] = "1"

import argparse
import json
import math
import random
import sys
import tomllib
import wave
from multiprocessing import Pool
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_test_set import (
    COLOURATION_DB,
    NOISE_SPECTRUM_DB,
    apply_magnitude,
    frame_levels,
    resample,
)
from template_labels import (
    _TENS,
    _UNITS,
    COVERS,
    DEFAULT_DURATIONS,
    DEGREES,
    DESTINATIONS,
    DEVICES,
    DIMMABLE,
    HOUSEHOLD,
    LISTS,
    PERCENT,
    SCENES,
    TEMPLATES,
    THERMOSTATS,
    TIMER_NAMES,
    WHEN,
    duration_of,
    frequent,
    item_rows,
    item_vocabulary,
    use_names,
)

# The household's common timer durations and list items, from a labelled
# corpus. Half the timers and list additions use one of these, so a classifier
# learns them well, and the other half use anything else, so it learns what
# "something else" sounds like.
COMMON: dict[str, list[str]] = {"duration": [], "item": []}

# Give short commands like "lights on" enough examples even when the
# snapshot contains many different devices.
ROOM_WORDS = ("light", "lights", "fan", "fans")
ROOM_WORD_SHARE = 0.0

RATE = 16000
DEPARTMENTS = (Path(__file__).resolve().parents[1] / "server" / "bridge"
               / "voice_bridge" / "departments.toml")

SPOKEN_NUMBERS = {
    "1": ["one", "a"], "2": ["two"], "3": ["three"], "4": ["four"], "5": ["five"],
    "6": ["six"], "7": ["seven"], "8": ["eight"], "9": ["nine"], "10": ["ten"],
    "11": ["eleven"], "12": ["twelve"], "13": ["thirteen"], "14": ["fourteen"],
    "15": ["fifteen"], "16": ["sixteen"], "17": ["seventeen"], "18": ["eighteen"],
    "19": ["nineteen"], "20": ["twenty"], "23": ["twenty three"],
    "25": ["twenty five"], "30": ["thirty"], "40": ["forty"],
    "45": ["forty five"], "50": ["fifty"], "60": ["sixty"],
    "7.5": ["seven and a half"],
}

# How each template is said. `{the}` is "the " or nothing, at random.
PHRASINGS = {
    "switch": ["switch {state} {the}{device}", "turn {state} {the}{device}",
               "turn {the}{device} {state}", "switch {the}{device} {state}",
               "{device} {state}"],
    # A scene or a script. "Off" is taught so that the Show can hear it and
    # refuse, rather than start the scene.
    "scene": {"on": ["turn on {the}{scene}", "switch on {the}{scene}", "turn {scene} on"],
              "off": ["turn off {the}{scene}", "switch off {the}{scene}", "turn {scene} off",
                      "stop {the}{scene}"],
              "start": ["activate {the}{scene}", "start {the}{scene}", "run {the}{scene}"],
              "name": ["{scene}"]},
    # A light, blinds or a thermostat. {n} is "forty percent", {d} "seventy degrees".
    "brightness": {"to": ["set {the}{device} to {n}", "dim {the}{device} to {n}",
                          "turn {the}{device} to {n}", "set {the}{device} brightness to {n}",
                          "change {the}{device} to {n}", "turn {the}{device} down to {n}",
                          "turn {the}{device} up to {n}", "brighten {the}{device} to {n}",
                          "{device} to {n}", "{device} {n}"],
                   "up": ["brighten {the}{device}", "make {the}{device} brighter",
                          "turn up {the}{device}", "turn {the}{device} up"],
                   "down": ["dim {the}{device}", "make {the}{device} dimmer",
                            "turn down {the}{device}", "turn {the}{device} down", "dim {the}{device}"],
                   "50": ["set {the}{device} to half brightness", "dim {the}{device} to half"],
                   "100": ["set {the}{device} to full brightness",
                           "turn {the}{device} to full brightness"]},
    "cover": {"to": ["set {the}{device} to {n}", "open {the}{device} to {n}",
                     "open {the}{device} {n}", "{device} to {n}", "move {the}{device} to {n}"],
              "open": ["open {the}{device}", "raise {the}{device}", "open up {the}{device}",
                       "open {the}{device}", "{device} open", "pull up {the}{device}"],
              "close": ["close {the}{device}", "lower {the}{device}", "shut {the}{device}",
                        "close {the}{device}", "{device} closed", "pull down {the}{device}"],
              "50": ["open {the}{device} halfway", "close {the}{device} halfway",
                     "set {the}{device} to half", "half open {the}{device}"]},
    "climate": {"to": ["set {the}{device} to {d}", "turn {the}{device} to {d}",
                       "change {the}{device} to {d}", "set {the}{device} at {d}",
                       "turn {the}{device} up to {d}", "turn {the}{device} down to {d}",
                       "{device} to {d}"],
                "make": ["make it {d} in here", "set the temperature to {d}",
                         "change the temperature to {d}", "set temperature to {d}"],
                "up": ["turn up {the}{device}", "turn {the}{device} up", "raise {the}{device}"],
                "down": ["turn down {the}{device}", "turn {the}{device} down",
                         "lower {the}{device}"],
                "warmer": ["make it warmer", "make it warmer in here", "raise the temperature",
                           "turn up the temperature", "turn up the heat", "turn the heat up"],
                "cooler": ["make it cooler", "make it cooler in here", "lower the temperature",
                           "turn down the temperature", "turn down the heat", "turn the heat down",
                           "make it colder"]},
    "timer_set": ["set timer to {duration}", "set a timer for {duration}",
                  "set timer for {duration}", "set {name} timer to {duration}",
                  "set the {name} timer for {duration}", "set a {duration} timer",
                  "timer for {duration}", "start a timer for {duration}",
                  "start {name} timer for {duration}", "timer to {duration}"],
    "timer_set_bare": ["set timer", "set a timer", "start timer", "start a timer",
                       "set {name} timer"],
    "timer_length": ["{duration}", "for {duration}"],
    "timer_ask": ["how long is left on the {name}timer", "how much time is left",
                  "how many minutes left on the {name}timer",
                  "how long is left"],
    "timer_cancel": ["cancel the {name}timer", "stop the {name}timer",
                     "cancel {name}timer"],
    "list_add": ["put {item} on the {list} list", "add {item} to the {list} list",
                 "add {item} to {list} list", "put {item} on {list} list"],
    "time_date": {"time": ["what time is it", "what's the time"],
                  "day": ["what day is it", "what day is today"],
                  "date": ["what is the date", "what's the date today",
                           "what's today's date"]},
    "weather": ["what's the weather {when}", "what's the weather like {when}",
                "will it rain {when}", "is it going to rain {when}"],
    "show": ["show {destination}", "show the {destination}",
             "show me the {destination}", "go to {destination}",
             "open {destination}"],
    "playback": {"play": ["play", "resume"], "pause": ["pause"],
                 "stop": ["stop"], "next": ["next", "skip", "next song"],
                 "previous": ["previous", "go back", "previous song"],
                 "louder": ["louder", "volume up", "turn it up", "increase volume"],
                 "quieter": ["quieter", "volume down", "turn it down",
                             "decrease volume"],
                 "mute": ["mute"]},
    "play_music": ["play {query}", "play some {query}", "play music",
                   "play some music"],
    "voices": ["show voices", "what voices do you have", "voice demo"],
    "undo": ["undo that", "undo", "scratch that", "take that back"],
    "never_mind": ["never mind", "cancel", "forget it"],
    "bug": ["report a bug", "that's a bug", "bug, {description}"],
    "answer": {"yes": ["yes", "yeah", "yep"], "no": ["no", "nope"]},
}

ARTISTS = ["the beatles", "beatles", "michael jackson", "queen", "taylor swift",
           "adele", "the rolling stones", "elvis", "abba", "bob marley",
           "fleetwood mac", "coldplay", "jazz", "classical music",
           "eighties music", "the weeknd", "billie eilish", "frank sinatra",
           "led zeppelin", "pink floyd", "madonna", "u2", "nirvana", "oasis",
           "metallica", "bach", "mozart", "kids songs", "christmas music",
           "some rock", "country music", "drake", "ed sheeran", "beyonce"]

BUG_TEXT = ["the music never paused", "it didn't hear me", "the timer is wrong",
            "the light didn't turn off", "it said the wrong thing"]

# Things people say near a unit that are not commands, including some that
# use a command's words, which is what makes rejecting them hard.
NOT_COMMANDS = [
    "the kite is still in the car", "blue stripes", "almost", "the paint is dry",
    "the bus was early", "we took the path by the pond", "another spoon please",
    "what did you try", "I already tried that this morning", "that's not what I said",
    "can you hand me the salt", "dinner's almost ready", "where are my keys",
    "I'll do it later", "did you feed the cat", "we need to leave in ten minutes",
    "the light was on when I came in", "is the oven still on", "turn around",
    "I put it on the counter", "did you add it to the list", "the timer went off earlier",
    "what time do we have to be there", "the weather's been weird lately",
    "show me what you bought", "play with your brother", "stop doing that",
    "next time remember", "never mind what he said", "yes but not now",
    "no I didn't", "that's a nice song", "the last train stops at the airport",
    "I think it's broken again", "who left the fridge open", "how was school today",
    "go brush your teeth", "it's raining outside", "we're out of milk again",
    "I'm going to the store", "call grandma tonight", "the fan is so loud",
    "let me check the recipe", "pass me the remote", "the kids are asleep",
    "what are you watching", "that's too expensive", "I love this part",
    "can you believe it", "hold on a second", "come here and look at this",
    "where did you put the scissors", "the dog needs to go out",
    "I'm not hungry right now", "let's order pizza", "turn left at the light",
    "switch seats with me", "set the table please", "add some salt to the soup",
    "put it on the shelf", "it's almost six", "it takes ten minutes",
    "the shop closes at six", "the shelf is dusty", "the curtains are new",
    "show me your homework", "go to bed", "what's for dinner", "thank you",
    "good morning", "good night", "excuse me", "sorry about that",
    "I'll be right back", "that sounds good", "really", "okay",
]


# The same for a home whose lights are dimmed, blinds opened or thermostats set.
NOT_ADJUSTING = [
    "it's seventy degrees outside", "it was eighty yesterday", "it's too hot in here",
    "I'm cold", "close the door please", "open the window", "can you open this jar",
    "close your eyes", "open your book to page forty", "shut the fridge", "the blinds are dusty",
    "did you close the curtains", "who opened the blinds", "I set it to seventy this morning",
    "preheat the oven to three fifty", "the battery is at forty percent", "it's fifty percent off",
    "I'm about ninety percent sure", "the lights are so bright", "who touched the thermostat",
    "the heat is on already", "raise your hand", "turn the page", "set it down over there",
    "make it quick", "the lamp looks nice", "lower your voice", "it's getting dark outside",
    "the thermostat is broken again", "open the door for your sister", "close the garage",
    "half of it is yours", "it got warmer today", "turn up at six",
]
# The same about the home's own things.
ABOUT = {
    "cover": ["who opened the {device}", "who closed the {device}", "did you close the {device}",
              "the {device} look nice", "I already opened the {device}", "the {device} are stuck",
              "we need to clean the {device}", "I like the {device}"],
    "brightness": ["who left the {device} on", "the {device} is too bright", "I like the {device}",
                   "did you dim the {device}", "the {device} was brighter yesterday",
                   "we need a new bulb for the {device}", "is the {device} on"],
    "climate": ["who touched the {device}", "the {device} is broken", "is the {device} on",
                "did you turn up the {device}", "the {device} says {n}", "it's {n} degrees outside",
                "the {device} was at {n} this morning", "it was {n} yesterday"],
}
# How much of the control practice is no command.
NOT_ADJUSTING_SHARE = 0.16

# "Turn up", "turn off" and the like differ in one short word, and the other practice has
# "on" and "off" many times over. This much of the control practice is only these four,
# "up" the most often, because it is the one taken for "off".
TURNING_SHARE = 0.3
TURNING = {"up": 45, "down": 20, "on": 17, "off": 18}

# An air conditioner turned up is colder to one person and warmer to the next, so
# neither is taught of one: the Show asks for the temperature.
COOLS = {"ac", "conditioner", "conditioning", "cooler"}
# What a thermostat is called that has no name of its own.
THERMOSTAT_WORDS = ["thermostat", "thermostat", "temperature", "ac", "heat"]


def items() -> list[str]:
    catalogue = tomllib.loads(DEPARTMENTS.read_text())["keywords"]
    words = sorted({word for words in catalogue.values() for word in words})
    return words


def duration(rng: random.Random, number: str, unit: str) -> str:
    spoken = rng.choice(SPOKEN_NUMBERS[number])
    if spoken == "a" and unit != "hours":
        spoken = "one"
    unit_word = unit[:-1] if number == "1" else unit
    if spoken == "a":
        return f"an {unit_word}" if unit == "hours" else f"a {unit_word}"
    return f"{spoken} {unit_word}"


def scene_utterance(rng: random.Random) -> tuple[str, dict]:
    """One sentence about a scene or a script, as a switch command.

    "On" and "off" are said about as often, so that the state output is not
    taught that a switch command is mostly "on".
    """
    scene = rng.choice(SCENES)
    kind = rng.choices(["on", "off", "start", "name"], [35, 30, 28, 7])[0]
    # Only a name of several words is a command by itself: "good night".
    if kind == "name" and len(scene.split()) == 1:
        kind = "start"
    said = scene
    if kind != "name" and rng.random() < 0.15 and scene.split()[-1] not in ("scene", "script"):
        said += " scene"
    return (rng.choice(PHRASINGS["scene"][kind]).format(the=rng.choice(["the ", ""]), scene=said),
            {"state": "off" if kind == "off" else "on", "device": scene})


def spoken_number(rng: random.Random, number: str) -> str:
    """'72' as 'seventy two', and '20.5' as 'twenty and a half' or 'twenty point five'."""
    whole, _, half = number.partition(".")
    value = int(whole)
    if value == 100:
        said = rng.choice(["a hundred", "one hundred"])
    elif value < 20:
        said = _UNITS[value]
    else:
        tens = next(word for word, worth in _TENS.items() if worth == value // 10 * 10)
        said = tens if value % 10 == 0 else f"{tens} {_UNITS[value % 10]}"
    return said + (rng.choice([" and a half", " point five"]) if half else "")


def controls_there() -> int:
    return sum(bool(names) for names in (DIMMABLE, COVERS, THERMOSTATS))


def control_utterance(rng: random.Random) -> tuple[str, str, dict]:
    """One sentence that dims a light, opens blinds or sets a thermostat, or that only
    sounds like one: its template, its words and its labels."""
    template = rng.choice([name for name, names in (
        ("brightness", DIMMABLE), ("cover", COVERS), ("climate", THERMOSTATS)) if names])
    if rng.random() < NOT_ADJUSTING_SHARE:
        kind = rng.random()
        if kind < 0.3:
            return "none", rng.choice([said for said in NOT_COMMANDS if said not in SCENES]), {}
        if kind < 0.6:
            return "none", rng.choice(NOT_ADJUSTING), {}
        device = rng.choice({"brightness": DIMMABLE, "cover": COVERS,
                             "climate": THERMOSTATS}[template])
        return "none", rng.choice(ABOUT[template]).format(
            device=device, n=spoken_number(rng, str(rng.randint(40, 99)))), {}
    if template != "cover" and rng.random() < TURNING_SHARE * controls_there() / len(
            [names for names in (DIMMABLE, THERMOSTATS) if names]):
        return turning_utterance(rng)
    the = rng.choice(["the ", "the ", ""])
    if template == "climate":
        return climate_utterance(rng, the)
    # The plain words are said most: "the light", "the blinds".
    names = DIMMABLE if template == "brightness" else COVERS
    plain = [name for name in names if len(name.split()) == 1]
    device = rng.choice(plain if plain and rng.random() < 0.25 else names)
    kind = (rng.choices(["to", "up", "down", "50", "100"], [46, 22, 25, 3, 4])
            if template == "brightness"
            else rng.choices(["to", "open", "close", "50"], [26, 32, 32, 10]))[0]
    level = kind
    number = ""
    if kind == "to":
        # Now and then a number that isn't among the values, for "<other>".
        level = (rng.choice(PERCENT) if rng.random() < 0.9
                 else str(rng.choice([n for n in range(1, 100) if n % 5])))
        number = spoken_number(rng, level)
        if template == "cover" or rng.random() < 0.8:
            number += " percent"
    text = rng.choice(PHRASINGS[template][kind]).format(the=the, device=device, n=number)
    return template, text, {"device": device, "level": level}


def turning_utterance(rng: random.Random) -> tuple[str, str, dict]:
    """A light or a thermostat turned up, down, on or off."""
    word = rng.choices(list(TURNING), list(TURNING.values()))[0]
    # "Thermostat" is among them in every home that has one.
    warm = [name for name in THERMOSTATS if not COOLS.intersection(name.split())]
    lights = DIMMABLE and (not warm or rng.random() < 0.75)
    plain = [name for name in DIMMABLE if len(name.split()) == 1]
    device = (rng.choice(plain if plain and rng.random() < 0.25 else DIMMABLE) if lights
              else rng.choice(warm or ["thermostat"]))
    text = rng.choice(["turn {word} {the}{device}", "turn {the}{device} {word}"]).format(
        word=word, the=rng.choice(["the ", "the ", ""]), device=device)
    if word in ("on", "off"):
        return "switch", text, {"state": word, "device": device}
    return (("brightness", text, {"device": device, "level": word}) if lights
            else ("climate", text, {"device": device, "degrees": word}))


def climate_utterance(rng: random.Random, the: str) -> tuple[str, str, dict]:
    device = "thermostat" if rng.random() < 0.35 else rng.choice(THERMOSTATS)
    said = device
    if device == "thermostat":
        said = rng.choice([word for word in THERMOSTAT_WORDS
                           if word == device or word not in THERMOSTATS])
    cools = bool(COOLS.intersection(said.split()))
    kind = rng.choices(["to", "up", "down", "on", "off"], [56, 13, 13, 7, 11])[0]
    if kind in ("on", "off"):
        if said == "temperature":
            said = device
        text = rng.choice(PHRASINGS["switch"][:4]).format(state=kind, the=the, device=said)
        return "switch", text, {"state": kind, "device": device}
    if kind in ("up", "down") and cools:
        kind = "to"
    if kind == "to":
        values = [value for value in DEGREES if value not in ("up", "down")]
        low, high = int(float(values[0])), int(float(values[-1]))
        value = (rng.choice(values) if rng.random() < 0.93
                 else str(rng.choice([low - 3, low - 2, low - 1, high + 1, high + 2, high + 5])))
        degrees = spoken_number(rng, value) + rng.choice([" degrees", ""])
        phrases = PHRASINGS["climate"]["make" if device == "thermostat" and rng.random() < 0.4
                                       else "to"]
        return ("climate", rng.choice(phrases).format(the=the, device=said, d=degrees),
                {"device": device, "degrees": value})
    if device == "thermostat" and rng.random() < 0.6:
        text = rng.choice(PHRASINGS["climate"]["warmer" if kind == "up" else "cooler"])
    else:
        text = rng.choice(PHRASINGS["climate"][kind]).format(the=the, device=said)
    return "climate", text, {"device": device, "degrees": kind}


def utterance(rng: random.Random, template: str, pool: list[str]) -> tuple[str, dict]:
    """One sentence and its labels for a template."""
    the = rng.choice(["the ", ""])
    if template == "switch":
        room = [word for word in DEVICES if word in ROOM_WORDS]
        if ROOM_WORD_SHARE and room and rng.random() < ROOM_WORD_SHARE:
            device = rng.choice(room)
        else:
            apart = {*SCENES, *COVERS, *THERMOSTATS}
            device = rng.choice([name for name in DEVICES if name not in apart] or DEVICES)
        state = rng.choice(["on", "off"])
        if device in ROOM_WORDS and rng.random() < 0.5:
            phrase = "{device} {state}"
        else:
            phrase = rng.choice(PHRASINGS["switch"][:4])
        if device == "light" and phrase == "{device} {state}":
            device_word = rng.choice(["light", "lights"])
        else:
            device_word = device
        return (phrase.format(state=state, the=the, device=device_word),
                {"state": state, "device": device})
    if template == "timer_set":
        name = rng.choice(TIMER_NAMES[1:]) if rng.random() < 0.3 else ""
        if rng.random() < 0.06:
            phrase = rng.choice([p for p in PHRASINGS["timer_set_bare"]
                                 if name or "{name}" not in p])
            return phrase.format(name=name), {"number": "", "unit": "", "name": name}
        unit = rng.choices(["seconds", "minutes", "hours"], [3, 6, 1])[0]
        number = rng.choice([n for n in SPOKEN_NUMBERS if unit != "hours" or float(n) <= 3])
        if COMMON["duration"] and rng.random() < 0.5:
            number, unit = rng.choice(COMMON["duration"]).split()
        phrases = [p for p in PHRASINGS["timer_set"] if name or "{name}" not in p]
        if name:
            phrases = [p for p in phrases if "{name}" in p]
        text = rng.choice(phrases).format(duration=duration(rng, number, unit), name=name)
        return text, {"number": number, "unit": unit, "name": name}
    if template == "timer_length":
        unit = rng.choice(["seconds", "minutes"])
        number = rng.choice(list(SPOKEN_NUMBERS))
        return (rng.choice(PHRASINGS["timer_length"]).format(
            duration=duration(rng, number, unit)), {"number": number, "unit": unit})
    if template in ("timer_ask", "timer_cancel"):
        name = rng.choice(TIMER_NAMES[1:]) if rng.random() < 0.3 else ""
        phrase = rng.choice(PHRASINGS[template])
        if "{name}" not in phrase:
            name = ""
        return phrase.format(name=f"{name} " if name else ""), {"name": name}
    if template == "list_add":
        weights = HOUSEHOLD.get("list_weights") if LISTS == HOUSEHOLD.get("lists") else None
        lst = rng.choices(LISTS, weights)[0]
        item = (rng.choice(COMMON["item"]) if COMMON["item"] and rng.random() < 0.5
                else rng.choice(pool))
        return (rng.choice(PHRASINGS["list_add"]).format(item=item, list=lst),
                {"list": lst, "item": item})
    if template in ("time_date", "playback", "answer"):
        key = rng.choice(list(PHRASINGS[template]))
        slot = next(iter(TEMPLATES[template]))
        return rng.choice(PHRASINGS[template][key]), {slot: key}
    if template == "weather":
        when = rng.choice(WHEN)
        phrase = rng.choice(PHRASINGS["weather"])
        if "rain" in phrase and when == "now":
            when = "today"
        spoken = "" if when == "now" else when
        return phrase.format(when=spoken).strip(), {"when": when}
    if template == "show":
        destination = rng.choice(DESTINATIONS)
        if destination == "home":
            return rng.choice(["go home", "go to home", "show home",
                               "go to the home screen"]), {"destination": "home"}
        word = destination
        if destination in ("costco", "grocery") and rng.random() < 0.5:
            word = f"{destination} list"
        return (rng.choice(PHRASINGS["show"]).format(destination=word),
                {"destination": destination})
    if template == "play_music":
        query = rng.choice(ARTISTS)
        phrase = rng.choice(PHRASINGS["play_music"])
        if "{query}" not in phrase:
            query = ""
        return phrase.format(query=query), {"query": query}
    if template == "bug":
        text = rng.choice(PHRASINGS["bug"]).format(description=rng.choice(BUG_TEXT))
        return text, {"description": ""}
    if template == "none":
        return rng.choice([said for said in NOT_COMMANDS if said not in SCENES]), {}
    return rng.choice(PHRASINGS[template]), {}


# Things a household puts on a list that the department catalogue does not
# hold, and variants of things it does. Used with --list-only --outside to
# teach the item output when to answer "<other>" and hand the item to a
# transcriber, instead of choosing the nearest thing it knows.
OUTSIDE = [
    "light bulbs", "batteries", "duct tape", "dog treats", "birthday candles",
    "sunscreen", "bug spray", "printer paper", "printer ink", "zip ties",
    "extension cord", "phone charger", "mouse traps",
    "super glue", "wood screws", "paint brushes", "sandpaper", "wd forty",
    "garden hose", "potting soil", "bird seed", "fish food", "kitty litter",
    "lint roller", "shoe polish", "sewing needles", "gift wrap", "greeting cards",
    "stamps", "envelopes", "packing tape", "bubble wrap", "storage bins",
    "hangers", "shower curtain", "bath mat", "night light", "smoke detector",
    "flash drive", "headphones", "reading glasses", "contact solution",
    "band aids", "cough drops", "allergy pills", "vitamin d", "fish oil",
    "melatonin", "eye drops", "nail clippers", "hair ties", "bobby pins",
    "dry shampoo", "face wash", "lip balm", "cotton swabs", "floss picks",
    "mouthwash", "body wash", "hand cream", "deodorant", "razor blades",
    "hot pockets", "pizza rolls", "fruit snacks", "goldfish crackers",
    "pop tarts", "eggo waffles", "frozen burritos", "chicken nuggets",
    "fish sticks", "tater tots", "corn dogs", "pigs in a blanket",
    "string beans", "pea pods", "snap peas", "bean sprouts", "bok choy stems",
    "dragon fruit", "star fruit", "passion fruit", "blood oranges",
    "meyer lemons", "key limes", "pomelo", "lychee", "durian",
    "kimchi", "miso paste", "fish sauce", "oyster sauce", "hoisin sauce",
    "rice paper", "wonton wrappers", "udon noodles", "soba noodles",
    "matcha powder", "chai concentrate", "cold brew", "kombucha",
    "sparkling cider", "root beer", "ginger ale", "tonic water", "club soda",
    "pretzel buns", "brioche buns", "slider buns", "naan bread", "pita chips",
    "veggie straws", "rice crackers", "seaweed snacks", "beef jerky",
    "protein bars", "granola bites", "trail mix bars", "energy drinks",
]
MODIFIERS = ["baby", "mini", "organic", "frozen", "spicy", "smoked", "zero sugar",
             "sugar free", "whole wheat", "gluten free", "sliced", "shredded",
             "low fat", "family size", "extra large", "honey", "vanilla",
             "strawberry", "unsweetened", "roasted"]


def plural(word: str) -> str:
    """A spoken plural for a catalogue item, which the catalogue keeps singular."""
    last = word.split()[-1]
    if last.endswith(("s", "x", "ch", "sh", "o")):
        last += "es"
    elif last.endswith("y") and last[-2:-1] not in "aeiou":
        last = last[:-1] + "ies"
    else:
        last += "s"
    return " ".join(word.split()[:-1] + [last])


# How many of each, roughly in proportion to how much there is to learn: the
# timer and switch templates have the most slot values.
MIX = {"switch": 14, "timer_set": 22, "timer_length": 4, "timer_ask": 2,
       "timer_cancel": 2, "list_add": 10, "time_date": 3, "weather": 4,
       "show": 4, "playback": 5, "play_music": 4, "voices": 2, "undo": 2,
       "never_mind": 2, "bug": 2, "answer": 2, "none": 12, "silence": 3}


def room(rng: np.random.Generator, samples: np.ndarray) -> np.ndarray:
    """A random room, distance, level and noise floor around one utterance."""
    rt60 = rng.uniform(0.15, 0.6)
    drr = rng.uniform(2.0, 12.0)
    length = int(RATE * rt60 * 1.5)
    times = np.arange(length) / RATE
    tail = rng.normal(0.0, 1.0, length) * np.exp(-6.908 * times / rt60)
    tail[:int(RATE * 0.003)] = 0.0
    tail *= math.sqrt(10 ** (-drr / 10.0) / max(1e-12, (tail ** 2).sum()))
    impulse = np.zeros(length)
    impulse[0] = 1.0
    wet = np.convolve(samples, impulse + tail)[:len(samples)]
    wet = apply_magnitude(wet, COLOURATION_DB)
    level = np.percentile(frame_levels(wet), 90)
    target = rng.uniform(-70.0, -52.0)
    wet *= 32768.0 * 10 ** (target / 20.0) / max(1e-9, level)
    white = rng.normal(0.0, 1.0, len(wet))
    noise = apply_magnitude(white, NOISE_SPECTRUM_DB)
    noise *= 32768.0 * 10 ** (rng.uniform(-86.0, -72.0) / 20.0) / max(
        1e-12, math.sqrt(float((noise ** 2).mean())))
    return np.clip(np.rint(wet + noise), -32768, 32767).astype(np.int16)


_VOICES: dict[str, object] = {}


def _one_thread() -> None:
    """Hold each worker to one processor thread at the lowest priority.

    onnxruntime sizes its own thread pool to the machine, so eight workers each
    starting a pool as wide as the machine spend their time fighting each other:
    forty sentences took nine minutes that way. One thread per worker, and the
    worker count deciding how much of the machine the run takes, is both faster
    and leaves the rest of the machine to whoever is using it.
    """
    import os

    import onnxruntime

    if hasattr(os, "nice"):
        os.nice(19)
    else:
        # Windows has no nice(); the idle priority class is its lowest.
        import ctypes
        kernel = ctypes.windll.kernel32
        kernel.SetPriorityClass(kernel.GetCurrentProcess(), 0x40)
    original = onnxruntime.InferenceSession

    def single(path, sess_options=None, *args, **kwargs):
        options = sess_options or onnxruntime.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        return original(path, options, *args, **kwargs)

    onnxruntime.InferenceSession = single


def _voice(path: str):
    if path not in _VOICES:
        from piper import PiperVoice
        _VOICES[path] = PiperVoice.load(path)
    return _VOICES[path]


def speak(job: dict) -> dict:
    from piper import SynthesisConfig
    rng = np.random.default_rng(job["seed"])
    if not job["voice"]:
        pcm = np.zeros(int(RATE * rng.uniform(1.5, 3.5)))
    else:
        voice = _voice(job["voice"])
        config = SynthesisConfig(speaker_id=job["speaker"],
                                 length_scale=float(rng.uniform(0.8, 1.25)),
                                 noise_scale=float(rng.uniform(0.4, 0.9)),
                                 noise_w_scale=float(rng.uniform(0.5, 1.0)))
        audio, rate = bytearray(), RATE
        for chunk in voice.synthesize(job["text"], syn_config=config):
            audio += chunk.audio_int16_bytes
            rate = chunk.sample_rate
        speech = np.frombuffer(resample(bytes(audio), rate), np.int16).astype(np.float64)
        lead = np.zeros(int(RATE * rng.uniform(0.15, 0.8)))
        tail = np.zeros(int(RATE * rng.uniform(0.3, 1.0)))
        pcm = np.concatenate([lead, speech, tail])
    out = room(rng, pcm)
    path = Path(job["out"]) / "clips" / f"{job['clip']}"
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(RATE)
        writer.writeframes(out.tobytes())
    return {key: job[key] for key in ("clip", "template", "slots", "text")} | {
        "voice": Path(job["voice"]).stem if job["voice"] else "", "speaker": job["speaker"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--voices", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--count", type=int, default=20000)
    parser.add_argument("--seed", type=int, default=20261004)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--items", type=Path, action="append", default=[],
                        help="a templates.jsonl whose list items join the pool")
    parser.add_argument("--exclude", type=Path, action="append", default=[],
                        help="a test corpus's templates.jsonl whose list items must "
                             "not appear among the --outside items")
    parser.add_argument("--outside", action="store_true",
                        help="with --list-only: items outside the household vocabulary "
                             "instead, which the item output should answer \"<other>\" to")
    parser.add_argument("--names", type=Path,
                        help="a household's names file (tools/show_settings.py --names): "
                             "its device and list names replace the defaults, and its "
                             "to-do items join the pool and are the common items")
    parser.add_argument("--list-only", action="store_true",
                        help="only list additions, with every item of the household "
                             "vocabulary equally often, said singular or plural: the "
                             "training set for choosing the item itself")
    parser.add_argument("--scenes-only", action="store_true",
                        help="only commands that start the scenes and scripts in --names. A set "
                             "of its own, so that the other commands keep all their practice")
    parser.add_argument("--controls-only", action="store_true",
                        help="only commands that dim the lights, open the blinds and set the "
                             "thermostats in --names, likewise a set of its own")
    arguments = parser.parse_args()

    rng = random.Random(arguments.seed)
    pool = items()
    labelled = []
    for path in arguments.items:
        labelled += [json.loads(line) for line in path.read_text().splitlines()]
    household_items: list[str] = []
    if arguments.names:
        global ROOM_WORD_SHARE
        ROOM_WORD_SHARE = 0.2
        household_items = use_names(arguments.names).get("items") or []
        labelled += item_rows(household_items)
    pool += [row["slots"]["item"] for row in labelled if row["template"] == "list_add"]
    # A household with no recorded commands has no durations of its own, so it
    # gets the general ones.
    COMMON["duration"] = frequent(labelled, "timer_set", duration_of) or DEFAULT_DURATIONS
    COMMON["item"] = ([] if arguments.list_only
                      else household_items or frequent(labelled, "list_add", "item"))
    if arguments.scenes_only and not SCENES:
        raise SystemExit("--names has no scenes or scripts")
    if arguments.controls_only and not (DIMMABLE or COVERS or THERMOSTATS):
        raise SystemExit("--names has no light to dim, no blinds and no thermostat")
    voices = []
    for path in sorted(arguments.voices.glob("*.onnx")):
        speakers = json.loads(path.with_suffix(".onnx.json").read_text()).get("num_speakers", 1)
        voices.append((str(path), speakers))
    (arguments.out / "clips").mkdir(parents=True, exist_ok=True)

    names, weights = list(MIX), list(MIX.values())
    vocabulary = item_vocabulary(labelled) if arguments.list_only else []
    if arguments.outside:
        from template_labels import item_key
        known = set(vocabulary)
        catalogue_words = [w for w in vocabulary if len(w.split()) == 1]
        # Nothing a test corpus holds may be trained on, so every item in the
        # --exclude files is left out, whatever form it takes here.
        excluded = set()
        for path in arguments.exclude:
            for line in path.read_text().splitlines():
                row = json.loads(line)
                if row["template"] == "list_add":
                    excluded.add(item_key(row["slots"]["item"]))
        known |= excluded
        outside = [o for o in OUTSIDE if item_key(o) not in known]
        outside += [f"{m} {plural(w) if rng.random() < 0.5 else w}"
                    for m in MODIFIERS for w in rng.sample(catalogue_words, 12)]
        vocabulary = sorted({o for o in outside if item_key(o) not in known})
        print(f"{len(vocabulary)} items outside the vocabulary")
    jobs = []
    for index in range(arguments.count):
        template = ("switch" if arguments.scenes_only else "list_add" if arguments.list_only
                    else rng.choices(names, weights)[0])
        voice, speakers = rng.choice(voices)
        # The multi-speaker voices hold most of the speakers, so they are
        # drawn in proportion to how many they hold, up to a cap.
        if rng.random() < 0.6:
            voice, speakers = max(voices, key=lambda v: v[1]) if rng.random() < 0.5 \
                else rng.choice([v for v in voices if v[1] > 1])
        speaker = rng.randrange(speakers) if speakers > 1 else None
        if arguments.scenes_only:
            text, slots = scene_utterance(rng)
        elif arguments.controls_only:
            template, text, slots = control_utterance(rng)
        elif arguments.list_only:
            item = vocabulary[index % len(vocabulary)]
            if not arguments.outside and len(item.split()) <= 2 and rng.random() < 0.5:
                item = plural(item)
            text, slots = utterance(rng, template, [item])
        else:
            text, slots = ("", {}) if template == "silence" else utterance(rng, template, pool)
        jobs.append({"clip": f"synth-{index:06d}.wav",
                     "template": "none" if template == "silence" else template,
                     "slots": slots, "text": text,
                     "voice": "" if template == "silence" else voice,
                     "speaker": speaker, "seed": arguments.seed + index,
                     "out": str(arguments.out)})
    (arguments.out / "common.json").write_text(json.dumps(COMMON, indent=1) + "\n")
    with Pool(arguments.workers, initializer=_one_thread) as workers:
        rows = workers.map(speak, jobs, chunksize=4)
    with (arguments.out / "templates.jsonl").open("w") as handle:
        for row in rows:
            handle.write(json.dumps(row | {"category": "synth", "said": row["text"]}) + "\n")
    print(f"{arguments.out}: {len(rows)} utterances")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
