#!/bin/bash
# Build the private macOS audio backend before electron-builder signs the app.
set -euo pipefail
mkdir -p "$1"
dest=$(cd "$1" && pwd)
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"

# PortAudio v19.7.0 and the macOS binding from uv.lock. Verify both before extraction.
curl -fsSL --retry 3 https://codeload.github.com/PortAudio/portaudio/tar.gz/147dd722548358763a8b649b3e4b41dfffbcfbb6 -o pa.tar.gz
curl -fsSL --retry 3 https://files.pythonhosted.org/packages/b6/84/85e719d49cf98b2f406d9ac9c338892286c4448eb42ef0b2625ccf159616/sounddevice-0.5.6-py3-none-macosx_10_6_x86_64.macosx_10_6_universal2.whl -o sd.whl
shasum -a 256 -c <<'HASHES'
95457b809ce60d4d4790f84bb692e271f644e59d8adf96feb988c89ab52a506a  pa.tar.gz
e3aef00ad8b1d1740eb66d9a7671eab88a4d2b8fa4ab33498d742e63b65c309c  sd.whl
HASHES

tar -xzf pa.tar.gz --strip-components=1
patch -p1 < "$here/global-rate.patch"
lib="$dest/libportaudio.dylib"
xcrun clang -dynamiclib -arch arm64 -arch x86_64 -mmacosx-version-min=11.0 -O3 \
  -DNDEBUG -DPA_USE_COREAUDIO -DPA_LITTLE_ENDIAN -Iinclude -Isrc/common -Isrc/os/unix \
  src/common/*.c src/os/unix/*.c src/hostapi/coreaudio/*.c src/hostapi/skeleton/pa_hostapi_skeleton.c \
  -framework CoreAudio -framework AudioToolbox -framework AudioUnit -framework CoreFoundation \
  -framework CoreServices -install_name @rpath/libportaudio.dylib -o "$lib"
codesign --force --sign - "$lib"
cp LICENSE.txt "$dest/LICENSE-PortAudio.txt"
unzip -p sd.whl sounddevice-0.5.6.dist-info/licenses/LICENSE > "$dest/LICENSE-sounddevice.txt"

# Only replace sounddevice's library search. A system or venv PortAudio would
# bypass the fix. Keep both Python files private to qc_mcp._coreaudio.
unzip -p sd.whl _sounddevice.py > "$dest/_sounddevice.py"
unzip -p sd.whl sounddevice.py > sounddevice.py
patch -p1 < "$here/binding.patch"
cp sounddevice.py "$dest/__init__.py"
