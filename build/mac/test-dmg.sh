#!/bin/bash
# Run in a fresh step, after the signing keychain and API key have been deleted.
set -euo pipefail
cd "$(dirname "$0")/../../dist"
dmg=Kvit-Voice-Trainer-macos-arm64.dmg
shasum -a 256 -c "$dmg.sha256"
xcrun stapler validate "$dmg"
spctl --assess --type open --context context:primary-signature --verbose "$dmg"

tmp=$(mktemp -d "${RUNNER_TEMP:?}/trainer-test.XXXXXXXX")
mount="$tmp/mount"
cleanup() {
    if [[ -d "$mount" ]]; then
        hdiutil detach "$mount" || return 1
    fi
    rm -rf "$tmp"
}
trap cleanup EXIT
hdiutil attach -readonly -nobrowse -mountpoint "$mount" "$dmg"
app="$mount/Kvit Voice Trainer.app"
codesign --verify --deep --strict "$app"
spctl --assess --type execute --verbose "$app"
"$app/Contents/MacOS/Trainer" --from-snapshot "$app/Contents/Resources/trainer/example.json" \
    --room kitchen --work "$tmp/trial" --scale 0.001 --workers 2 --yes
test -s "$tmp/trial/model/selector.onnx"
grep -Fxq 'pantry light' "$tmp/trial/model/keywords.txt"
grep -Fq 'groceries=todo.groceries' "$tmp/trial/settings.conf"
