#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["piper-tts>=1.3", "onnxruntime>=1.20", "soxr>=1.0", "numpy>=2.0"]
# ///
"""Build the distributable benchmark recording set, from synthesised speech.

Why this exists
---------------
The install benchmark decides which speech module a buyer's machine can run by
transcribing a fixed recording and scoring the result. Until now the only
recording was `data/sk-recording-session-20260813`, which is four minutes of one
household resident speaking into an Echo. It cannot be given to strangers: it is
a person's voice, and its prompts name members of the household and the rooms of
their house. It is also too small to measure with -- two word errors in
sixty-five scored words puts a 95% interval of roughly 1% to 10% around its
famous 2.8%, so it can tell you that a change made things worse, which is what a
regression set is for, and it cannot tell you whether a candidate module sits at
2.8% or at 6%, which is what the install benchmark has to decide.

This tool builds the replacement: a hundred sentences spoken by four Piper
voices, written into the same three-file shape `tools/transcription_matrix.py`
already reads (`.raw`, `.index`, `.reference`), so the benchmark and the matrix
score it with no new code. It is generated rather than committed, because the
audio is about 25 MB and reproducing it exactly costs ninety seconds.

    ./make_test_set.py                       # write data/product-test-set/product-v1.*
    ./make_test_set.py --dry-run             # the plan and the arithmetic, no audio
    ./make_test_set.py --check               # re-verify an existing set against its manifest
    ./make_test_set.py --wyoming 192.168.1.20:10200      # synthesise through a running Piper

Reproducibility
---------------
Piper is a VITS model and samples noise inside the flow decoder, so two
synthesis runs of one sentence differ in their bytes. `onnxruntime.set_seed()`
called before the voice is loaded makes the whole run deterministic instead:
the same tool, the same piper-tts and onnxruntime versions and the same voice
files reproduce the `.raw` byte for byte, which the manifest's sha256 checks.
That matters because the set is regenerated rather than shipped, and two people
comparing word error rates have to have measured the same audio.

The `--wyoming` path cannot be seeded -- the seed would have to be set inside
somebody else's server process -- so it reproduces the words and roughly the
timings but not the bytes. It is there for a machine that has Piper running and
cannot install packages, and the manifest records which path produced the set.

What synthesised speech does not test
-------------------------------------
Half the set is put through a simulated room, described at length below, which
covers reverberation, distance and a noise floor. Three things it still does not
cover, and no amount of extra sentences puts them there:

  * A person's prosody. Piper's hesitations do not exist, its stresses are
    regular, and it never trails off, restarts a sentence, or says "umm" in the
    middle of a shopping list -- which the household recording does, in the one
    window nobody could reconstruct.
  * The Echo's own signal processing. The colouration measured below is the
    magnitude response of that path, not its beamformer, its automatic gain or
    its echo canceller, all of which behave differently on speech than on a
    filter's idea of speech.
  * Anything competing. A television, a dishwasher and a second conversation are
    the noises that actually break a home assistant, and none is in here.

The consequence is specific rather than general, and it was measured rather than
assumed. On the household recording `large-v3-turbo` scores 3.1% and `small`
scores 30.8%, a factor of ten. On this set, at every difficulty setting tried,
the same two sit within a factor of two of each other -- the ordering holds,
the spread does not. So the set ranks modules, and a threshold expressed as an
absolute word error rate carried over from the household numbers would pass a
module the household finds unusable. `docs/testing.md` records the validation
run and what the benchmark has to do about it.

Pronunciation is a fourth, narrower gap. Piper phonemises through espeak, so an
awkward pantry word like "gochujang" is spoken as espeak imagines it rather than
as anybody says it. A few such words are in the list group on purpose, because
biasing a decoder towards a household's vocabulary is a real feature and
something has to exercise it, but a module that does badly on those words alone
has failed espeak's pronunciation rather than the buyer's.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import socket
import sys
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

import numpy as np
import soxr

RATE, WIDTH, CHANNELS = 16000, 2, 1

# Piper samples noise per utterance; seeding onnxruntime before the session is
# created is what makes a whole run reproducible. The value is arbitrary and
# recorded in the manifest so a regeneration cannot quietly use another.
SEED = 20260815

# The shape of each window, in seconds. The lead-in matches the bridge's own
# `turn.lead_in_ms` of 250 ms so a module sees a window shaped like the ones the
# bridge really sends it, and the tail exists because a clip that stops at the
# final sample makes some recognisers cut the last word (`docs/testing.md`
# records the same lesson from the bench tools starving the keyword detector).
LEAD_IN_S, TAIL_S, GAP_S = 0.25, 0.40, 0.50

# Four voices, two accents, both genders. The set has to be more than one voice
# or it measures one voice, and `en_US-lessac-medium` is kept in it because it
# is what the reference installation synthesises with and what `bench.py` and
# `vocab_check.py` have always spoken, so a result here is comparable with
# theirs. `en_GB-alan-medium` is the one the reference installation's tuning
# has never seen, which is the point of including it.
VOICES = [
    "en_US-lessac-medium",
    "en_US-ryan-medium",
    "en_US-amy-medium",
    "en_GB-alan-medium",
]

# How many of the four voices speak each sentence. Two, assigned round-robin, so
# every sentence is heard in two voices and every voice speaks half the set. All
# four would not double the statistical strength -- the same words in another
# voice is a correlated sample, not an independent one -- and it would double
# both the synthesis time and the graphics-card time each benchmark run costs.
VOICES_PER_SENTENCE = 2

# --------------------------------------------------------------------------
# The two conditions, and the measurement that forced the second one.
#
# The first version of this set was clean synthesised speech and nothing else,
# and it failed its own validation: faster-whisper `large-v3-turbo`, the same
# model quantised to int8_float16, and `small` all scored 1.0% word error on it,
# while on the household recording the same three configurations score 3.1%,
# 6.2% and 30.8%. A set that cannot tell a model the household finds unusable
# from the one it runs cannot choose a module for a buyer.
#
# Measuring the two recordings said why, in one number. Frame levels, speech at
# the ninetieth percentile against the noise floor at the median:
#
#            speech p90     noise p50     difference   peak sample
#   house      -62.8 dBFS    -70.0 dBFS      7.2 dB       -42.0 dBFS
#   clean set  -11.7 dBFS    -49.7 dBFS     45.2 dB        -5.9 dBFS
#
# Isolating the stages of the chain that follows says the damage is not in any
# one of them. Over fifty utterances, `large-v3-turbo` scores 1.2% with only the
# reverberation, 1.2% with only the microphone colouration, 0.9% with only the
# level drop, 5.6% with the level drop and a noise floor, and 33.3% with all of
# them -- so it is the combination, and mostly the noise floor arriving after
# the colouration has already taken 15 dB out of the top of the speech.
#
# The Echo's processed stream is about fifty decibels below full scale and sits
# roughly seven decibels above its own noise floor. `small` does not fail on the
# household recording because those words are hard; it fails because that signal
# is quiet, reverberant and noisy. None of that is in synthesised speech, and no
# amount of extra sentences puts it there.
#
# So half the set is spoken into a simulated room. Each sentence is heard twice:
# once clean, once through reverberation, the Echo's measured microphone
# colouration, a level drawn from the range the household recording actually
# shows, and a noise floor at the level and spectrum measured from the windows
# where nobody spoke. Voices rotate across both conditions, so condition is not
# confounded with voice, and each condition carries 682 scored words, which is
# above the 630 the size argument below asks for.
#
# Say what this is and is not. It is a simulation whose parameters are measured
# from one recording in one room, so it reproduces the *kind* of difficulty a
# room adds and it is not that room. The colouration is the more transferable
# half, because every unit is the same hardware with the same microphone array
# and the same automatic gain, and the reverberation is the less transferable
# half, because it is a generic shoebox rather than anybody's kitchen. Numbers
# measured in the room condition are a ranking, not a prediction of what a buyer
# will see.
# --------------------------------------------------------------------------

# A reverberation time of 0.3 s and a direct-to-reverberant ratio of 9 dB: a
# furnished room of ordinary size with the talker a couple of metres from the
# unit. Neither is measured from the household's room -- no impulse response of
# it exists -- so they are stated as the generic values they are.
ROOM_RT60_S = 0.30
ROOM_DRR_DB = 9.0

# The speech level is measured: the range of per-window ninetieth-percentile
# frame levels across the household recording's fifteen spoken windows, which
# spans the session's near and far positions, and each degraded utterance is
# placed somewhere in it.
SPEECH_LEVEL_DBFS = (-68.0, -58.5)

# The noise level is *not* the measured one, and the difference is the most
# interesting thing this file has to record.
#
# Measured, the household recording's noise floor sits at -70 dBFS, about seven
# decibels under its speech. Building the room condition with that number
# produced audio on which `large-v3-turbo` scored 37.5% word error, against the
# 3.1% it scores on the recording the number came from. A simulation ten times
# harder than the room it was measured in is measuring something else.
#
# What it is measuring is the difference between a residual floor and added
# noise. The Echo's stream has already been through the unit's own beamformer
# and noise suppression, so what remains at -70 dBFS is what four microphones
# could not cancel -- largely uncorrelated with the speech and already partly
# removed from the bands the speech occupies. Gaussian noise laid over a clean
# signal at the same frame level is not that, and it masks speech the real floor
# does not. The frame-level ratio is simply not the quantity that decides how
# hard a recording is.
#
# So the level is set by calibration instead, against the one criterion that can
# be checked: the reference module should score on the room condition roughly
# what it scores on the reference installation's own recording. Sweeping it with
# everything else fixed gave 36.3% at -70 dBFS, 11.7% at -76, 2.0% at -82 and
# 1.2% at -94; -81 dBFS puts `large-v3-turbo` at about 3%, which is where it
# sits at home. Re-running that sweep is what a future change to the chain has
# to do, and `docs/testing.md` records the numbers.
NOISE_LEVEL_DBFS = -81.0

# The magnitude response that turns reverberated Piper into something with the
# household recording's long-term speech spectrum, and the shape of that
# recording's noise floor. Both are third-octave smoothed on a 250 Hz grid --
# the unsmoothed curves have deep notches that are artefacts of nine hundred
# frames of speech, not properties of the microphone path. Derived by
# scratch analysis over the recording's own windows; only these two curves were
# taken from it, never audio.
COLOURATION_HZ = list(range(0, 8001, 250))

# What the Echo's path does to speech, relative to its own 300-3000 Hz average:
# about 6 dB more energy around 500-750 Hz than Piper produces, and 15 dB less
# above 4 kHz. A real voice a couple of metres away is duller than a synthesiser
# is, and the unit's microphone array and gain control are the rest of it.
COLOURATION_DB = [
    -0.5, 2.4, 7.1, 6.5, 2.0, 2.0, 1.5, 0.2, 1.2, -0.9, -6.3,
    -8.5, -8.3, -5.7, -5.7, -9.1, -15.2, -15.7, -16.0, -13.9, -12.2,
    -11.6, -11.3, -8.7, -8.2, -10.3, -13.4, -16.1, -17.7, -13.6, -14.8,
    -14.4, -11.0,
]

# The shape of the room's own noise floor: 27 dB down from 250 Hz to 8 kHz, so
# most of it is rumble rather than hiss. White noise at the same broadband level
# would be a harsher and less realistic test, since a recogniser's features live
# where the speech is.
NOISE_SPECTRUM_DB = [
    10.3, 11.9, 6.5, 5.5, 3.4, 0.6, -0.9, -1.4, -2.0, -2.4, -3.5,
    -5.2, -6.0, -6.3, -6.7, -7.0, -7.0, -7.4, -8.5, -9.8, -10.1,
    -11.3, -11.7, -11.7, -11.5, -11.9, -11.9, -12.2, -13.1, -14.6, -15.1,
    -15.7, -17.0,
]

# --------------------------------------------------------------------------
# The sentences.
#
# The proportions are an estimate, and it is worth saying from what: no usage
# log of the household's assistant survives (the bridge logs to the journal and
# nothing keeps it), so the mix is drawn from the three places that record what
# gets said to this system -- `echo/recording-session.txt`, which is what the
# household was asked to say for the regression recording; the corpora in
# `tools/split_check.py` and `tools/vocab_check.py`, which are the phrasings the
# splitter and the vocabulary prompt were built against; and the capability list
# in `docs/software.md`. Where they disagreed the weight went to home control,
# because that is what the product is sold as.
#
#   control    38%   lights, switches, fans, thermostat, blinds, music transport
#   lists      19%   the phrasing that carries proper nouns and brand names
#   timers     14%   named and unnamed, set and cancelled
#   questions  10%   the short interrogatives, which are answered not acted on
#   open       10%   sentences the assistant was never designed for
#   compound    5%   two commands in one breath, which the splitter cuts
#   short       4%   the interruption words, spoken alone
#
# The open group is deliberately over-weighted relative to how often anybody
# really dictates at a light switch, and it is the group that separates the
# tiers: a constrained-vocabulary module such as Vosk or Speech-to-Phrase is
# competitive on the control group and cannot do the open group at all, and a
# benchmark whose set contained only home-control commands would recommend one
# to a buyer who then discovers it cannot take a shopping list. Scores are
# reported per group as well as overall for the same reason.
#
# Two rules constrain the wording, both from how the scorer works
# (`transcription_matrix.normalise`):
#
#   * No digits in the source text. Numbers are written as words, and only the
#     numbers the scorer's table maps (zero to twelve, fifteen, twenty, thirty)
#     are used, so an engine that writes "10" and one that writes "ten" are not
#     scored differently for a difference no listener would hear. A duration
#     like forty-five minutes would cost every engine the same two errors and
#     add nothing but noise.
#   * No punctuation that changes the words. The reference is the text below,
#     exactly, which is the one clear advantage this set has over the household
#     recording: nothing is reconstructed, so nothing is excluded.
# --------------------------------------------------------------------------

CONTROL = [
    "turn on the kitchen light",
    "turn off the kitchen light",
    "switch off the counter light",
    "switch on the counter light",
    "turn on the living room lamp",
    "turn off the living room lamp",
    "turn off the lights in the bedroom",
    "turn on all the lights downstairs",
    "dim the living room lights",
    "brighten the kitchen lights",
    "set the bedroom light to half brightness",
    "make the office light warmer",
    "turn the hallway light blue",
    "turn on the porch light",
    "turn off the porch light",
    "turn on the garage light",
    "turn on the fan in the bedroom",
    "turn off the bathroom fan",
    "turn the fan up",
    "set the thermostat to twenty degrees",
    "turn the heating off",
    "turn the heating on",
    "lock the front door",
    "unlock the back door",
    "close the blinds in the living room",
    "open the blinds",
    "turn on the coffee machine",
    "turn off the coffee machine",
    "turn off the printer",
    "turn on the desk lamp",
    "turn everything off in the kitchen",
    "turn off the lights everywhere",
    "pause the music",
    "resume the music",
    "turn the volume down",
    "turn the volume up a little",
    "play something quiet in the kitchen",
    "stop the music in the living room",
]

# The list group is where the proper nouns live. Half of these are ordinary
# words and half are the awkward ones the household recording went looking for,
# because a module that transcribes "add milk" perfectly and writes "sriracha"
# as "sri racha" has a different problem from one that mishears the verb.
LISTS = [
    "add milk to the grocery list",
    "add bread to the shopping list",
    "add eggs and butter to the grocery list",
    "add paper towels to the shopping list",
    "add sparkling water to the grocery list",
    "add batteries to the hardware list",
    "add sriracha to the grocery list",
    "add nutella to the shopping list",
    "add olive oil to the grocery list",
    "add dog food to the shopping list",
    "add light bulbs to the hardware list",
    "add coffee beans to the grocery list",
    "add peanut butter and jelly to the grocery list",
    "put toothpaste on the shopping list",
    "add chicken thighs to the grocery list",
    "add parmesan to the grocery list",
    "add tin foil to the shopping list",
    "add rice and lentils to the grocery list",
    "add laundry detergent to the shopping list",
]

# Named timers are here because the name is what breaks: Whisper heard Piper's
# "tea timer" as "T-timer" and the bridge's parser discarded the single letter,
# which is recorded in `tools/vocab_check.py` as the failure that turned the
# vocabulary prompt from an argument into evidence.
TIMERS = [
    "set a timer for ten minutes",
    "set a timer for five minutes",
    "set a timer for twenty minutes",
    "set a timer for one hour",
    "set a timer for an hour and a half",
    "set a pasta timer for twelve minutes",
    "set an egg timer for six minutes",
    "set a tea timer for three minutes",
    "set a laundry timer for thirty minutes",
    "set an oven timer for fifteen minutes",
    "set a timer for two minutes and thirty seconds",
    "set a nap timer for twenty minutes",
    "cancel the pasta timer",
    "cancel all the timers",
]

QUESTIONS = [
    "what time is it",
    "what is the time",
    "what day is it today",
    "how warm is it in here",
    "what is the temperature outside",
    "how much time is left on the timer",
    "how long is left on the pasta timer",
    "is the front door locked",
    "are any lights still on",
    "what is the weather like tomorrow",
]

# Two commands in one breath. These exist so the set exercises the longer window
# the splitter has to work on, and because a module whose accuracy falls away
# after six words shows it here first.
COMPOUND = [
    "turn off the kitchen light and set a timer for ten minutes",
    "add milk to the grocery list and turn on the porch light",
    "turn on the living room lamp and close the blinds",
    "set a timer for five minutes and turn off the fan",
    "turn off the lights upstairs and lock the front door",
]

# Open dictation: ordinary English with no home-control shape to fall back on,
# full of the function words and place nouns a language model has to actually
# decode. This is the group a constrained-vocabulary module cannot answer, and
# the benchmark is expected to report a large gap here rather than to hide it.
OPEN = [
    "remind me to call the plumber about the leaking radiator on thursday morning",
    "i am going to be out until about six so leave the heating off until then",
    "write down that the car needs new tyres before the winter",
    "the recipe wants plain flour, baking powder and a pinch of salt, all folded in gently",
    "tell everyone that dinner is at seven and that we are eating in the garden if it stays dry",
    "the parcel was left with the neighbour on the other side of the road",
    "can you find out whether the museum is open on sunday afternoons",
    "it rained all night and the path down to the river is completely flooded",
    "put a note on the calendar that the boiler service is due at the end of the month",
    "she said the train leaves at half past eight from the platform nearest the ticket office",
]

# The interruption words, spoken alone. A one-word window is the hardest thing
# to get right and the easiest thing to invent around, and the household
# recording has two of them for the same reason.
SHORT = [
    "stop",
    "stop it",
    "cancel that",
    "never mind",
]

GROUPS = [
    ("control", CONTROL),
    ("lists", LISTS),
    ("timers", TIMERS),
    ("questions", QUESTIONS),
    ("compound", COMPOUND),
    ("open", OPEN),
    ("short", SHORT),
]

# Windows where nobody speaks, scored separately by the matrix's `invented`
# column. A recogniser handed an empty window often invents a sentence, and the
# bridge hands whatever comes back to the platform; the endpointer is the only
# reason Whisper's hallucinations never reach Home Assistant today, and a
# constrained-tier module must not weaken that.
#
# Digital silence is not a room, so half of these carry a low, flat noise floor
# instead. It is generated noise at about -50 dBFS and it is not room tone
# either: a real noise floor has a spectrum, a hum and a refrigerator in it. It
# is the strongest silence test a synthesised set can honestly offer, and the
# household recording remains the one that has the real thing.
QUIET_WINDOWS = [
    ("digital silence", 0.0, 2.0),
    ("noise floor at -50 dBFS rms", 50.0, 2.0),
    ("digital silence", 0.0, 3.0),
    ("noise floor at -50 dBFS rms", 50.0, 2.0),
    ("digital silence", 0.0, 2.0),
    ("noise floor at -50 dBFS rms", 50.0, 3.0),
]

DEFAULT_BASE = Path(__file__).resolve().parent.parent / "data" / "product-test-set" / "product-v1"
DEFAULT_VOICE_DIR = DEFAULT_BASE.parent / "voices"


# --------------------------------------------------------------------------
# Planning: what gets said, by whom, in what order.
# --------------------------------------------------------------------------

def plan():
    """Every utterance in the set, in the order it appears in the .raw.

    Voices are assigned round-robin over the flattened sentence list rather than
    per group, so no group is spoken by only one voice: sentence i is spoken by
    voices i and i+1 modulo four, which also makes every pair of voices occur.
    """
    sentences = [(group, text) for group, texts in GROUPS for text in texts]
    utterances = []
    for index, (group, text) in enumerate(sentences):
        for slot in range(VOICES_PER_SENTENCE):
            voice = VOICES[(index + slot) % len(VOICES)]
            # The first copy of a sentence is clean and the second goes through
            # the simulated room. Because the voice rotates with the sentence
            # index as well, each voice ends up speaking half its sentences in
            # each condition, so a difference between conditions cannot be a
            # difference between voices.
            condition = "clean" if slot == 0 else "room"
            utterances.append({"group": group, "text": text, "voice": voice,
                               "condition": condition})

    # Spread the quiet windows through the file rather than grouping them, so a
    # module that drifts over a long run is caught inventing words at the end as
    # readily as at the beginning.
    spacing = max(1, len(utterances) // (len(QUIET_WINDOWS) + 1))
    for offset, (label, level_db, seconds) in enumerate(QUIET_WINDOWS):
        position = min(len(utterances), spacing * (offset + 1) + offset)
        utterances.insert(position, {"group": "quiet", "text": "", "voice": "",
                                     "condition": "quiet",
                                     "label": label, "level_db": level_db,
                                     "seconds": seconds})
    for step, utterance in enumerate(utterances):
        utterance["step"] = step
    return utterances


def check_sentences():
    """Refuse a sentence the scorer cannot compare fairly.

    A digit in the source text means the engine's spelling of the number decides
    the score; an unmapped number word means the engine's digits do. Both cost
    every module the same, which is why they are noise rather than measurement.
    """
    mapped = {"zero", "one", "two", "three", "four", "five", "six", "seven",
              "eight", "nine", "ten", "eleven", "twelve", "fifteen", "twenty",
              "thirty"}
    unmapped = {"thirteen", "fourteen", "sixteen", "seventeen", "eighteen",
                "nineteen", "forty", "fifty", "sixty", "seventy", "eighty",
                "ninety", "hundred", "thousand"}
    problems = []
    for group, texts in GROUPS:
        for text in texts:
            if re.search(r"\d", text):
                problems.append(f"{group}: digits in {text!r}")
            for word in re.sub(r"[^\w\s']", " ", text).split():
                if word in unmapped:
                    problems.append(f"{group}: {word!r} is not in the scorer's "
                                    f"number table, in {text!r}")
    return problems


def words(text):
    return len(re.sub(r"[^\w\s']", " ", text).split())


def wilson(errors, total, z=1.96):
    """A 95% interval on a word error rate, for the size argument below."""
    if total == 0:
        return 0.0, 0.0
    p = errors / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    spread = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return max(0.0, centre - spread), min(1.0, centre + spread)


def report_size(utterances, out=sys.stdout):
    """Print the set's shape and the arithmetic that fixes its size.

    The question the size has to answer is whether the set can tell the
    reference module's 2.8% word error rate from a candidate's 6%. Treating each
    reference word as an independent trial, separating two proportions of 0.028
    and 0.060 at 95% confidence needs about 313 scored words. Word errors are
    not independent -- they arrive in bursts within one utterance -- so the
    usual correction is to double the requirement, giving about 630. Anything
    under that is a set that will call two different modules the same.
    """
    spoken = [u for u in utterances if u["group"] != "quiet"]
    quiet = [u for u in utterances if u["group"] == "quiet"]
    distinct = {(u["group"], u["text"]) for u in spoken}

    print("group        sentences  utterances  words  scored words", file=out)
    total_words = 0
    for group, texts in GROUPS:
        group_utterances = [u for u in spoken if u["group"] == group]
        group_words = sum(words(u["text"]) for u in group_utterances)
        total_words += group_words
        print(f"{group:12s} {len(texts):9d}  {len(group_utterances):10d} "
              f"{sum(words(t) for t in texts):6d}  {group_words:12d}", file=out)
    print(f"{'quiet':12s} {'-':>9s}  {len(quiet):10d} {'-':>6s}  {'-':>12s}", file=out)
    print(f"\n{len(distinct)} distinct sentences, {len(spoken)} spoken utterances, "
          f"{len(quiet)} windows with nobody speaking", file=out)
    for condition in ("clean", "room"):
        chosen = [u for u in spoken if u["condition"] == condition]
        print(f"  {condition:5s} {len(chosen):3d} utterances, "
              f"{sum(words(u['text']) for u in chosen):4d} scored words", file=out)
    print(f"{total_words} scored words", file=out)

    low, high = wilson(round(0.028 * total_words), total_words)
    other_low, other_high = wilson(round(0.060 * total_words), total_words)
    print(f"\nat {total_words} words a measured 2.8% carries a 95% interval of "
          f"{100 * low:.1f}%-{100 * high:.1f}%,", file=out)
    print(f"and a measured 6.0% carries {100 * other_low:.1f}%-{100 * other_high:.1f}%; "
          f"the two do not overlap.", file=out)
    house_low, house_high = wilson(2, 65)
    print(f"the household recording's two errors in sixty-five words carry "
          f"{100 * house_low:.1f}%-{100 * house_high:.1f}%,", file=out)
    print("which is why it is a regression set and not a measurement.", file=out)
    return total_words


# --------------------------------------------------------------------------
# Synthesis.
# --------------------------------------------------------------------------

def resample(pcm_bytes, rate):
    """Piper speaks at 22.05 kHz and the Echo wants 16 kHz.

    The bridge resamples Piper's output the same way for every reply it plays,
    so the set goes through the path the product uses rather than around it.
    """
    if rate == RATE:
        return pcm_bytes
    samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32)
    converted = soxr.resample(samples, rate, RATE)
    return np.clip(converted, -32768, 32767).astype(np.int16).tobytes()


def frame_levels(samples, frame=320):
    """Frame-by-frame root-mean-square, the unit both measurements above use.

    Twenty milliseconds is short enough that a frame is inside or outside a
    syllable rather than averaging over both, which is what makes the ninetieth
    percentile a speech level rather than a speech-and-pauses level.
    """
    usable = samples[:len(samples) // frame * frame]
    if len(usable) == 0:
        return np.array([0.0])
    return np.sqrt((usable.reshape(-1, frame) ** 2).mean(axis=1))


def dbfs(value):
    return 20 * math.log10(max(1e-12, float(value)) / 32768.0)


def room_impulse(generator):
    """A synthetic room: the direct sound, then a diffuse exponential tail.

    The image-source method would give a more physical answer and would need a
    room geometry nobody measured. What matters to a recogniser is that energy
    from one syllable is still arriving during the next, and an exponential tail
    at a stated reverberation time does that.
    """
    length = int(RATE * ROOM_RT60_S * 1.5)
    times = np.arange(length) / RATE
    tail = generator.normal(0.0, 1.0, length) * np.exp(-6.908 * times / ROOM_RT60_S)
    tail[:int(RATE * 0.003)] = 0.0
    tail *= math.sqrt(10 ** (-ROOM_DRR_DB / 10.0) / max(1e-12, (tail ** 2).sum()))
    impulse = np.zeros(length)
    impulse[0] = 1.0
    return impulse + tail


def apply_magnitude(samples, gains_db):
    """Filter by a magnitude response given on the COLOURATION_HZ grid.

    Zero-phase, done in one transform over the whole utterance. Phase is not
    what is being reproduced here and an utterance is a few seconds long, so
    there is nothing to be gained from a causal filter.
    """
    spectrum = np.fft.rfft(samples)
    freqs = np.fft.rfftfreq(len(samples), 1.0 / RATE)
    gain = 10 ** (np.interp(freqs, COLOURATION_HZ, gains_db) / 20.0)
    return np.fft.irfft(spectrum * gain, len(samples))


def shaped_noise(count, generator, level_dbfs):
    """Noise with the household room's measured spectrum, at a stated level."""
    white = generator.normal(0.0, 1.0, count)
    coloured = apply_magnitude(white, NOISE_SPECTRUM_DB)
    rms = math.sqrt(float((coloured ** 2).mean()))
    return coloured * (32768.0 * 10 ** (level_dbfs / 20.0) / max(1e-12, rms))


def into_the_room(window_bytes, impulse, generator):
    """Put one clean window into the simulated room.

    Reverberation, then the microphone-path colouration, then a level drawn
    from the range the household recording shows, then the noise floor. The
    order matters: the level is set on the signal the unit would actually
    receive, after the room has had its effect, and the noise is added last
    because it is the room's, not the talker's.
    """
    samples = np.frombuffer(window_bytes, dtype=np.int16).astype(np.float64)
    wet = np.convolve(samples, impulse)[:len(samples)]
    wet = apply_magnitude(wet, COLOURATION_DB)
    target = generator.uniform(*SPEECH_LEVEL_DBFS)
    level = np.percentile(frame_levels(wet), 90)
    wet *= 32768.0 * 10 ** (target / 20.0) / max(1e-9, level)
    wet += shaped_noise(len(wet), generator, NOISE_LEVEL_DBFS)
    return np.clip(np.rint(wet), -32768, 32767).astype(np.int16).tobytes()


class LocalPiper:
    """Piper in this process, which is the path that reproduces bytes."""

    def __init__(self, voice_dir):
        import onnxruntime

        # Before any session is created: this is what makes the run repeatable.
        onnxruntime.set_seed(SEED)
        from piper import PiperVoice

        self.voice_dir = Path(voice_dir)
        self.voices = {}
        self.files = {}
        for name in VOICES:
            path = self.voice_dir / f"{name}.onnx"
            if not path.exists():
                raise SystemExit(
                    f"missing voice {path}. Fetch the four this set uses with:\n"
                    f"  uv run --with piper-tts python -m piper.download_voices "
                    f"--download-dir {self.voice_dir} " + " ".join(VOICES))
            self.voices[name] = PiperVoice.load(str(path))
            self.files[name] = path
        self.source = "local piper-tts"
        self.versions = {
            "piper-tts": metadata.version("piper-tts"),
            "onnxruntime": metadata.version("onnxruntime"),
            "python": sys.version.split()[0],
        }
        self.deterministic = True

    def say(self, voice, text):
        audio, rate = bytearray(), RATE
        for chunk in self.voices[voice].synthesize(text):
            audio += chunk.audio_int16_bytes
            rate = chunk.sample_rate
        return resample(bytes(audio), rate)

    def voice_files(self):
        return {name: sha256_of(path) for name, path in self.files.items()}


class WyomingPiper:
    """A Piper already running somewhere, reached over Wyoming.

    Read-only use of a service: it is asked to speak and nothing else. The
    voices have to be in that installation's data directory, and the result is
    not byte-reproducible because the seed lives in that process.
    """

    def __init__(self, address):
        host, _, port = address.partition(":")
        self.host, self.port = host, int(port or 10200)
        self.source = f"wyoming {self.host}:{self.port}"
        self.versions = {"python": sys.version.split()[0]}
        self.deterministic = False

    def say(self, voice, text):
        sock = socket.create_connection((self.host, self.port), timeout=120)
        try:
            stream = sock.makefile("rb")
            self._write(sock, "synthesize",
                        {"text": text, "voice": {"name": voice}})
            audio, rate = bytearray(), 22050
            while True:
                header = stream.readline()
                if not header:
                    break
                head = json.loads(header)
                data = {}
                if head.get("data_length"):
                    data = json.loads(stream.read(head["data_length"]))
                payload = b""
                if head.get("payload_length"):
                    payload = stream.read(head["payload_length"])
                if head.get("type") == "audio-chunk":
                    rate = data.get("rate", rate)
                    audio += payload
                elif head.get("type") == "audio-stop":
                    break
        finally:
            sock.close()
        if not audio:
            raise SystemExit(f"the service at {self.host}:{self.port} returned no "
                             f"audio for voice {voice!r}; is that voice installed?")
        return resample(bytes(audio), rate)

    @staticmethod
    def _write(sock, etype, data):
        body = json.dumps(data, ensure_ascii=False).encode()
        header = json.dumps({"type": etype, "version": "1.5.4",
                             "data_length": len(body)}).encode()
        sock.sendall(header + b"\n" + body)

    def voice_files(self):
        return {}


def quiet_window(level_db, seconds, generator):
    """Digital silence, or a flat noise floor whose RMS is the stated level.

    The level is the root-mean-square rather than the peak, because that is what
    a noise floor is usually quoted at, and the check in this file's own test
    run measures the same quantity. At -50 dBFS the noise sits about 33 dB under
    the speech windows, which is a quiet room rather than a silent one.
    """
    count = int(seconds * RATE)
    if level_db <= 0:
        return b"\x00\x00" * count
    amplitude = 32767.0 * (10 ** (-level_db / 20.0))
    samples = generator.normal(0.0, amplitude, count)
    return np.clip(samples, -32768, 32767).astype(np.int16).tobytes()


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# --------------------------------------------------------------------------
# Assembly.
# --------------------------------------------------------------------------

def build(speaker, utterances, base):
    """Synthesise everything and write the four files.

    The layout matches what `transcription_matrix.read_index` expects: one
    continuous 16 kHz mono raw file, and an index of byte offsets into it. The
    `prompt` column of the index means "where the Echo started speaking" in a
    real recording session; here there is no Echo, so it holds the start of the
    silent gap in front of the window, which is the same thing structurally --
    the region a module is not being scored on.
    """
    generator = np.random.default_rng(SEED)
    impulse = room_impulse(np.random.default_rng(SEED + 1))
    gap = b"\x00\x00" * int(GAP_S * RATE)
    lead = b"\x00\x00" * int(LEAD_IN_S * RATE)
    tail = b"\x00\x00" * int(TAIL_S * RATE)

    raw = bytearray()
    index, reference, records = [], [], []
    for utterance in utterances:
        prompt_at = len(raw)
        raw += gap
        start = len(raw)
        if utterance["group"] == "quiet":
            body = quiet_window(utterance["level_db"], utterance["seconds"], generator)
            asked = f"quiet {utterance['label']}"
            text = "SILENCE"
        else:
            spoken = speaker.say(utterance["voice"], utterance["text"])
            # The padding goes on before the room does, so the reverberation
            # tail runs into the trailing silence and the noise floor covers the
            # whole window, as it would in a room. A window that was quiet at
            # the edges and noisy in the middle would hand any endpointer a cue
            # no real recording gives it.
            body = lead + spoken + tail
            if utterance["condition"] == "room":
                body = into_the_room(body, impulse, generator)
            asked = (f"{utterance['group']} {utterance['condition']} "
                     f"{utterance['voice']}: {utterance['text']}")
            text = utterance["text"]
            print(f"  step {utterance['step']:3d}  {utterance['condition']:5s} "
                  f"{utterance['voice']:20s} "
                  f"{len(spoken) / (RATE * WIDTH):5.2f}s  {utterance['text'][:48]}",
                  flush=True)
        raw += body
        stop = len(raw)
        index.append((prompt_at, start, stop, start / (RATE * WIDTH),
                      stop / (RATE * WIDTH), utterance["step"], asked))
        reference.append((utterance["step"], text))
        records.append({
            "step": utterance["step"],
            "group": utterance["group"],
            "condition": utterance["condition"],
            "voice": utterance["voice"],
            "text": utterance["text"],
            "words": words(utterance["text"]),
            "from": start,
            "to": stop,
            "seconds": round((stop - start) / (RATE * WIDTH), 3),
            "sha256": hashlib.sha256(body).hexdigest(),
        })

    base.parent.mkdir(parents=True, exist_ok=True)
    base.with_suffix(".raw").write_bytes(bytes(raw))

    with open(base.with_suffix(".index"), "w") as handle:
        handle.write(INDEX_HEADER)
        for row in index:
            handle.write("%d\t%d\t%d\t%.2f\t%.2f\t%d\t%s\n" % row)

    with open(base.with_suffix(".reference"), "w") as handle:
        handle.write(REFERENCE_HEADER)
        for step, text in reference:
            handle.write(f"{step}\t{text}\n")

    manifest = {
        "set": base.name,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generator": "tools/make_test_set.py",
        "generator_sha256": sha256_of(Path(__file__).resolve()),
        "source": speaker.source,
        "byte_reproducible": speaker.deterministic,
        "seed": SEED,
        "versions": speaker.versions,
        "audio": {
            "rate": RATE, "width": WIDTH, "channels": CHANNELS,
            "lead_in_s": LEAD_IN_S, "tail_s": TAIL_S, "gap_s": GAP_S,
            "bytes": len(raw),
            "seconds": round(len(raw) / (RATE * WIDTH), 2),
            "sha256": sha256_of(base.with_suffix(".raw")),
        },
        "voices": [
            {"name": name,
             "utterances": sum(1 for u in utterances if u["voice"] == name),
             "file_sha256": speaker.voice_files().get(name, "")}
            for name in VOICES
        ],
        "groups": {group: {"sentences": len(texts),
                           "utterances": sum(1 for u in utterances
                                             if u["group"] == group),
                           "words": sum(words(u["text"]) for u in utterances
                                        if u["group"] == group)}
                   for group, texts in GROUPS},
        "conditions": {
            "clean": {"utterances": sum(1 for u in utterances
                                        if u["condition"] == "clean"),
                      "words": sum(words(u["text"]) for u in utterances
                                   if u["condition"] == "clean")},
            "room": {"utterances": sum(1 for u in utterances
                                       if u["condition"] == "room"),
                     "words": sum(words(u["text"]) for u in utterances
                                  if u["condition"] == "room"),
                     "rt60_s": ROOM_RT60_S, "drr_db": ROOM_DRR_DB,
                     "speech_level_dbfs": list(SPEECH_LEVEL_DBFS),
                     "noise_level_dbfs": NOISE_LEVEL_DBFS},
        },
        "quiet_windows": len([u for u in utterances if u["group"] == "quiet"]),
        "utterances": records,
    }
    base.with_suffix(".manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
    return manifest


INDEX_HEADER = """\
# The distributable benchmark set, generated by tools/make_test_set.py.
# One line per window, giving byte offsets into the .raw. The columns are the
# ones tools/transcription_matrix.py reads, and mean what they mean in a real
# recording session: `prompt` is where the Echo would have started speaking,
# `from` where the window being scored starts and `to` where it ends. Nothing
# was recorded here, so `prompt` is the start of the silent gap in front.
# `asked` carries the group, the voice and the sentence, so the matrix's
# disagreement report says which voice disagreed.
# 16000 Hz, 16-bit mono.
# prompt\tfrom\tto\tfrom_s\tto_s\tstep\tasked
"""

REFERENCE_HEADER = """\
# What is said in each window, exactly. Unlike the household recording's
# reference this is not a reconstruction: the text below is the text that was
# handed to Piper, so no window is excluded and nothing is a guess.
#
# `SILENCE` marks a window where nobody speaks. Those are scored separately,
# because what a recogniser invents out of an empty window matters as much as
# what it gets wrong in a full one -- the bridge hands whatever comes back to
# the platform.
#
# step\ttext
"""


def check(base):
    """Re-verify a set on disk against the manifest that describes it."""
    manifest_path = base.with_suffix(".manifest.json")
    if not manifest_path.exists():
        raise SystemExit(f"no manifest at {manifest_path}")
    manifest = json.loads(manifest_path.read_text())
    raw = base.with_suffix(".raw")
    if not raw.exists():
        raise SystemExit(f"no audio at {raw}; regenerate it with {Path(__file__).name}")
    actual = sha256_of(raw)
    expected = manifest["audio"]["sha256"]
    print(f"{base.name}: {manifest['audio']['seconds']:.0f}s, "
          f"{len(manifest['utterances'])} windows, from {manifest['source']}")
    if actual == expected:
        print(f"audio matches the manifest ({actual[:16]}...)")
        return 0
    print(f"audio does NOT match the manifest\n  manifest {expected}\n  on disk  {actual}")
    if not manifest.get("byte_reproducible", False):
        print("the manifest says this set was not byte-reproducible when it was "
              "made, so a mismatch after regeneration is expected rather than "
              "a fault; the words and the reference are unchanged.")
    return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default=str(DEFAULT_BASE),
                        help="path without the .raw/.index/.reference suffix")
    parser.add_argument("--voice-dir", default=str(DEFAULT_VOICE_DIR),
                        help="where the Piper voice files are")
    parser.add_argument("--wyoming", default="",
                        help="host:port of a running Piper, instead of a local one")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan and the size arithmetic, synthesise nothing")
    parser.add_argument("--check", action="store_true",
                        help="verify an existing set against its manifest")
    options = parser.parse_args()

    base = Path(options.base)
    if options.check:
        return check(base)

    problems = check_sentences()
    if problems:
        for problem in problems:
            print(f"refusing the corpus: {problem}", file=sys.stderr)
        return 2

    utterances = plan()
    report_size(utterances)
    if options.dry_run:
        return 0

    speaker = (WyomingPiper(options.wyoming) if options.wyoming
               else LocalPiper(options.voice_dir))
    print(f"\nsynthesising through {speaker.source} ...", flush=True)
    manifest = build(speaker, utterances, base)
    print(f"\nwrote {base}.raw ({manifest['audio']['bytes'] / 1e6:.1f} MB, "
          f"{manifest['audio']['seconds']:.0f}s), .index, .reference and "
          f".manifest.json")
    if manifest["byte_reproducible"]:
        print(f"audio sha256 {manifest['audio']['sha256']}")
    else:
        print("this path is not byte-reproducible; the manifest says so")
    return 0


if __name__ == "__main__":
    sys.exit(main())
