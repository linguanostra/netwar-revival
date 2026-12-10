#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ENTITLEMENTS="$SCRIPT_DIR/entitlements.plist"
APP_DIR="${APP_DIR:-$ROOT_DIR/dist/netWAR.app}"
NOTARY_PROFILE="${NOTARY_PROFILE:-notarytool-profile}"

if [ ! -d "$APP_DIR" ]; then
    echo "App bundle not found at $APP_DIR" >&2
    exit 1
fi

if [ ! -f "$ENTITLEMENTS" ]; then
    echo "Entitlements file not found at $ENTITLEMENTS" >&2
    exit 1
fi

if [ -z "${SIGN_IDENTITY:-}" ]; then
    SIGN_IDENTITY="$(security find-identity -v -p codesigning | awk -F'"' '/Developer ID Application:/ {print $2; exit}')"
fi
if [ -z "${SIGN_IDENTITY:-}" ]; then
    echo "No 'Developer ID Application:' signing identity found. Set SIGN_IDENTITY explicitly." >&2
    exit 1
fi

VERSION="${VERSION:-$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" "$APP_DIR/Contents/Info.plist" 2>/dev/null || echo "1.0.0")}"
DMG_PATH="${DMG_PATH:-$ROOT_DIR/dist/netWAR-${VERSION}-macos.dmg}"

echo "Using identity: $SIGN_IDENTITY"
echo "Using notary profile: $NOTARY_PROFILE"
echo "App bundle: $APP_DIR"
echo "Output DMG: $DMG_PATH"

echo "==> [1/7] Cleaning extended attributes..."
xattr -cr "$APP_DIR"

echo "==> [2/7] Signing Mach-O binaries inside bundled Wine..."
python3 - "$APP_DIR/Contents/Resources/wine" "$SIGN_IDENTITY" "$ENTITLEMENTS" << 'PY'
import concurrent.futures
import pathlib
import subprocess
import sys

wine_root = pathlib.Path(sys.argv[1])
identity = sys.argv[2]
entitlements = sys.argv[3]

MACH_MAGICS = {
    b"\xfe\xed\xfa\xce",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",
}

targets = []
if wine_root.is_dir():
    for p in wine_root.rglob("*"):
        if p.is_symlink() or not p.is_file():
            continue
        # Nested .app and .framework main executables are signed when their enclosing bundle is signed
        if p.parent.name == "MacOS" and p.parent.parent.name == "Contents" and p.parent.parent.parent.suffix == ".app":
            continue
        if (
            p.parent.parent.name == "Versions"
            and p.parent.parent.parent.suffix == ".framework"
            and p.name == p.parent.parent.parent.stem
        ):
            continue
        try:
            with p.open("rb") as f:
                magic = f.read(4)
        except OSError:
            continue
        if magic in MACH_MAGICS:
            targets.append(p)

# Sign deepest paths first
targets.sort(key=lambda p: len(p.parts), reverse=True)
print(f"Found {len(targets)} Mach-O files to sign inside Wine.")

def sign_one(path: pathlib.Path) -> None:
    cmd = [
        "codesign",
        "--force",
        "--options", "runtime",
        "--timestamp",
        "--entitlements", entitlements,
        "--sign", identity,
        str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"codesign failed for {path}: {res.stderr.strip()}")

with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    futures = [pool.submit(sign_one, t) for t in targets]
    for fut in concurrent.futures.as_completed(futures):
        fut.result()

print("Signed all Wine Mach-O files.")
PY

echo "==> [3/7] Signing nested bundles inside Wine..."
while IFS= read -r nested_bundle; do
    [ -n "$nested_bundle" ] || continue
    echo "Signing nested bundle: $nested_bundle"
    codesign --force --options runtime --timestamp --entitlements "$ENTITLEMENTS" --sign "$SIGN_IDENTITY" "$nested_bundle"
    codesign --verify --deep --strict --verbose=2 "$nested_bundle"
done < <(find "$APP_DIR/Contents/Resources/wine" \( -name "*.framework" -o -name "*.bundle" -o -name "*.app" \) -type d 2>/dev/null | awk '{print length($0), $0}' | sort -rn | cut -d' ' -f2-)

echo "==> [4/7] Signing and verifying outer bundle $APP_DIR..."
codesign --force --options runtime --timestamp --entitlements "$ENTITLEMENTS" --sign "$SIGN_IDENTITY" "$APP_DIR"
codesign --verify --deep --strict --verbose=2 "$APP_DIR"

echo "==> [5/7] Creating and signing DMG at $DMG_PATH..."
STAGE_DIR="$(mktemp -d "${TMPDIR:-/tmp}/netwar-dmg.XXXXXX")"
trap 'rm -rf "$STAGE_DIR"' EXIT

cp -Rp "$APP_DIR" "$STAGE_DIR/netWAR.app"
ln -s /Applications "$STAGE_DIR/Applications"

rm -f "$DMG_PATH"
hdiutil create -volname "netWAR Revival" -srcfolder "$STAGE_DIR" -ov -format UDZO "$DMG_PATH"
codesign --force --timestamp --sign "$SIGN_IDENTITY" "$DMG_PATH"

echo "==> [6/7] Submitting $DMG_PATH to Apple Notarization..."
SUBMIT_JSON="$(xcrun notarytool submit "$DMG_PATH" --keychain-profile "$NOTARY_PROFILE" --wait --output-format json)"
echo "$SUBMIT_JSON"

STATUS="$(python3 -c 'import json, sys; d = json.loads(sys.argv[1]); print(d.get("status", ""))' "$SUBMIT_JSON")"
SUB_ID="$(python3 -c 'import json, sys; d = json.loads(sys.argv[1]); print(d.get("id", ""))' "$SUBMIT_JSON")"

if [ "$STATUS" != "Accepted" ]; then
    echo "Notarization failed with status '$STATUS' (id: $SUB_ID). Fetching log..." >&2
    if [ -n "$SUB_ID" ]; then
        xcrun notarytool log "$SUB_ID" --keychain-profile "$NOTARY_PROFILE" >&2 || true
    fi
    exit 1
fi

echo "==> [7/7] Stapling and assessing DMG and app bundle..."
xcrun stapler staple "$DMG_PATH"
xcrun stapler staple "$APP_DIR"
xcrun stapler validate "$DMG_PATH"
xcrun stapler validate "$APP_DIR"
spctl --assess --type open --context context:primary-signature -v "$DMG_PATH"
spctl --assess --type execute -vv "$APP_DIR"

echo "Done! Signed, notarized, and stapled DMG: $DMG_PATH"
