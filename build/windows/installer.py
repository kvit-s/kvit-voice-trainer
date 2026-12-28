"""Build the Windows installer from the tested ZIP, and try it on a disposable PC.

    python installer.py build dist --version 1.0.0 --iscc ISCC.exe
    python installer.py test dist

`test` installs, updates and uninstalls the real product for the current user.
It only runs on GitHub's machines, so it can't replace someone's own copy.
"""

import argparse
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import smoke  # noqa: E402

SETUP = "Kvit-Voice-Trainer-setup.exe"
NAME = "Kvit Voice Trainer"
UNINSTALL = (r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
             r"\{C5A0B8E4-6E0B-4D7B-9C1E-2F4B7A93D618}_is1")
SILENT = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]


def build(dist: Path, version: str, iscc: str) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?", version):
        raise ValueError(f"Not a version: {version}")
    archive = dist / smoke.PACKAGES["win32"]
    smoke.check_archive(archive)
    with tempfile.TemporaryDirectory() as temp:
        with ZipFile(archive) as bundle:
            bundle.extractall(temp)
        stage, = Path(temp).iterdir()
        subprocess.run([iscc, "/Qp", f"/DVersion={version}", f"/DStageDir={stage}",
                        f"/DOutputDir={dist.resolve()}", str(HERE / "installer.iss")], check=True)
    setup = dist / SETUP
    with setup.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    Path(f"{setup}.sha256").write_text(f"{digest}  {SETUP}\n", newline="\n")
    print(f"{setup}: {setup.stat().st_size / 1e6:.0f} MB")


def registered():
    """The folder and version Windows lists for the installed trainer, or None."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL) as key:
            return (Path(winreg.QueryValueEx(key, "InstallLocation")[0]),
                    winreg.QueryValueEx(key, "DisplayVersion")[0])
    except FileNotFoundError:
        return None


def check(condition: bool, what: str) -> None:
    print(f"{'ok  ' if condition else 'FAIL'} {what}", flush=True)
    if not condition:
        raise SystemExit(1)


def test(dist: Path) -> None:
    if os.getenv("GITHUB_ACTIONS") != "true":
        raise SystemExit("This installs and removes the real trainer. It only runs on GitHub's machines.")
    setup = (dist / SETUP).resolve()
    smoke.check_archive(setup)
    shortcut = Path(os.environ["APPDATA"], "Microsoft/Windows/Start Menu/Programs", f"{NAME}.lnk")
    check(registered() is None, "the trainer isn't installed yet")

    subprocess.run([setup, *SILENT], check=True)
    folder, version = registered()
    check(folder == Path(os.environ["LOCALAPPDATA"], "Programs", NAME), f"installed in {folder}")
    check(shortcut.is_file(), "the Start menu has a shortcut")
    with ZipFile(dist / smoke.PACKAGES["win32"]) as bundle:
        wrong = [i.filename for i in bundle.infolist() if not i.is_dir()
                 and (not (path := folder / i.filename.split("/", 1)[1]).is_file()
                      or path.stat().st_size != i.file_size)]
    check(not wrong, f"every file of the ZIP is installed {wrong[:3]}")
    smoke.check_trainer(folder)

    # An update replaces the program and keeps pairings and models.
    kept = folder / "state/paired.json"
    kept.parent.mkdir()
    kept.write_text("{}")
    stale = folder / "app/tools/from_an_older_version.py"
    stale.touch()
    subprocess.run([setup, *SILENT], check=True)
    check(registered() == (folder, version), f"updated in place to {version}")
    check(kept.is_file() and not stale.exists(), "the update kept pairings and removed old program files")

    subprocess.run([folder / "unins000.exe", *SILENT], check=True)
    # A copy of the uninstaller finishes the work after the first one exits.
    deadline = time.monotonic() + 120
    while (folder / "unins000.exe").exists() and time.monotonic() < deadline:
        time.sleep(1)
    check(registered() is None and not shortcut.exists(), "uninstalled")
    left = sorted(p.name for p in folder.iterdir())
    check(left == ["state", "trial"], f"only the person's own folders are left: {left}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("build", "test"))
    parser.add_argument("dist", type=Path)
    parser.add_argument("--version", default="0.0.0-preview")
    parser.add_argument("--iscc", default="ISCC.exe")
    options = parser.parse_args()
    if options.action == "build":
        build(options.dist, options.version, options.iscc)
    else:
        test(options.dist)
