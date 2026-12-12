#!/usr/bin/env bash
# Rebuild relay/static/crypto.js from pinned @noble versions (needs Node.js and npm).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cd "$WORK"
npm init -y >/dev/null
npm install --silent --no-audit --no-fund @noble/curves@2.5.0 @noble/hashes@2.5.0 @noble/ciphers@2.5.0 esbuild@0.28.2
cp "$ROOT/tools/crypto-entry.js" entry.js
{
  echo "/*! printgui crypto: @noble/curves 2.5.0, @noble/hashes 2.5.0, @noble/ciphers 2.5.0"
  echo " *  MIT License, (c) Paul Miller (https://paulmillr.com). Built by tools/build-crypto.sh. */"
  npx esbuild entry.js --bundle --format=esm --minify --legal-comments=none --target=es2020
} > "$ROOT/relay/static/crypto.js"
echo "wrote relay/static/crypto.js ($(wc -c < "$ROOT/relay/static/crypto.js") bytes)"
