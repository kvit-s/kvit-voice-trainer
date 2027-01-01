#!/usr/bin/env python3
"""A Show's settings for working alone, and the recogniser's names, read from Home Assistant.

Read the settings for a Show from the following Home Assistant data.

- the entities exposed to it (`homeassistant/expose_entity/list`);
- each one's name and spoken aliases (`config/entity_registry/get_entries`),
  where an alias of None is Home Assistant's way of saying the entity's own
  name counts as well;
- the rooms (`config/area_registry/list`) and the room each entity is in, its
  own or its device's;
- the to-do lists and every item on them, ticked off or not.

It writes the settings block for a Show in one room, and with `--names` the
names the recogniser's training reads: every device name in the house, every
list name, every to-do item and every room.

The rules, each of which `tools/test_show_settings.py` holds it to:

- A device is a light, switch, fan or input boolean exposed to the voice
  assistant that is not a configuration or diagnostic entity. Garage doors,
  hot tubs, sirens and alarms are left out unless `--allow` names them,
  because a misheard command that toggles one is worse than a refusal.
- Its spoken names are its aliases, and its own name where the aliases include
  None or there are none. A name is lower-cased, loses a model number in
  brackets and Meross's " - Main channel", and is dropped when it says nothing
  ("relay", "switch 1"); a registry name that says nothing gives way to the
  friendly name. A name ending in "switch" is also said without it, unless
  another entity already has the shorter name.
- If several rooms share a name, prefer the device in the Show's room.
  Omit ambiguous names when none of those devices are in its room.
- "<room> light" and "<room> lights" are a room's lights, where no entity is
  called that already; "light" and "lights" are the Show's own room's lights,
  and "fan" and "fans" its fans.
- With `--room-only` the Show switches its own room's devices and nothing else.
- A scene or a script exposed to the voice assistant is started by name: "turn on
  movie night". Its names follow the same rules, and a name ending in "scene" or
  "script" is also said without it. One whose name says it opens, unlocks or
  disarms something is left out like a garage door. A device keeps a name both
  have. At most 30 are taken, the Show's own room's first, then those in no
  room, because Philips Hue alone adds a dozen for every room.
- Blinds, curtains, shades, shutters and awnings are opened, closed and set, and
  thermostats are set, by name. A garage door, gate, door or window is never among
  them. A name that doesn't say what it is gets the word: "downstairs" is "downstairs
  thermostat". "<room> blinds" and "<room> thermostat" are those of a room; "blinds"
  and "thermostat" are the Show's own room's, or else the only room's that has any. A
  lamp or a plug keeps a name both have. They are read only from a snapshot that says
  `controls`, because a Show with older software can do nothing with them.
- A list is an exposed to-do entity, under its name and every alias.
- The media player is the one exposed in the Show's room when there is exactly
  one; with several or none it is left empty and the candidates are listed.
- The weather entity is the only one, or with several the one Home Assistant
  sets up itself (Met.no).

Run with the bridge's environment, which has the `websockets` library:

    server/bridge/.venv/bin/python tools/show_settings.py \\
        --token-file ha-token --room kitchen \\
        --names names.json --compare show/app/satellite.conf.example

`--snapshot` keeps what was read in a file and `--from-snapshot` reads one back
instead of asking Home Assistant, which is how the comparisons are repeated
without touching it. Nothing here writes to Home Assistant.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

SWITCHABLE = ("light", "switch", "fan", "input_boolean")

# Started by name rather than switched: Planner.java's STARTED.
STARTED = ("scene", "script")
MOST_STARTED = 30

# Opened, closed or set by name rather than switched: Planner.java's brightness,
# cover and climate commands.
ADJUSTED = ("cover", "climate")
# What a cover of each Home Assistant class is called. Any other class -- garage,
# door, gate, window, damper -- is left out.
COVER_WORDS = {"blind": "blinds", "shade": "shades", "curtain": "curtains",
               "shutter": "shutters", "awning": "awning"}
# Words that say what a cover or a thermostat is, and for a cover without a class
# the class each stands for.
COVER_NOUNS = {"blind": "blind", "blinds": "blind", "shade": "shade", "shades": "shade",
               "curtain": "curtain", "curtains": "curtain", "drape": "curtain",
               "drapes": "curtain", "shutter": "shutter", "shutters": "shutter",
               "awning": "awning", "awnings": "awning"}
COVER_DANGERS = {"garage", "door", "gate", "window"}
CLIMATE_NOUNS = {"thermostat", "ac", "conditioner", "conditioning", "heater", "heating", "heat",
                 "hvac", "climate", "radiator", "boiler", "furnace", "cooler"}

# Words that, on their own or with a number, name nothing a person would say.
SAYS_NOTHING = {"relay", "switch", "socket", "plug", "basic", "main", "channel",
                "light", "lights", "led", "leds", "indicator", "status", "infrared",
                "display", "power", "the", "a"}

# Left out unless allowed, by words in any of the entity's names.
DANGEROUS = ("garage door", "hot tub", "siren", "alarm")

# The same for a scene or a script, by whole words: what a misheard name would do.
DANGEROUS_ACTIONS = {"open", "opens", "unlock", "unlocks", "disarm", "disarms"}

# Left out as a setting of a device rather than a device, by the same test.
# Home Assistant exposes these to its voice assistant like any other switch.
SETTINGS = ("do not disturb", "indicator", "detection", "disarming", "charge",
            "priority", "stream", "motion warning", "infrared")

# Keep a shortened name only when it still identifies a kind of device.
DEVICE_NOUNS = {"light", "lights", "lamp", "fan", "machine", "heater", "filter",
                "pump", "leds", "router", "speaker", "tv"}

# What a person calls the device of a kind in the room they are standing in.
ROOM_WORDS = {"light": ("light", "lights"), "fan": ("fan", "fans")}

# Makers' names, which a fallback to the device's own name brings in.
MAKERS = {"switchbot", "sonoff", "tuya", "meross", "shelly", "tasmota", "lxp"}

# The bridge's own report lists, which a household does not add to by voice.
REPORT_LISTS = ("todo.bugs", "todo.errors")


# --------------------------------------------------------------- reading

def read_home_assistant(url: str, token: str) -> dict:
    """Everything the rules need, as one snapshot. Only reads."""
    from websockets.sync.client import connect

    address = url.rstrip("/").replace("http://", "ws://").replace("https://", "wss://")
    snapshot: dict = {}
    with connect(address + "/api/websocket", max_size=1 << 26) as ws:
        json.loads(ws.recv())
        ws.send(json.dumps({"type": "auth", "access_token": token}))
        if json.loads(ws.recv()).get("type") != "auth_ok":
            raise SystemExit("Home Assistant refused the token")
        counter = [0]

        def ask(message: dict):
            counter[0] += 1
            ws.send(json.dumps(dict(message, id=counter[0])))
            while True:
                reply = json.loads(ws.recv())
                if reply.get("id") == counter[0]:
                    if not reply.get("success", False):
                        raise SystemExit(f"{message['type']} failed: {reply.get('error')}")
                    return reply["result"]

        exposed = ask({"type": "homeassistant/expose_entity/list"})["exposed_entities"]
        snapshot["exposed"] = sorted(entity for entity, assistants in exposed.items()
                                     if assistants.get("conversation"))
        snapshot["areas"] = ask({"type": "config/area_registry/list"})
        snapshot["devices"] = ask({"type": "config/device_registry/list"})
        snapshot["entries"] = ask({"type": "config/entity_registry/get_entries",
                                   "entity_ids": snapshot["exposed"]})
        snapshot["controls"] = True
        snapshot["states"] = {state["entity_id"]: state
                              for state in ask({"type": "get_states"})
                              if state["entity_id"].split(".")[0]
                              in SWITCHABLE + STARTED + ADJUSTED
                              + ("todo", "media_player", "weather")}
        snapshot["weather_platforms"] = {
            entry["entity_id"]: entry["platform"]
            for entry in ask({"type": "config/entity_registry/list"})
            if entry["entity_id"].startswith("weather.")}
        lists = [entity for entity in snapshot["exposed"] if entity.startswith("todo.")]
        snapshot["items"] = {}
        if lists:
            answer = ask({"type": "call_service", "domain": "todo", "service": "get_items",
                          "service_data": {"status": ["needs_action", "completed"]},
                          "target": {"entity_id": lists}, "return_response": True})
            for entity, body in (answer.get("response") or {}).items():
                snapshot["items"][entity] = [item.get("summary", "")
                                             for item in body.get("items", [])]
    return snapshot


# --------------------------------------------------------------- the house

@dataclass
class Entity:
    entity_id: str
    area: str
    names: list[str]          # spoken names of its own
    derived: list[str]        # names said without a trailing "switch"
    usable: bool              # has a name a person would say
    word: str = ""            # what a cover or a thermostat is called: "blinds"
    dimmable: bool = False

    @property
    def domain(self) -> str:
        return self.entity_id.split(".")[0]


@dataclass
class House:
    entities: dict[str, Entity]
    areas: dict[str, str]                        # area id -> spoken name
    lists: dict[str, list[str]]                  # to-do entity -> spoken names
    media_players: dict[str, str]                # entity -> area
    weather: list[str]
    weather_platforms: dict[str, str]
    items: dict[str, list[str]]
    left_out: dict[str, str] = field(default_factory=dict)   # entity -> why
    rooms_of: dict[str, str] = field(default_factory=dict)   # every exposed entity -> area
    started: dict[str, Entity] = field(default_factory=dict)  # scenes and scripts
    degrees: str = "F"        # what the thermostats are set in


def spoken(text: str | None) -> str:
    """A name as somebody says it: lower case, no model number or channel."""
    if not text:
        return ""
    said = text.lower()
    said = re.sub(r"\([^)]*\)", " ", said)
    said = re.sub(r"\s*-\s*main channel\b", " ", said)
    said = said.replace(" - ", " ").replace("_", " ")
    said = re.sub(r"(?<=\w)-(?=\w)", " ", said)
    said = re.sub(r"[^\w' ]", " ", said)
    return re.sub(r"\s+", " ", said).strip()


def says_something(name: str) -> bool:
    """Whether somebody would say this: not only generic words, no maker, no model code."""
    words = name.split()
    if any(word in MAKERS for word in words):
        return False
    if any(re.search(r"\d", word) and re.search(r"[a-z]", word) for word in words):
        return False
    words = [word for word in words if not word.isdigit()]
    return bool(words) and not all(word in SAYS_NOTHING for word in words)


def cover_word(names: list[str], everything: str, device_class: str) -> str:
    """"blinds" for a cover somebody may open by voice, or "" for a garage door and the like."""
    words = everything.split()
    if device_class:
        return COVER_WORDS.get(device_class, "")
    if COVER_DANGERS.intersection(words):
        return ""
    kind = next((COVER_NOUNS[word] for word in words if word in COVER_NOUNS), "")
    return COVER_WORDS.get(kind, "")


def said_as(name: str, domain: str, word: str) -> str:
    """A cover's or a thermostat's name with what it is, where it doesn't say so."""
    nouns = COVER_NOUNS if domain == "cover" else CLIMATE_NOUNS
    return name if any(one in nouns for one in name.split()) else f"{name} {word}"


def build(snapshot: dict, allow: set[str] = frozenset(),
          leave_out: set[str] = frozenset()) -> House:
    devices = {device["id"]: device for device in snapshot["devices"]}
    areas = {area["area_id"]: spoken(area["name"]) for area in snapshot["areas"]}
    entries = snapshot["entries"]
    states = snapshot["states"]

    def area_of(entry: dict) -> str:
        if entry.get("area_id"):
            return entry["area_id"]
        device = devices.get(entry.get("device_id") or "")
        return (device or {}).get("area_id") or ""

    def own_names(entity: str, entry: dict) -> list[str]:
        friendly = (states.get(entity) or {}).get("attributes", {}).get("friendly_name")
        aliases = entry.get("aliases") or []
        names = [spoken(alias) for alias in aliases if alias]
        if None in aliases or not aliases:
            # The name somebody gave it, else the integration's own, else the
            # friendly name, which puts the device's name in front of the
            # entity's and is only worth saying when the entity's is generic.
            name = ""
            for candidate in (entry.get("name"), entry.get("original_name"), friendly):
                name = spoken(candidate)
                if says_something(name):
                    break
            names.append(name)
        unique: list[str] = []
        for name in names:
            if says_something(name) and name not in unique:
                unique.append(name)
        return unique

    house = House(entities={}, areas=areas, lists={}, media_players={}, weather=[],
                  weather_platforms=snapshot.get("weather_platforms", {}),
                  items=snapshot.get("items", {}))
    for entity in snapshot["exposed"]:
        entry = entries.get(entity) or {}
        domain = entity.split(".")[0]
        house.rooms_of[entity] = area_of(entry)
        if entity in leave_out:
            house.left_out[entity] = "left out by --leave-out"
            continue
        if domain == "todo":
            if entity in REPORT_LISTS and entity not in allow:
                house.left_out[entity] = "the bridge's own report list"
                continue
            house.lists[entity] = own_names(entity, entry)
            continue
        if domain == "media_player":
            house.media_players[entity] = area_of(entry)
            continue
        if domain not in SWITCHABLE + STARTED + (ADJUSTED if snapshot.get("controls") else ()):
            continue
        if entry.get("entity_category") or entry.get("hidden_by") or entry.get("disabled_by"):
            continue
        names = own_names(entity, entry)
        about = (states.get(entity) or {}).get("attributes") or {}
        everything = " ".join(names + [spoken((states.get(entity) or {})
                                              .get("attributes", {}).get("friendly_name"))])
        danger = next((word for word in DANGEROUS if word in everything), "")
        if danger and entity not in allow:
            house.left_out[entity] = (f"dangerous to switch by mistake ({danger}); "
                                      f"allow it with --allow {entity}")
            continue
        if domain in STARTED:
            action = next((word for word in everything.split() if word in DANGEROUS_ACTIONS), "")
            if action and entity not in allow:
                house.left_out[entity] = (f"dangerous to start by mistake ({action}); "
                                          f"allow it with --allow {entity}")
                continue
            derived = [shorter for name in names for kind in STARTED
                       if name.endswith(f" {kind}")
                       and says_something(shorter := name[: -len(kind) - 1])]
            house.started[entity] = Entity(entity, area_of(entry), names, derived, bool(names))
            continue
        setting = next((word for word in SETTINGS if word in everything), "")
        if setting and entity not in allow:
            house.left_out[entity] = f"a device's setting ({setting}), not a device"
            continue
        if domain in ADJUSTED:
            word = "thermostat"
            if domain == "cover":
                word = cover_word(names, everything, about.get("device_class")
                                  or entry.get("device_class")
                                  or entry.get("original_device_class") or "")
                if not word:
                    house.left_out[entity] = "not known to be blinds, a curtain, a shade, shutters or an awning"
                    continue
            elif (about.get("max_temp") or 100) <= 50:
                house.degrees = "C"
            names = list(dict.fromkeys(said_as(name, domain, word) for name in names))
            house.entities[entity] = Entity(entity, area_of(entry), names, [], bool(names), word)
            continue
        derived = [shorter for shorter in (name[: -len(" switch")] for name in names
                                           if name.endswith(" switch"))
                   if shorter.split() and shorter.split()[-1] in DEVICE_NOUNS]
        house.entities[entity] = Entity(
            entity, area_of(entry), names, derived, bool(names),
            dimmable=bool(snapshot.get("controls") and domain == "light" and set(
                about.get("supported_color_modes") or []) - {"onoff", "unknown"}))
    house.weather = sorted(entity for entity in states if entity.startswith("weather."))
    return house


# --------------------------------------------------------------- the rules

def devices_for(house: House, room: str, room_only: bool) -> tuple[dict[str, list[str]], list[str]]:
    """Device name -> entities for a Show in *room*, and notes on what was left out."""
    notes: list[str] = []
    candidates = {entity: one for entity, one in house.entities.items()
                  if one.usable and (not room_only or one.area == room)}
    claimed: dict[str, set[str]] = {}
    adjusted = {entity: one for entity, one in candidates.items() if one.domain in ADJUSTED}
    for entity, one in candidates.items():
        if entity not in adjusted:
            for name in one.names:
                claimed.setdefault(name, set()).add(entity)
    for entity, one in candidates.items():
        for name in one.derived:
            if name not in claimed:
                claimed[name] = {entity}
            elif all(name in candidates[other].derived for other in claimed[name]):
                claimed[name].add(entity)

    def lights_in(area: str) -> set[str]:
        return {entity for entity, one in candidates.items()
                if one.area == area and one.domain == "light"}

    for area, area_name in house.areas.items():
        if room_only and area != room:
            continue
        lights = lights_in(area)
        if not lights or not area_name:
            continue
        for name in (f"{area_name} light", f"{area_name} lights"):
            if name not in claimed:
                claimed[name] = set(lights)
    for domain, words in ROOM_WORDS.items():
        here = {entity for entity, one in candidates.items()
                if one.area == room and one.domain == domain} if room else set()
        if here:
            for name in words:
                claimed[name] = here

    for name, entities in adjusted_names(house, adjusted, room).items():
        claimed.setdefault(name, entities)

    devices: dict[str, list[str]] = {}
    for name in sorted(claimed):
        entities = claimed[name]
        rooms = {candidates[entity].area for entity in entities}
        if len(rooms) > 1:
            mine = {entity for entity in entities if candidates[entity].area == room}
            if not mine:
                notes.append(f"{name!r} is said of devices in several rooms and none in "
                             f"this one ({', '.join(sorted(entities))}), so it is left out")
                continue
            entities = mine
        devices[name] = sorted(entities)
    return devices, notes


def adjusted_names(house: House, adjusted: dict[str, Entity], room: str) -> dict[str, set[str]]:
    """Every name the covers and thermostats go by for a Show in *room*."""
    claimed: dict[str, set[str]] = {}
    for entity, one in adjusted.items():
        for name in one.names:
            claimed.setdefault(name, set()).add(entity)
    by_word: dict[str, dict[str, set[str]]] = {}
    for entity, one in adjusted.items():
        by_word.setdefault(one.word, {}).setdefault(one.area, set()).add(entity)
    for word, by_area in by_word.items():
        for area, entities in by_area.items():
            if house.areas.get(area):
                claimed.setdefault(f"{house.areas[area]} {word}", entities)
        if room and room in by_area:
            claimed[word] = by_area[room]
        elif len(by_area) == 1:
            claimed.setdefault(word, next(iter(by_area.values())))
    return claimed


def scenes_for(house: House, room: str, room_only: bool) -> tuple[dict[str, list[str]], list[str]]:
    """Scene and script name -> entities for a Show in *room*, and notes on what was left out."""
    notes: list[str] = []
    taken = set(devices_for(house, room, room_only)[0])
    claimed: dict[str, set[str]] = {}
    for which in ("names", "derived"):
        for entity, one in house.started.items():
            if room_only and one.area != room:
                continue
            for name in getattr(one, which):
                if name in taken:
                    notes.append(f"{entity} as {name!r}, which is a device's name")
                elif which == "names" or name not in claimed or claimed[name] == {entity}:
                    claimed.setdefault(name, set()).add(entity)

    def nearness(entity: str) -> int:
        area = house.started[entity].area
        return 0 if area == room else 1 if not area else 2

    chosen: dict[str, str] = {}
    for name, entities in claimed.items():
        nearest = min(nearness(entity) for entity in entities)
        mine = [entity for entity in entities if nearness(entity) == nearest]
        if len(mine) > 1:
            notes.append(f"{name!r} is the name of several scenes or scripts "
                         f"({', '.join(sorted(mine))}), so it is left out")
            continue
        chosen[name] = mine[0]
    entities = sorted(set(chosen.values()), key=lambda entity: (nearness(entity), entity))
    for entity in entities[MOST_STARTED:]:
        notes.append(f"{entity}, past the {MOST_STARTED} scenes and scripts a Show takes")
    kept = set(entities[:MOST_STARTED])
    return {name: [chosen[name]] for name in sorted(chosen) if chosen[name] in kept}, notes


def lists_for(house: House) -> dict[str, str]:
    names: dict[str, str] = {}
    for entity, spoken_names in sorted(house.lists.items()):
        for name in spoken_names:
            names.setdefault(name, entity)
    return names


def media_player_for(house: House, room: str) -> tuple[str, list[str]]:
    here = sorted(entity for entity, area in house.media_players.items() if area == room)
    return (here[0] if len(here) == 1 else ""), here


def weather_for(house: House) -> str:
    if len(house.weather) == 1:
        return house.weather[0]
    met = [entity for entity in house.weather if house.weather_platforms.get(entity) == "met"]
    return (met or house.weather or [""])[0]


def names_for_training(house: House, room: str = "", room_only: bool = False) -> dict:
    """What the recogniser's training reads: every name in the house.

    Scenes and scripts are the ones a Show in *room* takes. They are among the
    devices too, since "turn on movie night" is recognised as "turn on the lamp" is.
    """
    # Every name any Show in the house could be given: each room's, and the
    # words for the light and the fan of the room a Show is in.
    devices = {name for one in house.entities.values() for name in one.names + one.derived}
    for area in house.areas:
        devices |= set(devices_for(house, area, False)[0])
    devices |= {word for words in ROOM_WORDS.values() for word in words}
    # What each name could stand for, in any of the rooms.
    meant: dict[str, set[str]] = {}
    for area in [*house.areas, room]:
        for name, entities in devices_for(house, area, False)[0].items():
            meant.setdefault(name, set()).update(entities)
    words = {one.word for one in house.entities.values() if one.usable and one.word}
    devices |= words | set(meant)

    def of_domain(domain: str) -> list[str]:
        named = {name for name, entities in meant.items()
                 if any(entity.startswith(domain + ".") for entity in entities)}
        return sorted(named | {one.word for one in house.entities.values()
                               if one.usable and one.domain == domain and one.word not in meant})
    items: list[str] = []
    for entity in sorted(house.items):
        if entity not in house.lists:
            continue
        for summary in house.items[entity]:
            item = spoken(summary)
            if item and not summary.strip().startswith("---") and item not in items:
                items.append(item)
    scenes = [name for name in scenes_for(house, room, room_only)[0] if name not in devices]
    return {"devices": sorted(devices | set(scenes)),
            "scenes": scenes,
            "dimmable": sorted(name for name, entities in meant.items()
                               if any(house.entities[entity].dimmable for entity in entities)),
            "covers": of_domain("cover"),
            "thermostats": of_domain("climate"),
            "degrees": house.degrees,
            "lists": sorted(lists_for(house)),
            "items": sorted(items),
            "rooms": sorted(name for name in house.areas.values() if name)}


# --------------------------------------------------------------- writing

def pairs(mapping: dict[str, object]) -> str:
    """`a=x | b=y, z`, wrapped the way satellite.conf.example writes it."""
    parts = []
    for name, value in mapping.items():
        value = ", ".join(value) if isinstance(value, list) else value
        parts.append(f"{name}={value}")
    lines, line = [], ""
    for part in parts:
        piece = part if not line else " | " + part
        if line and len(line) + len(piece) > 90:
            lines.append(line + " \\")
            line = "    | " + part
        else:
            line += piece
    lines.append(line)
    return "\n".join(lines)


def settings_block(house: House, room: str, room_only: bool) -> str:
    devices, notes = devices_for(house, room, room_only)
    scenes, more = scenes_for(house, room, room_only)
    devices, notes = devices | scenes, notes + more
    player, players = media_player_for(house, room)
    out = [f"# Generated by tools/show_settings.py for a Show in {house.areas.get(room, room)!r}"
           + (", switching that room's devices only." if room_only else "."),
           ""]
    for entity, why in sorted(house.left_out.items()):
        if not room_only or house.rooms_of.get(entity) == room or entity.startswith("todo."):
            out.append(f"# left out: {entity}, {why}")
    for note in notes:
        out.append(f"# left out: {note}")
    if len(players) > 1:
        out.append(f"# several media players in this room, so none is chosen: {', '.join(players)}")
    out += ["", "alone_devices = " + pairs(devices), "",
            "alone_lists = " + pairs(lists_for(house)), "",
            f"alone_media_player = {player}",
            f"alone_weather = {weather_for(house)}"]
    return "\n".join(out) + "\n"


# --------------------------------------------------------------- comparing

def read_conf(text: str) -> dict[str, str]:
    """`key = value` lines of a satellite.conf, with backslash continuations."""
    joined = re.sub(r"\\\n\s*", " ", text)
    values = {}
    for line in joined.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def read_pairs(value: str) -> dict[str, list[str]]:
    out = {}
    for part in value.split("|"):
        if "=" in part:
            name, entities = part.split("=", 1)
            out[name.strip()] = sorted(e.strip() for e in entities.split(",") if e.strip())
    return out


def compare(block: str, written: str) -> list[str]:
    """How a generated block differs from a hand-written satellite.conf."""
    mine, theirs = read_conf(block), read_conf(written)
    lines = []
    for key in ("alone_devices", "alone_lists"):
        a, b = read_pairs(mine.get(key, "")), read_pairs(theirs.get(key, ""))
        for name in sorted(set(a) | set(b)):
            if name not in a:
                lines.append(f"{key}: {name!r} is written by hand as {b[name]} and not generated")
            elif name not in b:
                lines.append(f"{key}: {name!r} is generated as {a[name]} and not written by hand")
            elif a[name] != b[name]:
                lines.append(f"{key}: {name!r} is generated as {a[name]}, written as {b[name]}")
    for key in ("alone_media_player", "alone_weather"):
        if mine.get(key, "") != theirs.get(key, ""):
            lines.append(f"{key}: generated {mine.get(key, '')!r}, written {theirs.get(key, '')!r}")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    household = Path(__file__).with_name("household.json")
    parser.add_argument("--url", default=json.loads(household.read_text()).get(
        "home_assistant", "http://homeassistant.local:8123") if household.exists()
        else "http://homeassistant.local:8123")
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--from-snapshot", type=Path,
                        help="read a snapshot written with --snapshot instead of asking")
    parser.add_argument("--snapshot", type=Path, help="keep what was read in this file")
    parser.add_argument("--room", required=True,
                        help="the Show's room, by area id or name")
    parser.add_argument("--room-only", action="store_true",
                        help="switch that room's devices and nothing else")
    parser.add_argument("--allow", action="append", default=[],
                        help="an entity left out by default that this Show may switch")
    parser.add_argument("--leave-out", action="append", default=[],
                        help="an entity this Show must not use")
    parser.add_argument("--names", type=Path, help="write the training's names here")
    parser.add_argument("--compare", type=Path,
                        help="a satellite.conf to compare the generated block with")
    arguments = parser.parse_args()

    if arguments.from_snapshot:
        snapshot = json.loads(arguments.from_snapshot.read_text())
    else:
        if not arguments.token_file:
            parser.error("--token-file is needed to ask Home Assistant")
        snapshot = read_home_assistant(arguments.url,
                                       arguments.token_file.read_text().strip())
    if arguments.snapshot:
        arguments.snapshot.write_text(json.dumps(snapshot, indent=1))

    house = build(snapshot, set(arguments.allow), set(arguments.leave_out))
    room = arguments.room
    if room not in house.areas:
        by_name = {name: area for area, name in house.areas.items()}
        room = by_name.get(spoken(room), "")
        if not room:
            parser.error(f"no room called {arguments.room!r}; the rooms are "
                         + ", ".join(sorted(house.areas)))
    block = settings_block(house, room, arguments.room_only)
    sys.stdout.write(block)
    if arguments.names:
        arguments.names.write_text(json.dumps(names_for_training(
            house, room, arguments.room_only), indent=1) + "\n")
    if arguments.compare:
        differences = compare(block, arguments.compare.read_text())
        print(f"\n# against {arguments.compare}: "
              f"{len(differences) or 'no'} difference{'s' if len(differences) != 1 else ''}")
        for line in differences:
            print("#   " + line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
