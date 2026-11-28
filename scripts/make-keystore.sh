#!/usr/bin/env bash
# Erzeugt den Signierschlüssel für das F-Droid-Repo und gibt die Werte für die
# GitHub-Secrets aus. Nur EINMAL ausführen: Mit einem neuen Schlüssel ändert sich
# der Fingerabdruck, und alle Handys müssten das Repo neu hinzufügen.
#
#   bash scripts/make-keystore.sh [Zielordner]
#
# Danach im GitHub-Repo unter Settings → Secrets and variables → Actions anlegen:
#   FDROID_KEYSTORE_BASE64  Inhalt von fdroid-keystore.p12.base64
#   FDROID_KEYSTORE_PASS    das ausgegebene Passwort
set -euo pipefail

dir=${1:-.}
ks="$dir/fdroid-keystore.p12"
alias=fdroid

if [ -e "$ks" ]; then
  echo "$ks gibt es schon – nicht überschrieben." >&2
  exit 1
fi
command -v keytool > /dev/null || { echo "keytool fehlt (gehört zu Java/OpenJDK)." >&2; exit 1; }

mkdir -p "$dir"
pass=$(head -c 48 /dev/urandom | base64 | tr -d '/+=' | head -c 32)
FDROID_KEYSTORE_PASS=$pass keytool -genkeypair -keystore "$ks" -storetype pkcs12 \
  -alias "$alias" -keyalg RSA -keysize 4096 -sigalg SHA256withRSA -validity 10000 \
  -dname "CN=F-Droid-Repo" \
  -storepass:env FDROID_KEYSTORE_PASS -keypass:env FDROID_KEYSTORE_PASS 2> /dev/null
chmod 600 "$ks"
base64 -w0 "$ks" > "$ks.base64" 2> /dev/null || base64 < "$ks" | tr -d '\n' > "$ks.base64"
printf '%s\n' "$pass" > "$dir/fdroid-keystore-passwort.txt"
chmod 600 "$ks.base64" "$dir/fdroid-keystore-passwort.txt"

fp=$(FDROID_KEYSTORE_PASS=$pass keytool -exportcert -keystore "$ks" -alias "$alias" \
  -storepass:env FDROID_KEYSTORE_PASS 2> /dev/null | sha256sum | cut -d' ' -f1 | tr a-f A-F)

cat << EOF
Schlüssel erzeugt: $ks
Fingerabdruck:     $fp

Jetzt im GitHub-Repo unter Settings → Secrets and variables → Actions → New repository secret:
  FDROID_KEYSTORE_BASE64 = Inhalt von $ks.base64
  FDROID_KEYSTORE_PASS   = $pass   (steht auch in $dir/fdroid-keystore-passwort.txt)

Schlüssel und Passwort gut aufheben (z. B. im Passwortmanager) und NICHT ins Repo committen.
EOF
