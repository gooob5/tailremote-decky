#!/usr/bin/env bash
# Builds the TailRemote Deck Helper for every PC it runs on, into out/. Needs Go.
set -euo pipefail
cd "$(dirname "$0")"
V="$(sed -n 's/^  "version": "\(.*\)",$/\1/p' ../package.json)"
[ -n "$V" ] || { echo "no version in package.json" >&2; exit 1; }
mkdir -p ../out
for t in linux/amd64 linux/arm64 windows/amd64 windows/arm64; do
  os="${t%/*}" ext="" flags="-s -w -X main.Version=$V"
  if [ "$os" = windows ]; then ext=.exe flags="$flags -H windowsgui"; fi
  CGO_ENABLED=0 GOOS="$os" GOARCH="${t#*/}" go build -trimpath -buildvcs=false -ldflags "$flags" -o "../out/tailremote-deck-helper-$os-${t#*/}$ext" .
done
cp install-linux.sh install-windows.ps1 ../out/
