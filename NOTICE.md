# What this trainer contains, and under which licences

The training scripts in `app/` are this project's. Everything else in this folder is other people's
work, included unchanged under the licence named here.

## The voices in `voices/`

The trainer makes its practice speech with these Piper voices. Each was trained on the recordings
named, under the licence those recordings carry, as Piper's own model cards state
(https://huggingface.co/rhasspy/piper-voices).

| Voice | Recordings | Licence |
|---|---|---|
| en_US-libritts_r-medium | LibriTTS-R | CC BY 4.0 |
| en_GB-vctk-medium | CSTR VCTK Corpus | CC BY 4.0 |
| en_GB-alba-medium | Alba (as listed in its model card) | CC BY 4.0 |
| en_GB-southern_english_female-low | as listed in its model card | CC BY-SA 4.0 |
| en_US-joe-medium | as listed in its model card | CC0 |
| en_US-kristin-medium | as listed in its model card | public domain |

CC BY 4.0: https://creativecommons.org/licenses/by/4.0/ ; CC BY-SA 4.0:
https://creativecommons.org/licenses/by-sa/4.0/

## The programs in `python/`

| Part | Licence | Source |
|---|---|---|
| Python, from python-build-standalone | PSF licence and the licences its build lists | https://github.com/astral-sh/python-build-standalone |
| Piper (`piper-tts`) | GPL version 3 | https://github.com/OHF-Voice/piper1-gpl |
| espeak-ng, inside Piper, which turns words into speech sounds | GPL version 3 | https://github.com/espeak-ng/espeak-ng |
| PyTorch | BSD-3-Clause | https://github.com/pytorch/pytorch |
| ONNX Runtime | MIT | https://github.com/microsoft/onnxruntime |
| ONNX, onnxscript | Apache 2.0, MIT | https://github.com/onnx |
| NumPy | BSD-3-Clause | https://github.com/numpy/numpy |
| soxr (python-soxr) | LGPL 2.1 | https://github.com/dofuuz/python-soxr |
| websockets | BSD-3-Clause | https://github.com/python-websockets/websockets |
| cryptography | Apache 2.0 or BSD-3-Clause | https://github.com/pyca/cryptography |
| zeroconf | LGPL 2.1 or later | https://github.com/python-zeroconf/python-zeroconf |
| Cactus Compute's `cactus-compute` and Whistle's model | Apache 2.0, as published | https://github.com/cactus-compute/cactus |

The source of every GPL and LGPL part is at the address given, at the version recorded in
`python/Lib/site-packages/*.dist-info` on Windows or
`python/lib/python3.12/site-packages/*.dist-info` on macOS and Linux.
