# Kvit Voice Trainer

The trainer teaches a converted Echo Show 8 to recognise commands using your
Home Assistant device and list names. Your computer makes the practice speech
with six voices and trains the model. Once the Show has the model, it
recognises commands on its own. You can close the trainer.

Allow at least 8 GB of memory and about 7 GB of free disk space for the
first Show. Each additional Show needs room for its own practice speech and
model. The trainer includes Python and the speech software.

## Opening the trainer

Choose the package for your computer on the
[latest release page](https://github.com/kvit-s/kvit-voice-trainer/releases/latest).
Use the named package below. GitHub's source archives omit Python, the
speech software and voices.

- **Windows on Intel or AMD** — Run `Kvit-Voice-Trainer-setup.exe` and open
  Kvit Voice Trainer from the Start menu. Windows warns that the publisher is
  unknown. Choose **More info → Run anyway**. The installer doesn't need an
  administrator. To use the trainer without installing it, extract
  `kvit-voice-trainer.zip` to a folder you can write to and double-click
  `kvit-voice-trainer.cmd`.
- **Apple silicon, macOS 14 or later** — Open
  `Kvit-Voice-Trainer-macos-arm64.dmg`, drag Kvit Voice Trainer to
  Applications and open it there.
- **Linux on Intel or AMD** — Use a 64-bit desktop with glibc 2.28 or later,
  the standard C++ runtime and an X11 or XWayland display. Open a terminal
  in the download folder and run the Linux commands below.

For Linux, run

```sh
tar -xzf kvit-voice-trainer-linux-x86_64.tar.gz
cd kvit-voice-trainer-linux-x86_64
./kvit-voice-trainer
```

## Training with the Show

1. Connect your computer and Show to the same home network. Open the trainer.
   The first time, Windows asks whether networks may access **Python** or
   **pythonw.exe**, which runs the trainer. Click **Allow**, or the Show can't
   reach the trainer. On a Mac, allow local network access.
2. On the Show, open **Settings → Trainer**. If this is the first time,
   keep the page open, enter the ten characters in the trainer and click
   **Pair Show**. If the Show is already paired, tap **Train again** on it.
3. The Show sends its Home Assistant names to your computer. Its Home
   Assistant token stays on the Show. Select the room and check the names.
   The room determines what “turn on the light” means. Check **Only control
   devices in this room** to restrict switching to that room.
4. Click **Start training**. Keep the window open while the computer works.
   A full run may take over an hour. The Show checks for the model, downloads
   it and restarts. The trainer shows **Your Show is ready** when the Show
   confirms the version.

If the trainer can't find the Show, check that both are on the same network,
that the Show is signed into Home Assistant and that the computer allows
local discovery and incoming connections to the trainer on TCP ports 10795
and 10796. If you didn't click **Allow** on Windows, open **Windows Security →
Firewall & network protection → Allow an app through firewall**, click
**Change settings**, tick both boxes beside each **python** or **pythonw.exe**
entry and click **OK**. This needs an administrator. If you change device or
list names, tap **Train again**.

Keep the `state` folder private and keep it when updating the trainer. It
holds the computer's pairing identity and a folder for each Show with its
names, practice speech and model. On Windows and Linux it sits beside the
launcher. The Windows installer puts both in
`%LOCALAPPDATA%\Programs\Kvit Voice Trainer` unless you choose another folder.
Updating keeps `state`, and uninstalling asks before deleting it. To move from
the ZIP to the installer, copy your `state` folder there. On a Mac it is under
`~/Library/Application Support/Kvit Voice Trainer/`.

## Updates for the Show

The Show looks for its own updates on the internet. If your network keeps it
off the internet, it gets them from this computer. Pair it once, as above, and
keep the trainer open. On the Show, open **Settings → Device options** and tap
**Check for updates**. The trainer downloads the version from blog.kvit.app
and hands it to the Show. It contacts the site only when a paired Show asks.

If the computer has no internet either, click **Open update file…** and pick
the update you were given. You can also save
<https://blog.kvit.app/echo-show/latest.json> and the files it names from the
same address into one folder on another computer, and open `latest.json`.

The Show checks the update and installs it at night, or when you tap
**Install update** on it. It refuses files that weren't made for it.

In a terminal, `./kvit-voice-trainer --pair --update-file FILE` hands over a
file and stops when the Show has it.

## Updating from 1.0.0

A model trained with 1.0.1 tells “turn on” from “turn off”. With a model from
1.0.0, both switch a device to its other state. Install the new version over
the old one, open it, and on the Show open **Settings → Trainer** and tap
**Train again**. The Show stays paired. On Linux, or with the Windows ZIP, move
the `state` folder from the old folder into the new one first.

## Saved names and terminal commands

Choose **Open saved names** to train from a Home Assistant snapshot without
connecting to a Show. The trainer saves the result in `state/manual/work/`.
It doesn't send that result to a Show.

In the commands below, use `.\kvit-voice-trainer.cmd` in Windows PowerShell
in place of `./kvit-voice-trainer`. On Mac, use
`"/Applications/Kvit Voice Trainer.app/Contents/MacOS/Trainer"` in its place.
The Mac example is in the app's `Contents/Resources/trainer/example.json`.
Run `./kvit-voice-trainer --pair` to pair
in the terminal. Training starts automatically when the names arrive, using
the room from the Show. Add `--room-only` to restrict switching or
`--workers 1` to reduce memory use. Use `--pair --help` for other options.

For a small offline example, use the invented kitchen in `example.json`.
The example uses 41 practice clips. Keep this model off your Show.

```sh
./kvit-voice-trainer --from-snapshot example.json --room kitchen --work trial --scale 0.001 --workers 2 --yes
```

To read Home Assistant directly, save a long-lived access token from your
profile in a private text file outside the package. Substitute your home
address, file and room in this command.

```sh
./kvit-voice-trainer --url http://homeassistant.local:8123 --token-file "$HOME/ha-token.txt" --room kitchen
```

For direct training, run the same command again to resume. Add `--fresh`
after changing names or rooms. The trainer writes `selector.onnx`,
`labels.tsv`, `space.json` and `keywords.txt` in `work/model/` and settings
in `work/settings.conf`. Use `--work` to choose a different folder. The
optional `--show` command needs a Show set up for debugging and a separate
installation of Android Debug Bridge.
