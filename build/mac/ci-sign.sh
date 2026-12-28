#!/bin/bash
# Only this step in the release job receives the six GitHub environment secrets.
set +x
set -euo pipefail
fail() { echo "$*" >&2; exit 1; }

[[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == kvit-s/kvit-voice-trainer ]] ||
    fail "Use the trainer's GitHub Actions signing job."
case "${GITHUB_EVENT_NAME:-}:${GITHUB_REF:-}" in
    workflow_dispatch:refs/heads/main|push:refs/tags/v*) ;;
    *) fail "Signing requires a manual run on main or a v* tag." ;;
esac
for name in APPLE_DEV_ID_CERT_P12 APPLE_DEV_ID_CERT_PASSWORD KEYCHAIN_PASSWORD \
            APPLE_NOTARY_KEY_P8 APPLE_NOTARY_KEY_ID APPLE_NOTARY_ISSUER_ID; do
    [[ -n ${!name:-} ]] || fail "Missing GitHub release secret $name."
done
export -n APPLE_DEV_ID_CERT_P12 APPLE_DEV_ID_CERT_PASSWORD KEYCHAIN_PASSWORD APPLE_NOTARY_KEY_P8

umask 077
work=$(mktemp -d "${RUNNER_TEMP:?}/trainer-sign.XXXXXXXX")
keychain="$work/signing.keychain-db"
cleanup() {
    security delete-keychain "$keychain" >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
export NOTARY_KEY_PATH="$work/notary.p8"
printf '%s' "$APPLE_DEV_ID_CERT_P12" | base64 --decode > "$work/identity.p12"
header='-----BEGIN PRIVATE KEY-----'
if [[ "$APPLE_NOTARY_KEY_P8" == "$header"* ]]; then
    printf '%s\n' "$APPLE_NOTARY_KEY_P8" > "$NOTARY_KEY_PATH"
else
    printf '%s' "$APPLE_NOTARY_KEY_P8" | base64 --decode > "$NOTARY_KEY_PATH"
fi
grep -q "^$header" "$NOTARY_KEY_PATH" ||
    fail "APPLE_NOTARY_KEY_P8 must contain the App Store Connect private key or its base64."
security create-keychain -p "$KEYCHAIN_PASSWORD" "$keychain"
security set-keychain-settings -lut 7200 "$keychain"
security unlock-keychain -p "$KEYCHAIN_PASSWORD" "$keychain"
security import "$work/identity.p12" -P "$APPLE_DEV_ID_CERT_PASSWORD" -T /usr/bin/codesign \
    -t cert -f pkcs12 -k "$keychain"
rm "$work/identity.p12"
security set-key-partition-list -S apple-tool:,apple: -k "$KEYCHAIN_PASSWORD" "$keychain" >/dev/null
# This runner is disposable. Limit the identity search to this job's keychain.
security list-keychains -d user -s "$keychain"
bash "$(dirname "$0")/package.sh" --ci
