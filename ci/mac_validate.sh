#!/bin/sh
# Run on macOS with Apple's own tools: check that packages built on Linux are accepted by Apple's readers and
# installer. Usage: mac_validate.sh DIR   (DIR contains <Recipe>.pkg/<built>.pkg as collected by `recipes.py --collect`)
# NOT run by the author (no Mac was available); treat a first failure here as information, not necessarily a bug.
set -u
fail=0
for pkg in $(find "$1" -type f -name '*.pkg'); do
  echo "=== $pkg"
  out=$(mktemp -d)
  # 1. Apple's own flat-package reader parses xar + Bom + Payload and writes the tree out
  if pkgutil --expand-full "$pkg" "$out/x"; then echo "ok: pkgutil --expand-full"; else echo "FAIL: pkgutil --expand-full"; fail=1; continue; fi
  # 2. Apple's BOM tool agrees with the payload
  bom=$(find "$out/x" -name Bom | head -1)
  [ -n "$bom" ] && lsbom -s "$bom" | head -3 && echo "ok: lsbom ($(lsbom -s "$bom" | wc -l | tr -d ' ') paths)" || { echo "FAIL: lsbom"; fail=1; }
  # 3. Apple's installer installs it (CI runners have passwordless sudo); then the app must verify with codesign
  id=$(pkgutil --pkg-info-plist "$pkg" 2>/dev/null | /usr/libexec/PlistBuddy -c 'Print :pkgid' /dev/stdin 2>/dev/null)
  if sudo installer -pkg "$pkg" -target / -dumplog >"$out/install.log" 2>&1; then echo "ok: installer"; else echo "FAIL: installer"; tail -20 "$out/install.log"; fail=1; continue; fi
  # a component package has PackageInfo at the top; a product archive nests it under <component>.pkg/
  pi=$(find "$out/x" -name PackageInfo | head -1)
  if [ -z "$pi" ]; then echo "FAIL: no PackageInfo found in expanded package"; fail=1; continue; fi
  loc=$(sed -n 's|.*install-location="\([^"]*\)".*|\1|p' "$pi" | head -1)
  sed -n 's|.*<bundle path="\./\(.*\.app\)".*|\1|p' "$pi" | head -3 > "$out/apps.txt"
  while IFS= read -r app; do
    if codesign --verify --deep --strict "$loc/$app" 2>&1; then echo "ok: codesign --verify --deep --strict $loc/$app"; else echo "FAIL: codesign on installed app $loc/$app"; fail=1; fi
  done < "$out/apps.txt"
done
exit $fail
