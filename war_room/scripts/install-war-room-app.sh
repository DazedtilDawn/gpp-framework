#!/bin/zsh

set -euo pipefail

PROJECT_ROOT="/Users/axiom/clawd/projects/gpp_framework"
WAR_ROOM_ROOT="${PROJECT_ROOT}/war_room"
ASSETS_ROOT="${WAR_ROOM_ROOT}/assets"
SCRIPTS_ROOT="${WAR_ROOM_ROOT}/scripts"
DESKTOP_ROOT="/Users/axiom/Desktop"
APP_NAME="War Room.app"
APP_ROOT="${DESKTOP_ROOT}/${APP_NAME}"
CONTENTS_ROOT="${APP_ROOT}/Contents"
MACOS_ROOT="${CONTENTS_ROOT}/MacOS"
RESOURCES_ROOT="${CONTENTS_ROOT}/Resources"
ICON_SVG="${ASSETS_ROOT}/war-room-icon.svg"
ICONSET_ROOT="${ASSETS_ROOT}/WarRoom.iconset"
ICON_FILE="${RESOURCES_ROOT}/WarRoom.icns"
LAUNCHER_TARGET="${SCRIPTS_ROOT}/launch-war-room.sh"

mkdir -p "${DESKTOP_ROOT}"

if [[ ! -f "${ICON_SVG}" ]]; then
  print -r -- "Missing icon source: ${ICON_SVG}" >&2
  exit 1
fi

if [[ ! -x "${LAUNCHER_TARGET}" ]]; then
  print -r -- "Missing launcher target: ${LAUNCHER_TARGET}" >&2
  exit 1
fi

rm -rf "${ICONSET_ROOT}"
mkdir -p "${ICONSET_ROOT}"

tmp_dir="$(mktemp -d)"
trap 'rm -rf "${tmp_dir}" "${ICONSET_ROOT}"' EXIT

master_png="${tmp_dir}/war-room-1024.png"
/usr/bin/sips -s format png "${ICON_SVG}" --out "${master_png}" >/dev/null

render_icon() {
  local size="$1"
  local target="$2"
  /usr/bin/sips -z "${size}" "${size}" "${master_png}" --out "${ICONSET_ROOT}/${target}" >/dev/null
}

render_icon 16 icon_16x16.png
render_icon 32 icon_16x16@2x.png
render_icon 32 icon_32x32.png
render_icon 64 icon_32x32@2x.png
render_icon 128 icon_128x128.png
render_icon 256 icon_128x128@2x.png
render_icon 256 icon_256x256.png
render_icon 512 icon_256x256@2x.png
render_icon 512 icon_512x512.png
cp "${master_png}" "${ICONSET_ROOT}/icon_512x512@2x.png"

/usr/bin/iconutil -c icns "${ICONSET_ROOT}" -o "${tmp_dir}/WarRoom.icns"

rm -rf "${APP_ROOT}"
mkdir -p "${MACOS_ROOT}" "${RESOURCES_ROOT}"

cat > "${CONTENTS_ROOT}/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
  <dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>en</string>
    <key>CFBundleDisplayName</key>
    <string>War Room</string>
    <key>CFBundleExecutable</key>
    <string>war-room-launcher</string>
    <key>CFBundleIconFile</key>
    <string>WarRoom.icns</string>
    <key>CFBundleIdentifier</key>
    <string>com.axiom.war-room</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>War Room</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0</string>
    <key>CFBundleVersion</key>
    <string>1</string>
    <key>LSMinimumSystemVersion</key>
    <string>12.0</string>
  </dict>
</plist>
EOF

cat > "${MACOS_ROOT}/war-room-launcher" <<EOF
#!/bin/zsh
exec "${LAUNCHER_TARGET}"
EOF

chmod +x "${MACOS_ROOT}/war-room-launcher"
cp "${tmp_dir}/WarRoom.icns" "${ICON_FILE}"
/usr/bin/touch "${APP_ROOT}"

print -r -- "Installed ${APP_ROOT}"
