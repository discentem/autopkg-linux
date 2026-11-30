#!/bin/sh
# Download apple-codesign (rcodesign) 0.29.0 for linux x86_64 into work/tools and verify its SHA-256.
set -eu
V=0.29.0; T=x86_64-unknown-linux-musl
D="$(cd "$(dirname "$0")/.." && pwd)/work/tools/rcodesign-dl"
mkdir -p "$D"; cd "$D"
B=https://github.com/indygreg/apple-platform-rs/releases/download/apple-codesign/$V
curl -fsSLO "$B/apple-codesign-$V-$T.tar.gz"
echo "dbe85cedd8ee4217b64e9a0e4c2aef92ab8bcaaa41f20bde99781ff02e600002  apple-codesign-$V-$T.tar.gz" | sha256sum -c -
tar xzf "apple-codesign-$V-$T.tar.gz"
echo "export AUTOPKG_RCODESIGN=$D/apple-codesign-$V-$T/rcodesign"
