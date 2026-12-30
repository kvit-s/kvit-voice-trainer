"""Check one downloaded trainer using the operating system it was built for."""

import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

PACKAGES = {
    "win32": "kvit-voice-trainer.zip",
    "darwin": "kvit-voice-trainer-macos-arm64.tar.gz",
    "linux": "kvit-voice-trainer-linux-x86_64.tar.gz",
}


def check_archive(archive: Path) -> None:
    checksum = hashlib.sha256()
    with archive.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
    if Path(f"{archive}.sha256").read_text().split() != [checksum.hexdigest(), archive.name]:
        raise ValueError(f"Wrong checksum or filename for {archive}")


def check_trainer(folder: Path) -> None:
    windows = sys.platform == "win32"
    python = folder / ("python/python.exe" if windows else "python/bin/python3")
    launcher = folder / ("kvit-voice-trainer.cmd" if windows else "kvit-voice-trainer")
    env = dict(os.environ, OMP_NUM_THREADS="2", PYTHONUTF8="1", HF_HUB_OFFLINE="1")
    # Load the window dependencies without opening a window or advertising a trainer.
    subprocess.run([python, "-I", "-B", "-c",
                    ("import sys; sys.path.insert(0, 'app/tools'); import trainer_setup as setup; "
                    "print('Tcl', setup.tk.Tcl().eval('info patchlevel'))")],
                   cwd=folder, check=True, env=env)
    subprocess.run([launcher, "--pair", "--help"], cwd=folder, check=True, env=env)
    subprocess.run([launcher, "--from-snapshot", "example.json", "--room", "kitchen",
                    "--work", "trial", "--scale", "0.001", "--workers", "2", "--yes"],
                   cwd=folder, check=True, env=env)
    trial = folder / "trial"
    for name in ("selector.onnx", "labels.tsv", "space.json", "keywords.txt"):
        if not (trial / "model" / name).stat().st_size:
            raise ValueError(f"Empty output file {name}")
    if "groceries=todo.groceries" not in (trial / "settings.conf").read_text():
        raise ValueError("Missing kitchen list in the generated settings")
    if "state\ton\toff" not in (trial / "model/labels.tsv").read_text().splitlines():
        raise ValueError("The model can't tell on from off")
    if "pantry light" not in (trial / "model/keywords.txt").read_text().splitlines():
        raise ValueError("Missing pantry light in the model keywords")
    print("The trainer produced a model and settings for the sample kitchen.")


def main(downloads: Path) -> None:
    archive = downloads / PACKAGES[sys.platform]
    check_archive(archive)
    with tempfile.TemporaryDirectory() as temp:
        if sys.platform == "win32":
            with ZipFile(archive) as bundle:
                bundle.extractall(temp)
        else:
            subprocess.run(["tar", "-xzf", archive, "-C", temp], check=True)
        folder, = Path(temp).iterdir()
        check_trainer(folder)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
