"""Entry point for the unpacked trainer on all three platforms."""

import sys
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    # A signed Mac application must stay unchanged, including when it runs
    # from the read-only disk image.
    data = (Path.home() / "Library/Application Support/Kvit Voice Trainer"
            if sys.platform == "darwin" else root)
    workers, *args = sys.argv[1:]
    voices = ["--voices", str(root / "voices"), "--workers", workers]
    if not args or args[0] in ("--pair", "--setup"):
        import trainer_pair
        options = ["--state", str(data / "state"), *voices, "--yes", *args[1:]]
        if args[:1] == ["--pair"]:
            return trainer_pair.main(options)
        import trainer_setup
        return trainer_setup.main(trainer_pair.parse_args(options))
    if args[:1] in (["--help"], ["-h"]):
        print("Run without arguments for setup. Use --pair to pair in the terminal.\n")
    import adapt_show
    sys.argv = ["kvit-voice-trainer", "--python", sys.executable, *voices,
                "--work", str(data / "work"), *args]
    return adapt_show.main()


if __name__ == "__main__":
    raise SystemExit(main())
