#!/usr/bin/env python3
"""Whistle's encoder output for every clip of a corpus, as the engine computes it.

Approaches 2 and 3 of `docs/template-selection.md` work on what Whistle's
encoder makes of a clip rather than on its transcript: 512 numbers for every
80 ms of audio, from the deployed quantised engine's own `embed` call, so a
method built on them runs on the stock engine with nothing changed. This writes
those rows for a corpus (a directory with `clips/*.wav`) into one compressed
array file: the clip names, how many rows each has, and the rows.

Needs Cactus Compute's `cactus-compute` package, or the older `cactus-needle`.
Since 2026-11-05 the older one can no longer download its engine, so it works
only where the engine is already cached; `cactus-compute` fixes its engine and
Whistle's model by version and checksum, and its model is the same file
(`docs/show-customer-setup.md`, "Whistle on Windows"). Either library starts its
own thread pool sized to the machine and has no setting for it, so do not pin
this to fewer cores than that pool: the threads then wait on each other and
every call takes seconds instead of hundredths of one
(`docs/whistle-and-phonon.md`). Both packages send usage counts to their maker
unless told not to, which this does.

    tools/whistle_embed.py <corpus> <out.npz>
"""

from __future__ import annotations

import os
import sys
import wave
from pathlib import Path

os.environ.setdefault("NEEDLE_TELEMETRY", "0")
os.environ.setdefault("CACTUS_TELEMETRY", "0")
os.environ.setdefault("DO_NOT_TRACK", "1")

import numpy as np  # noqa: E402


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    try:
        import cactus as whistle_package
    except ImportError:
        import needle as whistle_package

    corpus, out = Path(sys.argv[1]), Path(sys.argv[2])
    whistle = whistle_package.Whistle()
    arrays, lengths, names = [], [], []
    for clip in sorted((corpus / "clips").glob("*.wav")):
        with wave.open(str(clip)) as handle:
            pcm = np.frombuffer(handle.readframes(handle.getnframes()),
                                "<i2").astype("float32") / 32768.0
        if pcm.size < 1600:
            continue
        flat = np.asarray(whistle.embed(pcm[: 16000 * 30]), dtype=np.float32)
        rows = flat.reshape(-1, 512)
        arrays.append(rows.astype(np.float16))
        lengths.append(len(rows))
        names.append(clip.name)
    np.savez_compressed(out, names=np.array(names), lengths=np.array(lengths),
                        frames=np.concatenate(arrays))
    print(f"{out}: {len(names)} clips, {sum(lengths)} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
