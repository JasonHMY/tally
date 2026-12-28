#!/bin/sh
# Builds mac/build/Tally.app, with a Python of its own inside, so that the Mac it runs on needs nothing else.
# Needs Xcode and uv.   sh mac/build.sh [SIGNING IDENTITY [NOTARY PROFILE]]
set -eu
cd "$(dirname "$0")/.."
identity="${1:--}" profile="${2:-}"
arch="$(uname -m)"
version="$(sed -n 's/^VERSION = "\(.*\)"/\1/p' tally/config.py)"
out="$PWD/mac/build" app="$PWD/mac/build/Tally.app"
inside="$app/Contents/Resources"
rm -rf "$out"
mkdir -p "$app/Contents/MacOS" "$inside/tally"

xcrun swiftc -O -swift-version 6 -default-isolation MainActor -target "$arch-apple-macos14.0" mac/*.swift -o "$app/Contents/MacOS/Tally"
sed -e "s/@VERSION@/$version/" -e "s/@BUILD@/$(git rev-list --count HEAD)/" mac/Info.plist > "$app/Contents/Info.plist"
xcrun actool contrib/icon/Tally.icon --compile "$inside" --app-icon Tally --platform macosx --target-device mac \
  --minimum-deployment-target 14.0 --output-partial-info-plist "$out/icon.plist" >/dev/null

cp -R tally web server.py config.json prices.json subscriptions.json LICENSE NOTICE "$inside/tally/"
cp mac/python-licenses.txt "$inside/"
cp -R mac/words/*.lproj "$inside/"
mkdir -p "$inside/en.lproj" # the words in the source are English

UV_PYTHON_INSTALL_DIR="$out/python" uv python install -q --no-bin --no-config 3.14
cp -R "$out"/python/cpython-3.14.*/ "$inside/python"
cd "$inside/python"
rm -rf include share lib/tcl* lib/tk* lib/itcl* lib/thread* lib/libtcl* lib/libpython* lib/pkgconfig
(cd bin && find . ! -name python3.14 -type f -delete -o -type l -delete && mv python3.14 python3) # Source.swift starts it by this name
(cd lib/python3.14 && rm -rf site-packages/* ensurepip idlelib tkinter turtledemo turtle.py pydoc_data config-3.14* lib-dynload/_tkinter*)
# The App Store turns away every app with this name in it, used or not. Python has --with-app-store-compliance for it.
sed -i '' "s/, 'itms-services'//; s/'itms-services', *//" "$inside/python/lib/python3.14/urllib/parse.py"
if grep -rq itms-services "$inside"; then echo "itms-services is still in Python" >&2; exit 1; fi
find "$inside" -name __pycache__ -prune -exec rm -rf {} +
# Compiled here, since nothing may be written into a signed app. Compiled files are used without looking at the dates.
bin/python3 -I -m compileall -q --invalidation-mode unchecked-hash lib/python3.14 "$inside/tally/tally"
cd "$OLDPWD"

# Without an identity the hardened runtime would not let Python load its own parts.
sign() {
  codesign --force $([ "$identity" = - ] || echo "--timestamp --options runtime") --sign "$identity" "$@" 2> "$out/sign.log" || { cat "$out/sign.log" >&2; exit 1; }
}
sign "$inside"/python/lib/python3.14/lib-dynload/*.so "$inside/python/bin/python3"
sign "$app"
codesign --verify --deep --strict "$app"

if [ -n "$profile" ]; then
  ditto -c -k --keepParent "$app" "$out/notary.zip"
  xcrun notarytool submit "$out/notary.zip" --keychain-profile "$profile" --wait
  xcrun stapler staple "$app"
fi
ditto -c -k --keepParent "$app" "$out/Tally-$version-$arch.zip"
rm -rf "$out/python" "$out/icon.plist" "$out/notary.zip" "$out/sign.log"
du -sh "$app" "$out"/*.zip
