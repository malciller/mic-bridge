#!/usr/bin/env bash
# Build the tiny Android helper APK using the Android SDK build-tools directly.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
SDK="${ANDROID_HOME:-$HOME/.local/share/mic-bridge/android-sdk}"
JAVA_HOME="${JAVA_HOME:-/usr/lib/jvm/java-17-openjdk}"
BT="$SDK/build-tools/35.0.0"
PLATFORM="$SDK/platforms/android-35/android.jar"
OUT="$ROOT/build"
CA_CERT="${MIC_BRIDGE_CA:-$HOME/.config/mic-bridge/ca/ca.crt}"
APP_URL="${MIC_BRIDGE_URL:-}"
VERSION_CODE="47"
VERSION_NAME="2.3.0-alpha.47"
export PATH="$JAVA_HOME/bin:$PATH"

if [ ! -f "$CA_CERT" ]; then
    echo "CA certificate not found: $CA_CERT (set MIC_BRIDGE_CA)" >&2
    exit 1
fi
if [ -z "$APP_URL" ] && [ -f "$HOME/.config/mic-bridge/config.json" ]; then
    APP_URL=$(python3 - "$HOME/.config/mic-bridge/config.json" <<'PY'
import json, sys
try:
    cfg = json.load(open(sys.argv[1], encoding="utf-8"))
    tls = cfg.get("tls") or {}
    port = int(cfg.get("https_port", 443))
    host = next((x for x in tls.get("ip", [])
                 if x.startswith(("192.168.", "10.", "172."))), None)
    if not host:
        host = next((x for x in tls.get("ip", [])
                     if x not in ("127.0.0.1", "0.0.0.0")), None)
    if not host:
        host = next((x for x in tls.get("dns", [])
                     if x not in ("localhost", "127.0.0.1")), None)
    if host:
        suffix = "" if port == 443 else f":{port}"
        print(f"https://{host}{suffix}/")
except Exception:
    pass
PY
)
fi
if [ -z "$APP_URL" ]; then
    echo "App URL not found: set MIC_BRIDGE_URL or create ~/.config/mic-bridge/config.json" >&2
    exit 1
fi

rm -rf "$OUT"
mkdir -p "$OUT/classes" "$OUT/gen"
cp -R "$ROOT/res" "$OUT/res-src"
mkdir -p "$OUT/res-src/raw"
python3 - "$CA_CERT" "$OUT/res-src/raw/mic_bridge_ca.der" \
    "$OUT/res-src/raw/mic_bridge_url.txt" "$APP_URL" <<'PY'
import ssl, sys
pem = open(sys.argv[1], encoding="utf-8").read()
with open(sys.argv[2], "wb") as f:
    f.write(ssl.PEM_cert_to_DER_cert(pem))
with open(sys.argv[3], "w", encoding="utf-8") as f:
    f.write(sys.argv[4].strip())
PY

"$BT/aapt2" compile --dir "$OUT/res-src" -o "$OUT/res.zip"
"$BT/aapt2" link -o "$OUT/base.apk" -I "$PLATFORM" \
    --manifest "$ROOT/AndroidManifest.xml" --java "$OUT/gen" \
    --min-sdk-version 26 --target-sdk-version 35 --version-code "$VERSION_CODE" --version-name "$VERSION_NAME" \
    "$OUT/res.zip" --auto-add-overlay

javac -source 8 -target 8 -bootclasspath "$PLATFORM" -d "$OUT/classes" \
    $(find "$ROOT/java" "$OUT/gen" -name '*.java')

"$BT/d8" --min-api 26 --lib "$PLATFORM" --output "$OUT" \
    $(find "$OUT/classes" -name '*.class')

cp "$OUT/base.apk" "$OUT/unsigned.apk"
python3 - "$OUT/unsigned.apk" "$OUT/classes.dex" <<'PY'
import os, shutil, sys, zipfile
apk, dex = sys.argv[1], sys.argv[2]
tmp = apk + ".tmp"
shutil.copy(apk, tmp)
with zipfile.ZipFile(tmp, "a", zipfile.ZIP_DEFLATED) as zf:
    zf.write(dex, "classes.dex")
os.replace(tmp, apk)
PY
"$BT/zipalign" -f 4 "$OUT/unsigned.apk" "$OUT/aligned.apk"

if [ ! -f "$ROOT/debug.keystore" ]; then
    keytool -genkeypair -keystore "$ROOT/debug.keystore" -storepass android -keypass android \
        -alias androiddebugkey -keyalg RSA -keysize 2048 -validity 10000 \
        -dname "CN=mic-bridge helper"
fi
"$BT/apksigner" sign --ks "$ROOT/debug.keystore" --ks-pass pass:android --key-pass pass:android \
    --out "$OUT/mic-bridge-helper.apk" "$OUT/aligned.apk"
"$BT/apksigner" verify --verbose "$OUT/mic-bridge-helper.apk" | head -5
cp "$OUT/mic-bridge-helper.apk" "$ROOT/../src/mic_bridge/static/mic-bridge-helper.apk"
printf '%s\n' "$VERSION_NAME" > "$ROOT/../src/mic_bridge/static/mic-bridge-helper.version"
ls -l "$ROOT/../src/mic_bridge/static/mic-bridge-helper.apk"
