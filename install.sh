#!/usr/bin/env sh
set -eu

INDEX_URL="${ASMR_INDEX_URL:-https://asmrsh.github.io/asmr-index}"
INSTALL_DIR="${ASMR_INSTALL_DIR:-$HOME/.local/bin}"

echo "Fetching latest asmr release metadata from $INDEX_URL/as/mr/asmr ..."
RECORD=$(curl -fsSL "$INDEX_URL/as/mr/asmr" | tail -n 1)
URL=$(printf '%s' "$RECORD" | sed -n 's/.*"url":"\([^"]*\)".*/\1/p')
SHA=$(printf '%s' "$RECORD" | sed -n 's/.*"sha256":"\([^"]*\)".*/\1/p')
VERS=$(printf '%s' "$RECORD" | sed -n 's/.*"vers":"\([^"]*\)".*/\1/p')

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

echo "Downloading asmr v$VERS ..."
curl -fsSL "$URL" -o "$TMP/asmr.tar.gz"
ACTUAL=$(sha256sum "$TMP/asmr.tar.gz" | awk '{print $1}')
if [ "$ACTUAL" != "$SHA" ]; then
  echo "SHA-256 mismatch! expected=$SHA actual=$ACTUAL" >&2
  exit 1
fi

tar -xzf "$TMP/asmr.tar.gz" -C "$TMP"
BIN=$(find "$TMP" -type f -name asmr | head -n 1)
mkdir -p "$INSTALL_DIR"
install -m 755 "$BIN" "$INSTALL_DIR/asmr"
ln -sfn asmr "$INSTALL_DIR/asmrsh"
echo "Installed asmr v$VERS to $INSTALL_DIR/asmr"
echo "Run: export PATH=\"$INSTALL_DIR:\$PATH\" && asmr doctor"
