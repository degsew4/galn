#!/usr/bin/env bash
# Builds GALN.apk without Gradle. Needs JDK 17+, and the Android SDK (platform 35, build-tools 35) in ANDROID_HOME.
# Signing key: KEYSTORE (file) and KEYSTORE_PASSWORD. Every update must be signed with the same key.
# "bash android/build.sh debug" makes a separate test build that allows inspection. Never hand that one out.
set -euo pipefail
cd "$(dirname "$0")"
VERSION_CODE=$(tr -d "[:space:]" < ../VERSION); VERSION_NAME=1.$VERSION_CODE
BT="${BUILD_TOOLS:-$ANDROID_HOME/build-tools/35.0.1}"; JAR="${ANDROID_JAR:-$ANDROID_HOME/platforms/android-35/android.jar}"
OUT=build; rm -rf $OUT; mkdir -p $OUT/{assets/www,gen,classes,dex}
cp -r ../frontend/. web/. ../repo.json ../content $OUT/assets/www/
sed -i 's#src="./app.js"#src="./boot.js"#' $OUT/assets/www/index.html; grep -q boot.js $OUT/assets/www/index.html
"$BT/aapt2" compile --dir res -o $OUT/res.zip
"$BT/aapt2" link -I "$JAR" --manifest AndroidManifest.xml --java $OUT/gen -A $OUT/assets -o $OUT/base.apk \
  --min-sdk-version 26 --target-sdk-version 35 --version-code $VERSION_CODE --version-name $VERSION_NAME $([ "${1:-}" = debug ] && echo --debug-mode) $OUT/res.zip
javac -nowarn --release 17 -classpath "$JAR" -d $OUT/classes $(find java $OUT/gen -name '*.java')
"$BT/d8" --release --min-api 26 --lib "$JAR" --output $OUT/dex $(find $OUT/classes -name '*.class')
(cd $OUT/dex && zip -q ../base.apk classes.dex)
"$BT/zipalign" -f 4 $OUT/base.apk $OUT/aligned.apk
"$BT/apksigner" sign --ks "$KEYSTORE" --ks-pass env:KEYSTORE_PASSWORD --out $OUT/GALN.apk $OUT/aligned.apk
"$BT/apksigner" verify --print-certs $OUT/GALN.apk | head -3
