#!/bin/sh
# Puts the app that mac/build.sh has built into Apple's sandbox, for the App Store: mac/build/Tally.pkg.
#   sh mac/build.sh && sh mac/store.sh "Apple Distribution: …" "3rd Party Mac Developer Installer: …" PROFILE.provisionprofile
# KEYCHAIN says where the installer's identity is, when not in the usual ones. With only an identity it is signed for a try on this Mac.
set -eu
cd "$(dirname "$0")"
identity="$1" installer="${2:-}" profile="${3:-}"
app="$PWD/build/Tally.app" rights="$(mktemp)"
python="$app/Contents/Resources/python"
trap 'rm -f "$rights" "$rights.log"' EXIT
cp store/app.entitlements "$rights"
if [ -n "$profile" ]; then
  cp "$profile" "$app/Contents/embedded.provisionprofile"
  xattr -c "$app/Contents/embedded.provisionprofile"
  # What the profile says about whose app it is has to stand in the signature too.
  said="$(security cms -D -i "$profile")"
  for key in com.apple.application-identifier com.apple.developer.team-identifier; do
    value="$(echo "$said" | plutil -extract "Entitlements.$(echo $key | sed 's/\./\\./g')" raw -)"
    /usr/libexec/PlistBuddy -c "Add :$key string $value" "$rights"
  done
fi
chmod -R a+rX "$app" # the App Store turns away files that only their owner may read
sign() { codesign --force --timestamp --options runtime --sign "$identity" "$@" 2> "$rights.log" || { cat "$rights.log" >&2; exit 1; }; }
sign "$python"/lib/python3.14/lib-dynload/*.so
sign --entitlements store/python.entitlements --identifier com.jasonhmy.tally.python "$python/bin/python3"
sign --entitlements "$rights" "$app"
codesign --verify --deep --strict "$app"
[ -z "$installer" ] || productbuild --component "$app" /Applications --sign "$installer" ${KEYCHAIN:+--keychain "$KEYCHAIN"} "$PWD/build/Tally.pkg"
