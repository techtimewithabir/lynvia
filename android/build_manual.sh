#!/bin/bash
# Lynvia Android manual build (no Gradle).
# Framework-only Java + WebView UI + ZXing core (QR decode).
# Pipeline: aapt2 compile/link -> javac -> d8 -> zipalign -> apksigner.
# Toolchain: JDK 17 + Android SDK platform 34 + build-tools 34.0.0.
# Point LYNVIA_TOOLCHAIN at a folder containing jdk17/ and sdk/.
set -e
cd "$(dirname "$0")"
TC=${LYNVIA_TOOLCHAIN:-$HOME/lynvia-toolchain}
export JAVA_HOME=$TC/jdk17
export PATH=$JAVA_HOME/bin:$PATH
AJ=$TC/sdk/platforms/android-34/android.jar
BT=$TC/sdk/build-tools/34.0.0
OUT=build-manual; rm -rf $OUT; mkdir -p $OUT/dex $OUT/gen $OUT/classes $OUT/assets

# Signing: supply your own keystore (never commit it). Set
# LYNVIA_KEYSTORE_PASS in the environment; a fresh keystore is generated
# on first build if none exists.
: "${LYNVIA_KEYSTORE_PASS:?Set LYNVIA_KEYSTORE_PASS to your keystore password}"
if [ ! -f lynvia.keystore ]; then
  keytool -genkeypair -keystore lynvia.keystore -storepass "$LYNVIA_KEYSTORE_PASS" -keypass "$LYNVIA_KEYSTORE_PASS" \
    -alias lynvia -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=Lynvia,O=AbirBhaii,C=BD"
fi

# ZXing core (QR decoding) — bundled jar, re-download if missing
mkdir -p libs
if [ ! -f libs/zxing-core.jar ]; then
  if [ -f "$TC/dl/zxing-core.jar" ]; then
    cp "$TC/dl/zxing-core.jar" libs/zxing-core.jar
  else
    curl -L -o libs/zxing-core.jar \
      https://repo1.maven.org/maven2/com/google/zxing/core/3.5.3/core-3.5.3.jar
  fi
fi

# resources + manifest + assets -> unsigned.apk, generate R.java
cp -r app/src/main/assets/* $OUT/assets/
$BT/aapt2 compile --dir app/src/main/res -o $OUT/res.zip
$BT/aapt2 link -I $AJ --manifest app/src/main/AndroidManifest.xml -A $OUT/assets \
  --java $OUT/gen -o $OUT/unsigned.apk $OUT/res.zip

# compile Java (framework + zxing only)
find app/src/main/java $OUT/gen -name "*.java" > $OUT/sources.txt
javac -encoding UTF-8 -source 17 -target 17 -cp "$AJ:libs/zxing-core.jar" -d $OUT/classes @$OUT/sources.txt
(cd $OUT/classes && jar cf ../classes.jar .)

$BT/d8 --lib $AJ --min-api 26 --output $OUT/dex $OUT/classes.jar libs/zxing-core.jar
(cd $OUT/dex && zip -q ../unsigned.apk classes*.dex)

$BT/zipalign -p -f 4 $OUT/unsigned.apk $OUT/aligned.apk
$BT/apksigner sign --ks lynvia.keystore --ks-pass "pass:$LYNVIA_KEYSTORE_PASS" --key-pass "pass:$LYNVIA_KEYSTORE_PASS" \
  --out $OUT/Lynvia-Android-v1.0.3.apk $OUT/aligned.apk
$BT/apksigner verify --verbose $OUT/Lynvia-Android-v1.0.3.apk
mkdir -p ../release
cp $OUT/Lynvia-Android-v1.0.3.apk ../release/Lynvia-Android-v1.0.3.apk
ls -lh ../release/Lynvia-Android-v1.0.3.apk
