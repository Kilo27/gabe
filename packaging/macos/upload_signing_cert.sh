#!/bin/sh
# Give the "Mac app" GitHub workflow its signing identity: sets the MACOS_CERT_P12 and
# MACOS_CERT_PASSWORD secrets. Needs the GitHub CLI (gh auth login).
#
#   upload_signing_cert.sh                   this Mac's "Gabe Local Signing" identity
#                                            (make_signing_cert.sh), so every CI build has the
#                                            same identity and macOS keeps Gabe's permissions.
#   upload_signing_cert.sh DeveloperID.p12   a Developer ID Application certificate exported from
#                                            Keychain Access (asks for the password you gave it),
#                                            for notarised builds (docs/RELEASING.md).
set -e
NAME="Gabe Local Signing"
REPO="${GABE_REPO:-Kilo27/gabe}"
OSSL=/usr/bin/openssl
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"; stty echo 2>/dev/null || true' EXIT

if [ -n "$1" ]; then
  [ -f "$1" ] || { echo "No file $1" >&2; exit 1; }
  printf 'Password for %s: ' "$1"; stty -echo; read -r PW; stty echo; echo
  SUBJECT="$($OSSL pkcs12 -in "$1" -passin "pass:$PW" -nokeys 2>/dev/null | $OSSL x509 -noout -subject 2>/dev/null)" ||
    { echo "Couldn't open $1 with that password." >&2; exit 1; }
  echo "$SUBJECT"
  case "$SUBJECT" in
    *"Developer ID Application"*) ;;
    *) echo "note: not a Developer ID Application certificate, so builds won't be notarised." >&2 ;;
  esac
  base64 -i "$1" | tr -d '\n' | gh secret set MACOS_CERT_P12 --repo "$REPO"
  printf '%s' "$PW" | gh secret set MACOS_CERT_PASSWORD --repo "$REPO"
  echo "Saved it to $REPO's MACOS_CERT_P12 / MACOS_CERT_PASSWORD secrets."
  exit 0
fi

# This Mac's "Gabe Local Signing" identity. macOS asks once to allow exporting the key.
security find-identity -p codesigning | grep -q "$NAME" || { echo "No \"$NAME\" identity. Run make_signing_cert.sh first." >&2; exit 1; }
P1="$($OSSL rand -hex 16)"; P2="$($OSSL rand -hex 16)"
security export -k "$HOME/Library/Keychains/login.keychain-db" -t identities -f pkcs12 -P "$P1" -o "$TMP/all.p12"
$OSSL pkcs12 -in "$TMP/all.p12" -passin "pass:$P1" -nodes -out "$TMP/all.pem" 2>/dev/null
# Keep only the Gabe Local Signing key and certificate.
awk -v n="$NAME" '
  /^Bag Attributes/ { keep = 0 }
  /friendlyName:/   { keep = index($0, n) > 0 }
  keep' "$TMP/all.pem" > "$TMP/gabe.pem"
grep -q "BEGIN CERTIFICATE" "$TMP/gabe.pem" && grep -q "PRIVATE KEY" "$TMP/gabe.pem" || { echo "Couldn't find \"$NAME\" in the export." >&2; exit 1; }
$OSSL pkcs12 -export -in "$TMP/gabe.pem" -name "$NAME" -out "$TMP/gabe.p12" -passout "pass:$P2"
base64 -i "$TMP/gabe.p12" | tr -d '\n' | gh secret set MACOS_CERT_P12 --repo "$REPO"
printf '%s' "$P2" | gh secret set MACOS_CERT_PASSWORD --repo "$REPO"
echo "Saved \"$NAME\" to $REPO's MACOS_CERT_P12 / MACOS_CERT_PASSWORD secrets."
