# Kvit Voice Trainer

Kvit Voice Trainer teaches your converted Echo Show 8 the names of the devices and lists in your Home Assistant. It runs on your computer, creates practice speech with six different voices and trains a small model on it. When it's done, your Echo Show can recognise the commands on its own, and you can close the trainer.

You need a Windows, Mac or Linux computer with at least 8 GB of memory and about 7 GB of free disk space. A second Echo Show requires more space for its own practice speech and model. You don't need to install Python or any speech software, since the trainer includes them.

## Installing the trainer

Download the file for your computer from the [latest release](https://github.com/kvit-s/kvit-voice-trainer/releases/latest). The two "Source code" files on that page don't include Python, the voices or the speech software, so they don't run by themselves.

### Windows 10 or later, on Intel or AMD

Run `Kvit-Voice-Trainer-setup.exe`. If Windows complains that the publisher is unknown, select **More info → Run anyway**. You don't need to be an administrator. You can now open Kvit Voice Trainer from the Start menu.

To use the trainer without installing it, extract `kvit-voice-trainer.zip` to a folder you can write to. Double-click `kvit-voice-trainer.cmd` to launch it.

### Mac with Apple silicon, macOS 14 or later

Open the `Kvit-Voice-Trainer-macos-arm64.dmg` file, drag Kvit Voice Trainer to Applications and open it from there.

### Linux on Intel or AMD

You need a 64-bit desktop with glibc 2.28 or later and the standard C++ runtime. An X11 or XWayland display is also required. In the download folder, run:

```sh
tar -xzf kvit-voice-trainer-linux-x86_64.tar.gz
cd kvit-voice-trainer-linux-x86_64
./kvit-voice-trainer
```

## Preparing Home Assistant

- Sign the Echo Show in to Home Assistant using an administrator account. Home Assistant only shows the list of exposed devices to administrators.
- Go to Home Assistant's voice assistant settings, and expose the devices you want to control to Assist. The Echo Show can switch lights, switches, fans and on/off helpers.
- To start a scene or a script by name, as in "turn on movie night", expose it too. The trainer takes up to 30, starting with the ones in the Echo Show's room. It leaves out names that say they open, unlock or disarm something. This requires at least version 525554 of the Echo Show's software.
- To open blinds, set a thermostat or dim a light by voice, expose those too. The trainer takes blinds, curtains, shades, shutters and awnings, but not garage doors, gates, doors or windows. This requires at least version 526170 of the Echo Show's software.
- If you want to add items to your to-do lists by voice, expose them as well.
- Put your devices in rooms (called areas in Home Assistant). At least one area is required.

## Training your Echo Show

As soon as you pair the Echo Show, it sends your Home Assistant rooms and devices, the current states of the exposed devices and the items on the exposed lists to the trainer. The trainer stores all of this on your computer. The Home Assistant access token remains on the Echo Show and is never sent to the trainer.

1. Connect the computer and the Echo Show to the same home network, and open the trainer. If Windows asks if you want to allow networks to access **Python** or **pythonw.exe**, click **Allow**. That's the program running the trainer, which the Echo Show can't reach if you don't. On a Mac, allow access to the local network.
2. Open **Settings → Trainer** on the Echo Show. The first time, the Echo Show will display a code of ten characters. Keep that page open, type the code in the trainer and click **Pair**. If the Echo Show is already paired, tap **Train again** on it.
3. In the trainer, select the room the Echo Show is in (so it knows which light you are referring to by "turn on the light") and check the terms. To switch only devices in this room, tick **Only control devices in this room**.
4. Click **Start training**. This can take over an hour. Your Echo Show then downloads the model and restarts its app. Keep the trainer open until you see **Your Echo Show is ready**.

If you add or rename a device, a list or a scene later, or to use the new commands after an update, open the trainer, tap **Train again** on the Echo Show, and repeat steps 3 and 4.

## Connection problems

- Make sure the computer and the Echo Show are on the same network and that the Echo Show is signed in to Home Assistant.
- If you didn't click **Allow** on Windows, go to **Windows Security → Firewall & network protection → Allow an app through firewall** and click the **Change settings** button. Check both boxes for **python** and **pythonw.exe** and click **OK**. If you have other Python programs, **Details** will tell you which are in the trainer's folder. You need to be an administrator to do this.
- If you are using another firewall, allow the trainer to accept connections on TCP ports 10795 and 10796 and allow local network discovery.

## Getting help with an Echo Show

If your Echo Show doesn't work as it should, the trainer can write a problem report for the person helping you. The Echo Show has to be paired with the trainer, and needs at least version 525554 of its software to send its part.

1. In the trainer, click **Save problem report…** and choose where to save the file.
2. On the Echo Show, open **Settings → Trainer**. The report arrives within a minute. If you don't open that page, it can take five minutes.
3. Read the file before you send it to anyone. It contains the names of your devices, lists and rooms, commands the Echo Show understood recently, and addresses on your home network. It has no recordings, and passwords and access tokens are left out.

The trainer only saves the file on your computer. It doesn't send it anywhere. If the Echo Show doesn't answer, the file still contains what the trainer knows.

## Updating the Echo Show without internet

The Echo Show normally downloads its own updates. If your network prevents the Echo Show from accessing the internet, it can get them from the trainer once the two are paired. This requires at least version 1.1 of the trainer and at least version 524571 of the Echo Show's software.

1. Open the trainer and leave it open. If the computer has internet access, proceed to step 2. Otherwise click **Open update file…** and choose the update file you were given.
2. On the Echo Show, open **Settings → Device options** and tap **Check for updates**. If you didn't open a file, the trainer now downloads the update from blog.kvit.app. It only contacts that site when a paired Echo Show asks.
3. The Echo Show checks the update and installs it during the night. To install the update immediately, tap **Install update**. The Echo Show will reject update files that are not designed for it.

If you don't have an update file, you can download one on a different computer. Save <https://blog.kvit.app/echo-show/latest.json> and the other files it mentions (which are also available from the same address) to a single folder. Then open `latest.json` with **Open update file…**.

## Updating the trainer

If you installed the trainer on Windows or a Mac, install the new version over the old one. Your paired Echo Shows and their models are kept because the trainer stores them in a folder called `state`.

If you're using Linux or the ZIP version on Windows, extract the new version and move the `state` folder from the old folder to the new one before launching the trainer. If you're switching from the ZIP to the installer, untick the checkbox on the last page of the installer that starts the trainer. Then copy the `state` folder to the new installation folder and open the trainer.

| Computer | Where `state` is |
|---|---|
| Windows, installed | `%LOCALAPPDATA%\Programs\Kvit Voice Trainer`, unless you chose another folder |
| Windows, from the ZIP | beside `kvit-voice-trainer.cmd` |
| Mac | `~/Library/Application Support/Kvit Voice Trainer/` |
| Linux | beside `kvit-voice-trainer` |

You should keep this folder private. It contains the key that identifies your computer to the Echo Show and what each Echo Show sent you, with its practice speech and model. The Windows uninstaller will ask before it deletes this folder.

If you trained your Echo Show with version 1.0.0, tap **Train again** on it. A 1.0.0 model will make "turn on" and "turn off" both switch a device to its other state. Models made with version 1.0.1 or later distinguish between them.

## Training without an Echo Show

To train without connecting an Echo Show, click **Open saved terms…** in the trainer and select a saved file. For an Echo Show that you have paired, this will be the `names.json` file in the Echo Show's folder under `state/shows`. The trainer saves the model in `state/manual/work/` and doesn't send it to an Echo Show.

## Terminal commands

The following commands assume Linux. In Windows PowerShell, use `.\kvit-voice-trainer.cmd` instead of `./kvit-voice-trainer`. On a Mac, use `"/Applications/Kvit Voice Trainer.app/Contents/MacOS/Trainer"`.

To pair and train your Echo Show, close your trainer window and run the command below. Then open **Settings → Trainer** on the Echo Show and type its code in the terminal (or tap **Train again** if it's already paired). Training begins as soon as the terms reach the trainer. It will use the room set on the Echo Show.

```sh
./kvit-voice-trainer --pair
```

If you want to have the Echo Show switch only the devices in its room, add `--room-only`. If you want to reduce memory usage, add `--workers 1`. For the full list of options, run `--pair --help`.

To provide an update file, run this command and then tap **Check for updates** on the Echo Show. The command will end once the Echo Show has the file.

```sh
./kvit-voice-trainer --pair --update-file FILE
```

To save a problem report, run this command and open **Settings → Trainer** on the Echo Show.

```sh
./kvit-voice-trainer --pair --problem-report FILE
```

To try the training on an invented kitchen, run this command. This only generates 52 practice clips, so don't use this model on your Echo Show. On a Mac, supply the full path to `example.json`, in the app's `Contents/Resources/trainer` folder.

```sh
./kvit-voice-trainer --from-snapshot example.json --room kitchen --work trial --scale 0.001 --workers 2 --yes
```

To read the names straight from Home Assistant, create a long-lived access token in the profile of an administrator. Store it in a private text file, outside the trainer's folder. Substitute your address, file and room in this command. If your Home Assistant has an `https` address, use it instead of the `http` address, because an `http` address sends the token over your network unencrypted.

```sh
./kvit-voice-trainer --url http://homeassistant.local:8123 --token-file "$HOME/ha-token.txt" --room kitchen
```

If this training stops, rerun the same command and it will resume. If you changed names or rooms, run the command with `--fresh` added. The model is saved in `work/model/` and its settings in `work/settings.conf`. Use `--work` to save to another folder. Keep the `work` folder private too, since it contains what the trainer has read from Home Assistant.
