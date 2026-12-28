#!/bin/sh
# Build a portable trainer on Linux. See BUILD.md for prerequisites.
set -eu
HERE=$(CDPATH='' cd "$(dirname "$0")" && pwd)
OUT=${OUT:-$HERE/dist}
CACHE=${CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/kvit-voice-trainer}

target=${1:-}
# Any remaining arguments to uv are specific to the target.
set --
case "$target" in
    windows-x86_64)
        platform=x86_64-pc-windows-msvc
        wheels=$platform
        tag=win_amd64
        digest=56c5c94db15eb622778bae9e9854b1d7eb6ba100f681ddc0f5b6c0f764a35d45
        torch_digest=c52adc3bd526ff7fc5bdcc58fc4a76e6214d09951b646ffe5256ebd7ba60cef1
        torch="torch-2.14.1%2Bcpu-cp312-cp312-win_amd64.whl"
        set -- "https://download-r2.pytorch.org/whl/cpu/$torch#sha256=$torch_digest"
        ;;
    macos-arm64)
        platform=aarch64-apple-darwin
        wheels=$platform
        tag=macosx_11_0_arm64
        digest=608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255
        export MACOSX_DEPLOYMENT_TARGET=14.0
        ;;
    linux-x86_64)
        platform=x86_64-unknown-linux-gnu
        wheels=x86_64-manylinux_2_28
        tag=manylinux2014_x86_64
        digest=482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad
        # Only PyTorch comes from its CPU index. Avoid the CUDA dependencies
        # of the default Linux build on PyPI.
        torch_digest=5a6363570c753812540a05eb82380e329469cbe668643e88111414c12627711f
        torch="torch-2.14.1%2Bcpu-cp312-cp312-manylinux_2_28_x86_64.whl"
        set -- "https://download-r2.pytorch.org/whl/cpu/$torch#sha256=$torch_digest"
        ;;
    *)
        echo "Usage: $0 windows-x86_64 | macos-arm64 | linux-x86_64" >&2
        exit 2
        ;;
esac

name=kvit-voice-trainer-$target
if [ "$target" = windows-x86_64 ]; then name=kvit-voice-trainer; fi
mkdir -p "$OUT" "$CACHE/downloads"
OUT=$(cd "$OUT" && pwd)
CACHE=$(cd "$CACHE" && pwd)
tmp=$(mktemp -d "$OUT/.build.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
stage=$tmp/$name
mkdir "$stage"

echo "== Python for $target"
release=20261215
version=3.12.16
if [ "$target" = windows-x86_64 ]; then
    release=20251205
    version=3.12.12
fi
python=cpython-$version+$release-$platform-install_only_stripped.tar.gz
archive=$CACHE/downloads/$python
if [ ! -f "$archive" ] || ! echo "$digest  $archive" | sha256sum -c --status; then
    curl -fsSL --retry 3 -o "$archive.part" \
        "https://github.com/astral-sh/python-build-standalone/releases/download/$release/$python"
    echo "$digest  $archive.part" | sha256sum -c --quiet
    mv "$archive.part" "$archive"
fi
tar -xzf "$archive" -C "$stage"

echo "== Libraries for $target"
site=$stage/python/lib/python3.12/site-packages
if [ "$target" = windows-x86_64 ]; then site=$stage/python/Lib/site-packages; fi
uv pip install --quiet --only-binary :all: --target "$site" --link-mode copy \
    --python-platform "$wheels" --python-version 3.12 -r "$HERE/requirements.txt" "$@"
# uv's optional command line tools would refer to the build host's Python.
rm -rf "${site:?}/bin"
sh "$HERE/build/contents.sh" "$stage" "$CACHE" "$site" "$tag"

if [ "$target" = windows-x86_64 ]; then
    sed 's/\r$//;s/$/\r/' "$HERE/kvit-voice-trainer.cmd" > "$stage/kvit-voice-trainer.cmd"
    echo "== $name.zip"
    (cd "$tmp" && 7z a -tzip -mx=5 "$name.zip" "$name" >/dev/null)
    (cd "$tmp" && sha256sum "$name.zip" > "$name.zip.sha256")
    mv "$tmp/$name.zip" "$tmp/$name.zip.sha256" "$OUT/"
    du -sh "$stage" "$OUT/$name.zip"
    exit 0
fi
install -m 755 "$HERE/kvit-voice-trainer" "$stage/"
echo "$target" > "$stage/platform"
echo "== $name.tar.gz"
compress=gzip
if command -v pigz >/dev/null; then compress='pigz -p 4'; fi
tar --owner=0 --group=0 --numeric-owner -I "$compress" -cf "$tmp/$name.tar.gz" -C "$tmp" "$name"
(cd "$tmp" && sha256sum "$name.tar.gz" > "$name.tar.gz.sha256")
mv "$tmp/$name.tar.gz" "$tmp/$name.tar.gz.sha256" "$OUT/"
du -sh "$stage" "$OUT/$name.tar.gz"
