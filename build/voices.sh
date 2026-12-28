#!/bin/sh
# Fetch only the listed Piper model files. Never use an unverified download.
set -eu
here=$(CDPATH='' cd "$(dirname "$0")" && pwd)
cache=$1
dest=$2
repo=https://huggingface.co/rhasspy/piper-voices/resolve/5041a7a49ae5b3a0f30e6837769eb03fdbb231bd/en
mkdir -p "$dest"
while read -r digest file; do
    if [ -n "${VOICES:-}" ]; then
        cp "$VOICES/$file" "$dest/$file"
    else
        mkdir -p "$cache"
        if [ ! -f "$cache/$file" ] || ! echo "$digest  $cache/$file" | sha256sum -c --status; then
            # en_US-joe-medium.onnx and its config share the same folder.
            speaker=${file#*-}
            quality=${file##*-}
            url=$repo/${file%%-*}/${speaker%-*}/${quality%%.*}/$file
            curl -fsSL --retry 3 -o "$dest/$file" "$url"
            echo "$digest  $dest/$file" | sha256sum -c --quiet
            cp "$dest/$file" "$cache/$file"
        else
            cp "$cache/$file" "$dest/$file"
        fi
    fi
done < "$here/voices.sha256"
(cd "$dest" && sha256sum -c "$here/voices.sha256")
