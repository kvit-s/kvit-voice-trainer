#!/usr/bin/env python3
"""Choose the command template and its slot values from Whistle's encoder rows.

Steps 2 and 3 of `docs/template-selection.md`. Both read the 512-number rows
Whistle's encoder produces for every 80 ms of a clip (`tools/whistle_embed.py`)
and answer with a template and a value for each of its closed slots, writing
`{"clip", "template", "slots"}` lines that `tools/template_eval.py` scores.

- `match` (step 2): the answer of the nearest stored recording, found by
  averaging each clip's rows for a short list and then aligning rows in time
  (dynamic time warping) to pick among it. Nothing is trained.
- `train` (step 3): a small network on top of the rows, with one output for
  the template and one per slot, each choosing from its own short list. It is
  trained on synthesised speech (`tools/template_synth.py`) and on the real
  turns before the test cut-off, and never sees a test turn.

Slots with a long tail are their common values plus `<other>`
(`template_labels.frequent`). When the answer is `<other>`, or the slot is open
(a list item, a music query), the value is taken from a transcript of the same
clip if one is given with `--fallback`, which is what a deployed selector would
do: transcribe only when the choice says it has to.

    tools/template_select.py train --train synth.npz:synth/templates.jsonl \\
        --train training-clips.npz:data/training-clips/templates.jsonl \\
        --test test-clips.npz:data/test-clips/templates.jsonl \\
        --fallback data/test-clips/results/whistle-templates.json --out choices/
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from template_eval import read_transcript
from template_labels import (
    DEFAULT_DURATIONS,
    DEGREES,
    DERIVED,
    DESTINATIONS,
    DEVICES,
    LEVELS,
    LISTS,
    OTHER,
    TEMPLATES,
    TIMER_NAMES,
    WHEN,
    WHICH,
    duration_of,
    frequent,
    item_key,
    item_rows,
    item_vocabulary,
    templates,
    use_names,
)

PLAYBACK = TEMPLATES["playback"]["action"]
ANSWERS = TEMPLATES["answer"]["answer"]
# "Up" and "down" are left out: the practice speech never says them.
SWITCH_STATES = ["on", "off"]


def heads(common: dict[str, list[str]]) -> dict[str, list[str]]:
    """Every output the network has, and the values each chooses among."""
    named = templates()
    space = {
        "template": named + ["none"],
        "device": DEVICES,
        "duration": [""] + common["duration"] + [OTHER],
        "name": TIMER_NAMES,
        "list": LISTS,
        "item": common["item"] + [OTHER],
        "which": WHICH,
        "when": WHEN,
        "destination": DESTINATIONS,
        "action": PLAYBACK,
        "answer": ANSWERS,
        "state": SWITCH_STATES,
    }
    if "brightness" in named or "cover" in named:
        space["level"] = LEVELS + [OTHER]
    if "climate" in named:
        space["degrees"] = DEGREES + [OTHER]
    return space


# Which outputs a template reads, and the label slot each one stands for.
READS = {
    "switch": ["device", "state"], "timer_set": ["duration", "name"],
    "timer_length": ["duration"], "timer_ask": ["name"], "timer_cancel": ["name"],
    "list_add": ["list", "item"], "time_date": ["which"], "weather": ["when"],
    "show": ["destination"], "playback": ["action"], "answer": ["answer"],
    "brightness": ["device", "level"], "cover": ["device", "level"],
    "climate": ["device", "degrees"],
}


def targets(row: dict, space: dict[str, list[str]]) -> dict[str, int]:
    """The index each output should choose for a labelled row; -1 = not read."""
    template = row["template"]
    out = {name: -1 for name in space}
    out["template"] = space["template"].index(template)
    slots = row["slots"]
    for head in READS.get(template, []):
        if head == "duration":
            value = duration_of(slots)
        elif head == "item":
            # Items are chosen among in one form, singular, so "tomatoes" and
            # "tomato" are one choice; the common-items list keeps the form the
            # household said, so it is matched in that form first.
            value = slots.get(head, "")
            if value not in space[head]:
                value = item_key(value)
        else:
            value = slots.get(head, "")
        values = space[head]
        if value in values:
            out[head] = values.index(value)
        elif OTHER in values:
            out[head] = values.index(OTHER)
    return out


def answer(template: str, chosen: dict[str, str], fallback: tuple[str, dict] | None):
    """Turn the outputs into label-shaped slots, filling `<other>` and open
    slots from the fallback transcript where there is one."""
    slots: dict[str, str] = {}
    spoken = fallback[1] if fallback and fallback[0] == template else {}
    for head in READS.get(template, []):
        value = chosen.get(head, "")
        if head == "duration":
            if value == OTHER:
                slots["number"] = spoken.get("number", "")
                slots["unit"] = spoken.get("unit", "")
            elif value:
                slots["number"], slots["unit"] = value.split()
            else:
                slots["number"] = slots["unit"] = ""
            continue
        if value == OTHER:
            value = spoken.get(head, OTHER)
        slots[head] = value
    # An open slot the network has no output for (a music request) comes from
    # the transcript; one it does choose (a list item) keeps its choice, and was
    # filled from the transcript above only if that choice was "<other>".
    for name, values in TEMPLATES.get(template, {}).items():
        if values is None and name not in slots:
            slots[name] = spoken.get(name, "")
    for name in DERIVED.get(template, ()):
        slots.setdefault(name, "")
    return slots


def split_pair(pair: str) -> tuple[str, str]:
    """`embeddings.npz:templates.jsonl` as its two paths.

    Split after ".npz" rather than at the first colon, because a Windows path
    has one after its drive letter (`C:\\work\\synth.npz:C:\\work\\synth\\templates.jsonl`).
    """
    embeddings, separator, labels = pair.partition(".npz:")
    if not separator:
        raise SystemExit(f"{pair}: expected embeddings.npz:templates.jsonl")
    return embeddings + ".npz", labels


def load(pair: str):
    """`embeddings.npz:templates.jsonl` -> (labelled rows, row arrays)."""
    embeddings, labels = split_pair(pair)
    z = np.load(embeddings)
    offsets = np.concatenate([[0], np.cumsum(z["lengths"])])
    frames = z["frames"]
    by_clip = {str(name): frames[offsets[i]:offsets[i + 1]].astype(np.float32)
               for i, name in enumerate(z["names"])}
    rows = [json.loads(line) for line in Path(labels).read_text().splitlines()]
    rows = [row for row in rows if row["clip"] in by_clip]
    return rows, [by_clip[row["clip"]] for row in rows]


def fallbacks(paths: list[Path]) -> dict[str, tuple[str, dict]]:
    out = {}
    for path in paths:
        result = json.loads(path.read_text())
        for row in result.get("clips", []):
            if "heard" in row:
                out[row["clip"]] = read_transcript(row["heard"])
    return out


# --------------------------------------------------------------------- match

def _unit(x: np.ndarray) -> np.ndarray:
    return x / (np.linalg.norm(x, axis=-1, keepdims=True) + 1e-8)


def _dtw(a: np.ndarray, b: np.ndarray) -> float:
    cost = 1.0 - a @ b.T
    n, m = cost.shape
    total = np.full((n + 1, m + 1), np.inf)
    total[0, 0] = 0.0
    for i in range(1, n + 1):
        row = cost[i - 1]
        for j in range(1, m + 1):
            total[i, j] = row[j - 1] + min(total[i - 1, j], total[i, j - 1],
                                          total[i - 1, j - 1])
    return total[n, m] / (n + m)


def match(train, test, space, shortlist: int = 30):
    rows, arrays = train
    units = [_unit(array) for array in arrays]
    means = _unit(np.stack([u.mean(0) for u in units]))
    space_targets = [targets(row, space) for row in rows]
    answers = []
    for array in test[1]:
        query = _unit(array)
        near = np.argsort(-(means @ _unit(query.mean(0))))[:shortlist]
        best = min(near, key=lambda j: _dtw(query, units[j]))
        chosen = {head: (space[head][index] if index >= 0 else "")
                  for head, index in space_targets[best].items()}
        answers.append((chosen["template"], chosen))
    return answers


# --------------------------------------------------------------------- train

def build_selector(space: dict[str, list[str]]):
    """The selector network: Whistle's rows in, one choice per output out."""
    import torch
    from torch import nn

    names = list(space)

    class Selector(nn.Module):
        def __init__(self, width: int = 256):
            super().__init__()
            self.project = nn.Sequential(nn.LayerNorm(512), nn.Linear(512, width))
            self.position = nn.Parameter(torch.zeros(400, width))
            layer = nn.TransformerEncoderLayer(width, 4, width * 2, dropout=0.1,
                                               batch_first=True, norm_first=True)
            self.encoder = nn.TransformerEncoder(layer, 2)
            # One learned question per output, so each slot can attend to the
            # part of the clip where its word was said.
            self.queries = nn.Parameter(torch.randn(len(names), width) * 0.02)
            self.attend = nn.MultiheadAttention(width, 4, batch_first=True)
            self.outputs = nn.ModuleList(nn.Linear(width, len(space[n])) for n in names)

        def forward(self, x, pad):
            h = self.project(x) + self.position[: x.shape[1]]
            h = self.encoder(h, src_key_padding_mask=pad)
            q = self.queries.unsqueeze(0).expand(x.shape[0], -1, -1)
            pooled, _ = self.attend(q, h, h, key_padding_mask=pad)
            return [out(pooled[:, i]) for i, out in enumerate(self.outputs)]


    return Selector()


def train_network(train, space, epochs: int, seed: int, real_weight: float):
    """Train the selector, and return a function that answers for a test set."""
    import torch
    from torch import nn

    torch.manual_seed(seed)
    random.seed(seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    names = list(space)

    rows, arrays = train
    labels = np.array([[targets(row, space)[n] for n in names] for row in rows])
    weights = np.array([real_weight if row.get("category") != "synth" else 1.0
                        for row in rows])

    def batch(indices, augment):
        chunks = []
        for i in indices:
            x = arrays[i]
            if augment:
                start = random.randint(0, max(0, min(4, len(x) - 8)))
                end = len(x) - random.randint(0, max(0, min(4, len(x) - start - 8)))
                x = x[start:end].copy()
                for _ in range(2):
                    width = random.randint(0, 3)
                    at = random.randint(0, max(0, len(x) - width))
                    x[at:at + width] = 0.0
            chunks.append(x[:400])
        longest = max(len(x) for x in chunks)
        out = np.zeros((len(chunks), longest, 512), np.float32)
        pad = np.ones((len(chunks), longest), bool)
        for k, x in enumerate(chunks):
            out[k, : len(x)] = x
            pad[k, : len(x)] = False
        return torch.from_numpy(out).to(device), torch.from_numpy(pad).to(device)

    model = build_selector(space).to(device)
    optimiser = torch.optim.AdamW(model.parameters(), lr=3e-4, weight_decay=0.01)
    steps = epochs * (len(rows) // 64 + 1)
    schedule = torch.optim.lr_scheduler.OneCycleLR(optimiser, 3e-4, total_steps=steps)
    loss_of = nn.CrossEntropyLoss(ignore_index=-1, reduction="none")
    sample_weights = weights / weights.sum()
    for epoch in range(epochs):
        model.train()
        order = np.random.default_rng(seed + epoch).choice(
            len(rows), size=len(rows), p=sample_weights)
        total = 0.0
        for start in range(0, len(order), 64):
            indices = order[start:start + 64]
            x, pad = batch(indices, augment=True)
            y = torch.from_numpy(labels[indices]).to(device)
            outputs = model(x, pad)
            loss = sum(loss_of(out, y[:, k]).sum() / max(1, int((y[:, k] >= 0).sum()))
                       for k, out in enumerate(outputs))
            optimiser.zero_grad()
            loss.backward()
            optimiser.step()
            schedule.step()
            total += float(loss)
        print(f"  epoch {epoch + 1}/{epochs}: loss {total / (len(order) / 64):.3f}",
              file=sys.stderr)

    model.eval()

    def predict(test):
        answers = []
        test_arrays = test[1]
        with torch.no_grad():
            for start in range(0, len(test_arrays), 64):
                chunk = test_arrays[start:start + 64]
                longest = max(len(x[:400]) for x in chunk)
                x = np.zeros((len(chunk), longest, 512), np.float32)
                pad = np.ones((len(chunk), longest), bool)
                for k, rows_k in enumerate(chunk):
                    x[k, : len(rows_k[:400])] = rows_k[:400]
                    pad[k, : len(rows_k[:400])] = False
                outputs = model(torch.from_numpy(x).to(device),
                                torch.from_numpy(pad).to(device))
                probabilities = [out.softmax(-1).cpu().numpy() for out in outputs]
                for k in range(len(chunk)):
                    answers.append({n: probabilities[i][k] for i, n in enumerate(names)})
        return answers

    parameters = sum(p.numel() for p in model.parameters())
    return predict, model, parameters


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("method", choices=["match", "train"])
    parser.add_argument("--train", action="append", required=True,
                        help="embeddings.npz:templates.jsonl, repeatable")
    parser.add_argument("--test", action="append", default=[],
                        help="embeddings.npz:templates.jsonl, repeatable")
    parser.add_argument("--fallback", type=Path, action="append", default=[],
                        help="a bench_stt.py result file whose transcripts fill "
                             "<other> and open slots")
    parser.add_argument("--common", type=Path, action="append", default=[],
                        help="templates.jsonl files the common values are taken "
                             "from; the real training corpora")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--name", default=None)
    parser.add_argument("--epochs", type=int, default=30)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--ensemble", type=int, default=1,
                        help="train this many with consecutive seeds and average them")
    parser.add_argument("--names", type=Path,
                        help="a household's names file (tools/show_settings.py --names): "
                             "its device and list names replace the defaults, and its "
                             "to-do items are the item vocabulary")
    parser.add_argument("--item-vocabulary", action="store_true",
                        help="choose a list item among the whole household vocabulary "
                             "(the department catalogue and every item in --common) "
                             "rather than only the common items")
    parser.add_argument("--household-items-only", action="store_true",
                        help="with --item-vocabulary: only the items the household has "
                             "said, without the department catalogue")
    parser.add_argument("--real-weight", type=float, default=5.0,
                        help="how much more often a real training turn is drawn "
                             "than a synthesised one")
    arguments = parser.parse_args()

    common_rows = []
    for path in arguments.common:
        common_rows += [json.loads(line) for line in path.read_text().splitlines()]
    if arguments.names:
        common_rows += item_rows(use_names(arguments.names).get("items") or [])
    # A household with no recorded commands has no durations of its own.
    common = {"duration": (frequent(common_rows, "timer_set", duration_of)
                           or DEFAULT_DURATIONS),
              "item": (item_vocabulary(common_rows, not arguments.household_items_only)
                       if arguments.item_vocabulary
                       else frequent(common_rows, "list_add", "item"))}
    space = heads(common)

    train_rows, train_arrays = [], []
    for pair in arguments.train:
        rows, arrays = load(pair)
        train_rows += rows
        train_arrays += arrays
    spoken = fallbacks(arguments.fallback)
    arguments.out.mkdir(parents=True, exist_ok=True)
    name = arguments.name or f"whistle-{arguments.method}"

    predictors = []
    if arguments.method == "train":
        import torch
        for seed in range(arguments.seed, arguments.seed + arguments.ensemble):
            predict, model, parameters = train_network(
                (train_rows, train_arrays), space, arguments.epochs, seed,
                arguments.real_weight)
            torch.save({"state": model.state_dict(), "space": space},
                       arguments.out / f"{name}-seed{seed}.pt")
            predictors.append(predict)

    def choose(test):
        """Average the members' probabilities, then take each output's best."""
        runs = [predict(test) for predict in predictors]
        answers = []
        for k in range(len(test[1])):
            chosen = {}
            for head, values in space.items():
                mean = sum(run[k][head] for run in runs) / len(runs)
                chosen[head] = values[int(mean.argmax())]
            answers.append((chosen["template"], chosen))
        return answers
    for pair in arguments.test:
        test = load(pair)
        if arguments.method == "match":
            answers = match((train_rows, train_arrays), test, space)
            extra = ""
        else:
            answers = choose(test)
            extra = f", {len(predictors)} x {parameters:,} parameters"
        corpus = Path(split_pair(pair)[1]).parent.name
        out = arguments.out / corpus / f"{name}.jsonl"
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w") as handle:
            for row, (template, chosen) in zip(test[0], answers):
                slots = answer(template, chosen, spoken.get(row["clip"]))
                handle.write(json.dumps({"clip": row["clip"], "template": template,
                                         "slots": slots}) + "\n")
        print(f"{out}: {len(answers)} clips{extra}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
