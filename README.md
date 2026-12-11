# Echo Show trainer

A Windows program that teaches an Echo Show the names in your home.

The Echo Show this is for is a first-generation Echo Show 8 converted to work with Home Assistant
on its own: it hears its wake word, works out which command was spoken on its own processor, and
calls your Home Assistant directly, with nothing sent to Amazon or anywhere else. Working out the
command is done by a small network that has to know the names your Home Assistant uses for your
devices, lists and rooms. This program makes that network for your house: it reads the names,
makes about 41,000 short spoken practice commands with them in a range of voices, trains the
network on them, and writes the files the Show loads.

## Running it

Download `echo-show-trainer.zip` from this repository's Releases and unpack it anywhere. It holds
its own Python and every library it needs, so nothing else is installed. Then, in that folder:

```bat
echo-show-trainer.cmd --url http://homeassistant.local:8123 --token-file ha-token.txt --room kitchen
```

- `--token-file` is a file holding a Home Assistant long-lived access token (your profile page in
  Home Assistant, "Long-lived access tokens"). `--from-snapshot <file>` reads the names from a
  saved copy instead.
- `--room` is the Home Assistant area the Show stands in, so that "the light" means that room's.
- It lists the names it found and asks before training; `--yes` skips the question.

The result is in `work\model\` (the network, its value lists and its keywords) and
`work\settings.conf` (the device and list names the Show acts on). Run it again after adding or
renaming devices or lists.

## What it needs

- Windows on a 64-bit processor, about 7 GB of free disk (the unpacked program, and the practice
  audio it leaves in `work\`, which can be deleted once the Show has its files), and at least 8 GB
  of memory. It starts one speech-making worker for every 2 GB of memory free at the time.
- Time: an hour or more. It runs on the processor alone, so a graphics card does not help; it took
  a little over an hour on a 28-thread desktop processor, and a smaller PC takes longer.

## What it reads and sends

It reads the names of the devices, lists and areas your Home Assistant exposes to its voice
assistant, and the items on your to-do lists, from your Home Assistant and nowhere else. It sends
nothing anywhere: it downloads nothing while it runs, and the usage reporting of the libraries
inside it is switched off.

## What is in this repository

The training scripts (`app/`) and the launcher, as they are in the release. The release itself is
built with Python, PyTorch, Piper, Cactus Compute's Whistle speech encoder and six Piper voices
added; `NOTICE.md` lists every part, its licence and where its source is.

The scripts are under the GNU General Public License, version 3 (`LICENSE`).
