# Kvit Voice Trainer releases

GitHub Actions builds the Windows installer and ZIP, Linux archive and signed
Mac disk image. The release process runs entirely on GitHub's machines.

## Publication

In [Actions](https://github.com/kvit-s/kvit-voice-trainer/actions/workflows/build.yml),
choose **Run workflow** on `main`. Enter a new version such as `v1.0.0` to
publish on [GitHub Releases](https://github.com/kvit-s/kvit-voice-trainer/releases).
GitHub creates the tag at the tested commit. Pushing a version tag directly
also starts publication. A version such as `v1.0.0-rc1` creates a public
prerelease and leaves the latest stable download unchanged.

Leave the version blank for a signed and notarized preview. GitHub stores
the [workflow downloads](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts)
for seven days. A push to `main` or a date tag like `2026-12-10` runs
the build and training tests without signing or publishing.

## Checks before publication

1. Linux runners build all three archives. Separate
   [GitHub runners](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
   on Windows, Linux and Apple silicon verify each checksum and unpack
   the corresponding archive. They load the setup code, check the pairing
   command and train on the example kitchen. These checks use invented
   names and don't require a Show or a Home Assistant connection.
2. After all six jobs pass, a Windows runner builds the installer from the
   tested ZIP with Inno Setup (`build/windows/`). It installs the trainer,
   compares every file with the ZIP, trains on the example kitchen, updates
   over the installation and uninstalls it. The installer isn't code-signed,
   so Windows shows a warning when someone opens it. To make the installer
   for a version that is already published, run **Build the Windows installer**
   in Actions with its tag. It uses that release's ZIP and saves the installer
   as a workflow download.
3. A hosted Apple silicon Mac downloads the tested
   Mac archive and verifies its checksum. It builds the Finder launcher
   and signs the native files, application and disk image with a Developer
   ID Application certificate. It submits the image to Apple, waits for
   acceptance and attaches the ticket. After removing the signing keys, it
   checks the ticket, Gatekeeper and the app signature, then trains from the
   mounted image.
4. For a versioned run, GitHub verifies the download checksums and
   the tag's commit. Only the publication job has permission to write to
   the repository. It publishes the Windows installer and ZIP, Linux archive, notarized
   Mac disk image and `SHA256SUMS.txt`. If any required check fails, the
   workflow stops before publication.

## Signing credentials

The signing step requires six secrets in the `release` environment.
Restrict access to the `main` branch and `v*` tags. Store the certificate
and private key as base64 PKCS#12 in `APPLE_DEV_ID_CERT_P12`, its password
in `APPLE_DEV_ID_CERT_PASSWORD` and a random password for the temporary
keychain in `KEYCHAIN_PASSWORD`. For the App Store Connect team API key,
use `APPLE_NOTARY_KEY_P8` (PEM or base64), `APPLE_NOTARY_KEY_ID` and
`APPLE_NOTARY_ISSUER_ID`. Missing credentials stop the signing job.

## Optional development builds

Use a Linux x86-64 machine with Python 3.12, uv, curl, GNU tar, GNU
coreutils, gzip and 7-Zip (`7z`). The build uses pigz if available.
From a clean checkout, run the command for each package you want.

```sh
sh build.sh windows-x86_64
sh build.sh linux-x86_64
sh build.sh macos-arm64
```

Each command writes the archive and its SHA-256 checksum in `dist/`.
The build fetches Python, the libraries in `requirements.txt`, six Piper
voices and the Whistle engine and model. It checks the downloaded Python
and voices against pinned checksums. Cactus checks the engine and model.
See `NOTICE.md` for sources and licences.

The default download cache is `~/.cache/kvit-voice-trainer`. Set `CACHE`
to change it or `OUT` to change the output folder. If you already have the
twelve files in `build/voices.sha256`, set `VOICES` to their folder. The
build checks their contents before using them. When adding application
files, include their paths relative to `app/` in `build/app-files.txt`.

For development on Apple silicon, extract the unsigned Mac archive
with `tar -xzf kvit-voice-trainer-macos-arm64.tar.gz` and run
`./kvit-voice-trainer` in the extracted folder using native Terminal.
To repeat a package test, put the matching archive and checksum in `dist/`
and run `python3 build/smoke.py dist` on the target operating system.
Use `python` on Windows.
