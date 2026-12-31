# Contents and licences

The training scripts in `app/` and the launchers are part of this project, and the `LICENSE` file contains their licence. The voices, the speech model, the programs and the libraries in the package are the work of others, and are under their respective licences. The build does not include the command-line tools of the libraries. The program files in the Mac app are also signed.

## The voices in `voices/`

The trainer makes its practice speech using six Piper voices, each trained on the recordings in the table. The licence in the table is that of the recordings, as Piper's own model card for the voice states it.

| Voice | Recordings | Licence |
|---|---|---|
| [en_US-libritts_r-medium](https://huggingface.co/rhasspy/piper-voices/blob/5041a7a49ae5b3a0f30e6837769eb03fdbb231bd/en/en_US/libritts_r/medium/MODEL_CARD) | LibriTTS-R | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| [en_GB-vctk-medium](https://huggingface.co/rhasspy/piper-voices/blob/5041a7a49ae5b3a0f30e6837769eb03fdbb231bd/en/en_GB/vctk/medium/MODEL_CARD) | CSTR VCTK Corpus | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| [en_GB-alba-medium](https://huggingface.co/rhasspy/piper-voices/blob/5041a7a49ae5b3a0f30e6837769eb03fdbb231bd/en/en_GB/alba/medium/MODEL_CARD) | Alba (as listed in its model card) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| [en_GB-southern_english_female-low](https://huggingface.co/rhasspy/piper-voices/blob/5041a7a49ae5b3a0f30e6837769eb03fdbb231bd/en/en_GB/southern_english_female/low/MODEL_CARD) | as listed in its model card | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) |
| [en_US-joe-medium](https://huggingface.co/rhasspy/piper-voices/blob/5041a7a49ae5b3a0f30e6837769eb03fdbb231bd/en/en_US/joe/medium/MODEL_CARD) | as listed in its model card | CC0 |
| [en_US-kristin-medium](https://huggingface.co/rhasspy/piper-voices/blob/5041a7a49ae5b3a0f30e6837769eb03fdbb231bd/en/en_US/kristin/medium/MODEL_CARD) | as listed in its model card | public domain |

## The programs in `python/`

These are the programs and libraries that the trainer uses directly.

| Part | Licence | Source |
|---|---|---|
| Python, from python-build-standalone | PSF licence and the licences its build lists | https://github.com/astral-sh/python-build-standalone |
| Piper (`piper-tts`) | GPL version 3 or later | https://github.com/OHF-Voice/piper1-gpl |
| espeak-ng, inside Piper, which turns words into speech sounds | GPL version 3 or later | https://github.com/espeak-ng/espeak-ng, commit `724808c` |
| PyTorch | BSD-3-Clause, with parts under other licences | https://github.com/pytorch/pytorch |
| ONNX Runtime | MIT | https://github.com/microsoft/onnxruntime |
| ONNX | Apache 2.0 | https://github.com/onnx/onnx |
| ONNX Script | MIT | https://pypi.org/project/onnxscript/ |
| NumPy | BSD-3-Clause, with parts under other licences | https://github.com/numpy/numpy |
| python-soxr, with its modified copy of libsoxr | LGPL 2.1 or later | https://github.com/dofuuz/python-soxr and https://github.com/dofuuz/soxr |
| websockets | BSD-3-Clause | https://github.com/python-websockets/websockets |
| cryptography | Apache 2.0 or BSD-3-Clause | https://github.com/pyca/cryptography |
| zeroconf | LGPL 2.1 or later | https://github.com/python-zeroconf/python-zeroconf |
| Cactus Compute's `cactus-compute`, which runs Whistle | Apache 2.0 | https://github.com/cactus-compute/cactus |

The package also contains the smaller libraries that these depend on, such as Pillow, protobuf and SymPy. Each library has a `.dist-info` folder that names its version and licence. The licence text is in that folder or in the library's folder. The folders are here:

- On Windows: `python/Lib/site-packages/`
- On Mac and Linux: `python/lib/python3.12/site-packages/`

The source code for each GPL and LGPL part is at the address in the table above. The version is the one in the part's `.dist-info` folder. The version of espeak-ng is the commit in the table above.

## The speech model in `cache/`

[Whistle](https://huggingface.co/Cactus-Compute/whistle) (by Cactus Compute) converts speech to numbers for the trainer. It is licensed under Apache 2.0.
