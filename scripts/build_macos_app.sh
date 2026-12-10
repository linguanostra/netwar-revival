#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
CACHE_DIR="$ROOT_DIR/build/cache"
DIST_DIR="$ROOT_DIR/dist"
APP_DIR="$DIST_DIR/netWAR.app"

mkdir -p "$CACHE_DIR" "$DIST_DIR"

echo "==> [1/5] Building 32-bit wsock32.dll redirect shim..."
make -C "$ROOT_DIR/shim"

echo "==> [2/5] Resolving & downloading Wine WoW64 macOS + cnc-ddraw..."
WINE_TAR="$CACHE_DIR/wine-macos-x64.tar.xz"
DDRAW_ZIP="$CACHE_DIR/cnc-ddraw.zip"

if [ ! -f "$WINE_TAR" ]; then
    WINE_URL="$(python3 -c '
import urllib.request, json
req = urllib.request.Request("https://api.github.com/repos/Gcenx/macOS_Wine_builds/releases/latest", headers={"User-Agent": "netwar-revival"})
data = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
for a in data.get("assets", []):
    if "wine-devel-" in a["name"] and a["name"].endswith("-macos-x64.tar.xz"):
        print(a["browser_download_url"])
        break
')"
    if [ -z "$WINE_URL" ]; then
        echo "Failed to resolve Wine macOS release URL" >&2
        exit 1
    fi
    echo "Downloading $WINE_URL ..."
    curl -L --fail -o "$WINE_TAR.tmp" "$WINE_URL"
    mv "$WINE_TAR.tmp" "$WINE_TAR"
fi

if [ ! -f "$DDRAW_ZIP" ]; then
    DDRAW_URL="$(python3 -c '
import urllib.request, json
req = urllib.request.Request("https://api.github.com/repos/FunkyFr3sh/cnc-ddraw/releases/latest", headers={"User-Agent": "netwar-revival"})
data = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
for a in data.get("assets", []):
    if a["name"] == "cnc-ddraw.zip":
        print(a["browser_download_url"])
        break
')"
    if [ -z "$DDRAW_URL" ]; then
        echo "Failed to resolve cnc-ddraw release URL" >&2
        exit 1
    fi
    echo "Downloading $DDRAW_URL ..."
    curl -L --fail -o "$DDRAW_ZIP.tmp" "$DDRAW_URL"
    mv "$DDRAW_ZIP.tmp" "$DDRAW_ZIP"
fi

echo "==> [3/5] Assembling $APP_DIR bundle..."
rm -rf "$APP_DIR"
mkdir -p \
    "$APP_DIR/Contents/MacOS" \
    "$APP_DIR/Contents/Resources/server" \
    "$APP_DIR/Contents/Resources/runner" \
    "$APP_DIR/Contents/Resources/shim" \
    "$APP_DIR/Contents/Resources/ddraw" \
    "$APP_DIR/Contents/Resources/wine"

cat > "$APP_DIR/Contents/Info.plist" << 'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>en</string>
    <key>CFBundleExecutable</key>
    <string>netwar-launcher</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundleIdentifier</key>
    <string>org.netwarrevival.launcher</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>netWAR Revival</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0.0</string>
    <key>CFBundleVersion</key>
    <string>1</string>
    <key>LSMinimumSystemVersion</key>
    <string>12.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
EOF

cat > "$APP_DIR/Contents/Resources/netwar-launcher.sh" << 'EOF'
#!/usr/bin/env bash
set -euo pipefail

CONTENTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RES_DIR="$CONTENTS_DIR/Resources"

CANDIDATES=(
    "$HOME/.pyenv/shims/python3"
    "$(command -v python3 2>/dev/null || true)"
    /Library/Frameworks/Python.framework/Versions/Current/bin/python3
    /Library/Frameworks/Python.framework/Versions/*/bin/python3
    "$HOME/.pyenv/versions"/*/bin/python3
    /opt/homebrew/bin/python3
    /usr/local/bin/python3
    /usr/bin/python3
)

PY_BIN=""
FALLBACK_PY=""
for cand in "${CANDIDATES[@]}"; do
    [ -n "$cand" ] && [ -x "$cand" ] || continue
    if [ -z "$FALLBACK_PY" ]; then
        FALLBACK_PY="$cand"
    fi
    if "$cand" -c "import tkinter as tk; r = tk.Tk(); r.withdraw(); r.destroy()" >/dev/null 2>&1; then
        PY_BIN="$cand"
        break
    fi
done

if [ -n "$PY_BIN" ]; then
    exec "$PY_BIN" "$RES_DIR/runner/launcher.py" "$@"
elif [ -n "$FALLBACK_PY" ]; then
    exec "$FALLBACK_PY" "$RES_DIR/runner/launcher.py" --no-tk "$@"
else
    osascript -e 'display alert "Python 3 required" message "Please install Python 3 to launch netWAR Revival."' || true
    exit 1
fi
EOF
chmod +x "$APP_DIR/Contents/Resources/netwar-launcher.sh"

LAUNCHER_SRC="$(mktemp "${TMPDIR:-/tmp}/netwar-launcher.XXXXXX.c")"
cat > "$LAUNCHER_SRC" << 'EOF'
#include <libgen.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

int main(int argc, char *argv[]) {
    uint32_t size = 0;
    _NSGetExecutablePath(NULL, &size);
    char *raw_path = (char *)malloc(size ? size : 1);
    if (!raw_path || _NSGetExecutablePath(raw_path, &size) != 0) {
        fprintf(stderr, "Failed to resolve executable path\n");
        free(raw_path);
        return 1;
    }

    char resolved[PATH_MAX];
    if (!realpath(raw_path, resolved)) {
        fprintf(stderr, "Failed to resolve realpath\n");
        free(raw_path);
        return 1;
    }
    free(raw_path);

    char *dir = dirname(resolved);
    char script_path[PATH_MAX];
    int n = snprintf(script_path, sizeof(script_path), "%s/../Resources/netwar-launcher.sh", dir);
    if (n < 0 || (size_t)n >= sizeof(script_path)) {
        fprintf(stderr, "Script path too long\n");
        return 1;
    }

    char **new_argv = (char **)calloc((size_t)argc + 2, sizeof(char *));
    if (!new_argv) {
        return 1;
    }
    new_argv[0] = "/bin/bash";
    new_argv[1] = script_path;
    for (int i = 1; i < argc; i++) {
        new_argv[i + 1] = argv[i];
    }
    new_argv[argc + 1] = NULL;

    execv("/bin/bash", new_argv);
    perror("execv");
    free(new_argv);
    return 1;
}
EOF
clang -arch arm64 -arch x86_64 -mmacosx-version-min=12.0 -O2 "$LAUNCHER_SRC" -o "$APP_DIR/Contents/MacOS/netwar-launcher"
rm -f "$LAUNCHER_SRC"
chmod +x "$APP_DIR/Contents/MacOS/netwar-launcher"

cp "$ROOT_DIR"/server/*.py "$APP_DIR/Contents/Resources/server/"
cp "$ROOT_DIR"/runner/*.py "$APP_DIR/Contents/Resources/runner/"
cp "$ROOT_DIR/shim/wsock32.dll" "$APP_DIR/Contents/Resources/shim/wsock32.dll"
cp "$ROOT_DIR/ddraw/ddraw.ini" "$APP_DIR/Contents/Resources/ddraw/ddraw.ini"
python3 "$ROOT_DIR/scripts/generate_icon.py" "$APP_DIR/Contents/Resources/AppIcon.icns"

echo "==> [4/5] Extracting cnc-ddraw and Wine WoW64 into bundle..."
unzip -qo "$DDRAW_ZIP" "ddraw.dll" -d "$APP_DIR/Contents/Resources/ddraw"
tar -xf "$WINE_TAR" -C "$APP_DIR/Contents/Resources/wine"

echo "==> [5/5] Cleaning bundle metadata and quarantine flags..."
find "$APP_DIR" \( -name ".DS_Store" -o -name "__pycache__" \) -prune -exec rm -rf {} +
xattr -dr com.apple.quarantine "$APP_DIR" 2>/dev/null || true

echo "Done! Built self-contained app at: $APP_DIR"
