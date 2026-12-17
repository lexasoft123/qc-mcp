#!/bin/bash
set -eu
cd "$(dirname "$0")"
dir="$1/Contents"
mkdir -p "$dir/MacOS"
cp Info.plist "$dir/"
xcrun clang -arch arm64 -arch x86_64 -mmacosx-version-min=11.0 -O2 -Wall -Werror -bundle \
  -framework CoreFoundation -framework CoreMIDI monitor.c -o "$dir/MacOS/PatchbayQC"
codesign --force --sign - "$1"
