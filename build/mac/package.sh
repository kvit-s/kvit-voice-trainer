#!/bin/bash
# Shared by the hosted Mac signing job and the optional interactive Mac kit.
set -euo pipefail
umask 022
cd "$(dirname "$0")"
fail() { echo "$*" >&2; exit 1; }
output=$PWD
case "${1:-}" in
    --ci)
        [[ ${GITHUB_ACTIONS:-} == true && -f ${NOTARY_KEY_PATH:-} ]] ||
            fail "Run ci-sign.sh in GitHub Actions."
        output=$(cd ../../dist && pwd)
        ;;
    --check|"") ;;
    *) fail "Unknown option." ;;
esac
[[ "$(uname -s)-$(uname -m)" == Darwin-arm64 ]] || fail "Use an Apple silicon Mac in native mode."
version=$(sw_vers -productVersion)
[[ "${version%%.*}" -ge 14 ]] || fail "The trainer needs macOS 14 or later."
for tool in clang notarytool stapler; do
    xcrun --find "$tool" >/dev/null || fail "Install the Xcode command line tools. Missing $tool."
done

identities=$(security find-identity -v -p codesigning | awk '/"Developer ID Application: / {print $2}')
if [[ -z "$identities" ]]; then
    fail "This login has no usable Developer ID Application certificate with its private key. Check Keychain Access."
fi
identity=${SIGN_IDENTITY:-$identities}
if [[ "$identity" == *$'\n'* ]] || ! grep -Fxq "$identity" <<< "$identities"; then
    echo "Available Developer ID Application certificate fingerprints:"
    echo "$identities"
    fail "Set SIGN_IDENTITY to the fingerprint of one of these certificates."
fi
profile=${NOTARY_PROFILE:-kvit-voice-trainer}
archive=kvit-voice-trainer-macos-arm64.tar.gz
(cd "$output" && shasum -a 256 -c "$archive.sha256")
echo "The Mac, command line tools, signing identity and archive are ready."
if [[ "${1:-}" == --check ]]; then exit 0; fi

tmp=$(mktemp -d "${TMPDIR:-/tmp}/kvit-voice.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
title="Kvit Voice Trainer"
app="$tmp/image/$title.app"
contents="$app/Contents"
trainer="$contents/Resources/trainer"
mkdir -p "$contents/MacOS" "$trainer"
tar -xzf "$output/$archive" --strip-components 1 -C "$trainer"
cp Info.plist "$contents/Info.plist"
if [[ ${1:-} == --ci && -n ${RELEASE_TAG:-} ]]; then
    version=${RELEASE_TAG#v}
    plutil -replace CFBundleShortVersionString -string "${version%%-*}" "$contents/Info.plist"
    plutil -replace CFBundleVersion -string "${GITHUB_RUN_NUMBER:?}" "$contents/Info.plist"
fi
plutil -lint "$contents/Info.plist"
xcrun clang -arch arm64 -mmacosx-version-min=14.0 -O2 launcher.c -o "$contents/MacOS/Trainer"
ln -s /Applications "$tmp/image/Applications"

echo "Signing the bundled interpreter and libraries, then the app."
sign() { codesign --force --timestamp --options runtime --sign "$identity" "$1"; }
# Use Apple's Python to list Mach-O files by magic number. This also
# catches helper executables without a filename extension. Skip symbolic links.
xcrun python3 -I -B - "$trainer" > "$tmp/native" <<'PY'
import os, sys
from pathlib import Path
for path in Path(sys.argv[1]).rglob("*"):
    if path.is_symlink() or not path.is_file():
        continue
    with path.open("rb") as stream:
        magic = stream.read(4).hex()
    if magic in {"cffaedfe", "cafebabe", "cafebabf"}:
        sys.stdout.buffer.write(os.fsencode(path) + b"\0")
PY
[[ -s "$tmp/native" ]] || fail "The trainer contains no native files."
while IFS= read -r -d '' binary; do
    sign "$binary"
done < "$tmp/native"
sign "$app"
codesign --verify --deep --strict --verbose=2 "$app"

if [[ ${1:-} != --ci ]]; then
    # On GitHub, test the mounted image in a separate step without secrets.
    echo "Running a small training with the signed app and invented names."
    "$contents/MacOS/Trainer" --from-snapshot "$trainer/example.json" --room kitchen \
        --work "$tmp/trial" --scale 0.001 --workers 2 --yes
    test -s "$tmp/trial/model/selector.onnx"
    codesign --verify --deep --strict "$app"
fi
dmg="$tmp/$title.dmg"
hdiutil create -volname "$title" -srcfolder "$tmp/image" -format UDZO -fs HFS+ "$dmg"
codesign --force --timestamp --sign "$identity" --identifier app.kvit.voice-trainer.disk "$dmg"
codesign --verify --strict "$dmg"

if [[ ${1:-} == --ci ]]; then
    auth=(--key "$NOTARY_KEY_PATH" --key-id "${APPLE_NOTARY_KEY_ID:?}" --issuer "${APPLE_NOTARY_ISSUER_ID:?}")
    dest=Kvit-Voice-Trainer-macos-arm64.dmg
else
    echo "Apple needs the signed disk image to notarize it. This does not publish it."
    read -r -p "Send this build to Apple? [y/N] " answer
    [[ "$answer" == y || "$answer" == Y ]] || fail "Stopped before submission."
    if ! xcrun notarytool history --keychain-profile "$profile" >/dev/null; then
        echo "Use your Apple Account, team ID and an app-specific password in Apple's prompt."
        xcrun notarytool store-credentials "$profile"
    fi
    auth=(--keychain-profile "$profile")
    dest="$title $(date +%Y%m%d-%H%M%S).dmg"
fi
result="$tmp/notary.json"
xcrun notarytool submit "$dmg" "${auth[@]}" --wait --output-format json > "$result" || {
    cat "$result"
    fail "Apple's submission tool failed. Check the message above."
}
cat "$result"
if [[ "$(plutil -extract status raw -o - "$result")" != Accepted ]]; then
    xcrun notarytool log "$(plutil -extract id raw -o - "$result")" "${auth[@]}"
    fail "Apple did not accept the disk image."
fi
xcrun stapler staple "$dmg"
xcrun stapler validate "$dmg"
spctl --assess --type open --context context:primary-signature --verbose "$dmg"
cd "$output"
mv "$dmg" "$dest"
shasum -a 256 "$dest" > "$dest.sha256"
echo "Ready in $PWD/$dest"
