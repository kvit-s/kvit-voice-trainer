# Building and releasing Kvit Voice Trainer

GitHub Actions builds, tests and publishes the Windows installer and ZIP, the Linux archive and the Mac disk image (which it also signs). You can build the Windows ZIP, the Linux archive and an unsigned Mac archive on your own Linux computer.

## Publishing a release

1. Go to the [Build and release Kvit Voice Trainer](https://github.com/kvit-s/kvit-voice-trainer/actions/workflows/build.yml) page and select **Run workflow** on `main`.
2. Enter a version that has not been used before (in the format of `v1.2.3`) and start it. When every check passes, the downloads appear under [Releases](https://github.com/kvit-s/kvit-voice-trainer/releases) and the workflow tags the tested commit.

If you push a tag such as `v1.2.3` yourself, this will start a release as well. If you push a tag such as `v1.2.3-rc1` you will create a public prerelease and the latest stable download will not be modified. A release requires the [signing credentials](#signing-credentials).

| What you do | What the workflow makes |
|---|---|
| Run it with a version, or push a version tag | A public release |
| Run it on `main` without a version | Preview packages, with the Mac disk image signed and notarized, kept for seven days |
| Push to `main`, or push a date tag such as `2026-12-10` | Unsigned packages, kept for seven days |

The previews are available as [workflow downloads](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts) for their run.

## Workflow checks

1. Three Linux runners build the three archives. A Windows, a Linux and an Apple silicon [runner](https://docs.github.com/en/actions/reference/runners/github-hosted-runners) then each check the checksum of their package, unpack it, load the setup window's code, run the pairing command's help and train on the example kitchen. The names in that kitchen are invented, so no Show or Home Assistant is required. The next two steps start only after all six jobs pass.
2. A Windows runner builds the installer from the tested ZIP using Inno Setup (`build/windows/`), installs the trainer, checks that all the files from the ZIP are present and have the correct size, trains on the example kitchen, installs again on top of the previous installation and uninstalls. Because the installer is unsigned, Windows will show a warning to the user upon opening it.
3. An Apple silicon runner re-checks the tested Mac archive's checksum and builds the Mac app from it. It signs the program files, the app and the disk image with a Developer ID Application certificate. It sends the image to Apple for notarization and attaches Apple's ticket. It then removes the signing keys, checks the ticket, the signature and Gatekeeper, and trains from the mounted image.
4. The publishing job checks the checksums again and makes sure the tag points to the tested commit. It is the only job allowed to write to the repository. It publishes the Windows installer and ZIP file, the Linux archive, the Mac disk image and `SHA256SUMS.txt`.

If any checks fail, the release isn't published. Packages that have already been built will remain with the workflow run as downloads.

To build the Windows installer for a version that has already been published, run the **Build the Windows installer** workflow in Actions with its tag. This uses the ZIP of that release and saves the installer as a workflow download. It only works for `v1.0.1` onwards, as the test expects a model that can tell the difference between "on" and "off".

## Signing credentials

The Mac job uses six secrets from the `release` environment. The `release` environment should only be usable from `main` and `v*` tags. If a secret doesn't exist, the job fails.

| Secret | Contents |
|---|---|
| `APPLE_DEV_ID_CERT_P12` | the certificate and its private key, as base64 PKCS#12 |
| `APPLE_DEV_ID_CERT_PASSWORD` | the password of that file |
| `KEYCHAIN_PASSWORD` | a random password for the temporary keychain |
| `APPLE_NOTARY_KEY_P8` | an App Store Connect team API key, as PEM or base64 |
| `APPLE_NOTARY_KEY_ID` | the ID of that key |
| `APPLE_NOTARY_ISSUER_ID` | the issuer ID of that key |

## Building on your own computer

You need Linux on x86-64 with Python 3.12, uv, curl, gzip and GNU tar, coreutils and findutils. The Windows package also requires 7-Zip (`7z`). The build uses pigz if it is installed. In a clean checkout, run the command for each package you want to build:

```sh
sh build.sh windows-x86_64
sh build.sh linux-x86_64
sh build.sh macos-arm64
```

Each command writes one archive and its SHA-256 checksum to `dist/`. It downloads Python, the libraries in `requirements.txt`, six Piper voices, and the Whistle engine and model. The build command checks Python and the voices against checksums in this repository, and the Cactus package checks the engine and model. The sources and licences of the software are listed in `NOTICE.md`.

| Variable | Effect |
|---|---|
| `CACHE` | where downloads are kept, instead of `kvit-voice-trainer` in `$XDG_CACHE_HOME` or `~/.cache` |
| `OUT` | where packages are written, instead of `dist/` |
| `VOICES` | a folder that already has the twelve files named in `build/voices.sha256`, which the build checks before it uses them |

When you add a file to the application, add its path (relative to `app/`) to `build/app-files.txt`.

To test an archive, put it and its checksum in `dist/` and run this on the operating system it is for. This does not test the Windows installer or the Mac disk image. On Windows, write `python` instead of `python3`.

```sh
python3 build/smoke.py dist
```

To run the unsigned Mac archive during development, copy it to an Apple silicon Mac with macOS 14 or later. In the folder that has it, run these commands in Terminal, and make sure that Terminal is running natively (not under Rosetta).

```sh
tar -xzf kvit-voice-trainer-macos-arm64.tar.gz
cd kvit-voice-trainer-macos-arm64
./kvit-voice-trainer
```
