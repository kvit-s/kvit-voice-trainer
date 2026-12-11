#!/usr/bin/env python3
"""Write a trained selector as the files the Echo Show's recogniser loads.

`tools/template_select.py train` saves each network it trains as a PyTorch
checkpoint (`<name>-seed<N>.pt`, holding the weights and the list of values
each output chooses among). The recogniser on the Show (`show/recogniser/`)
cannot read that; it runs the network with ONNX Runtime and reads the value
lists from a plain text file. This writes, into one directory:

- `selector.onnx`: the network, taking Whistle's encoder rows as
  `rows` (1 x frames x 512) and giving one output per head, already turned into
  probabilities. Exported with PyTorch's newer exporter (`dynamo=True`) and the
  number of frames left free; the older exporter fixes it to the length of the
  example it traced, and the network then fails on any other clip length.
- `labels.tsv`: one line per output, its name and then its values, separated
  by tabs, in the order the network's outputs are in.
- `space.json`: the same lists as JSON, for the Python tools.

The recogniser's other files -- Whistle's model, Silero's voice-activity model
and the keyword list -- are not made here; `show/recogniser/README.md` says
where each comes from.

    tools/export_selector.py choices/items-vocabulary-outside-seed1.pt \\
        --out show/recogniser/models/
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from template_select import build_selector  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    arguments = parser.parse_args()

    import numpy as np
    import onnxruntime
    import torch

    saved = torch.load(arguments.checkpoint, weights_only=False)
    space = saved["space"]
    model = build_selector(space)
    model.load_state_dict(saved["state"])
    model.eval()

    class Probabilities(torch.nn.Module):
        """The selector on one clip with no padding, each output a distribution."""

        def __init__(self, selector):
            super().__init__()
            self.selector = selector

        def forward(self, x):
            pad = torch.zeros(x.shape[0], x.shape[1], dtype=torch.bool)
            return tuple(out.softmax(-1) for out in self.selector(x, pad))

    arguments.out.mkdir(parents=True, exist_ok=True)
    frames = torch.export.Dim("frames", min=2, max=400)
    program = torch.onnx.export(Probabilities(model), (torch.randn(1, 40, 512),),
                                dynamo=True, dynamic_shapes={"x": {1: frames}},
                                input_names=["rows"], output_names=list(space))
    onnx_path = arguments.out / "selector.onnx"
    program.save(str(onnx_path), external_data=False)
    with open(arguments.out / "labels.tsv", "w") as out:
        for head, values in space.items():
            out.write(head + "\t" + "\t".join(values) + "\n")
    with open(arguments.out / "space.json", "w") as out:
        json.dump(space, out)

    # The exported network must agree with the checkpoint on clips of a length
    # it was not traced with, which is the failure the older exporter had.
    session = onnxruntime.InferenceSession(str(onnx_path))
    worst = 0.0
    with torch.no_grad():
        for length in (12, 40, 75):
            rows = np.random.randn(1, length, 512).astype(np.float32)
            expected = Probabilities(model)(torch.from_numpy(rows))
            got = session.run(None, {"rows": rows})
            for e, g in zip(expected, got):
                worst = max(worst, float(np.abs(e.numpy() - g).max()))
    print(f"wrote {onnx_path} ({onnx_path.stat().st_size / 1e6:.1f} MB), "
          f"{len(space)} outputs, {len(space.get('item', []))} item values; "
          f"largest difference from the checkpoint {worst:.1e}")
    return 0 if worst < 1e-4 else 1


if __name__ == "__main__":
    sys.exit(main())
