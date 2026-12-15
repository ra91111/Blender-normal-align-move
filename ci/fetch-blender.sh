#!/usr/bin/env bash
set -euo pipefail
version=${1:?Blender version required}
dest=${2:?Destination required}
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
series=${version%.*}
archive="blender-${version}-linux-x64.tar.xz"
url="https://download.blender.org/release/Blender${series}/${archive}"
mkdir -p "$dest"
if [[ -x "$dest/blender" ]] && "$dest/blender" --version | grep -Fxq "Blender $version"; then
  "$dest/blender" --version
  exit 0
fi
# Retry HTTP errors including temporary CDN 403 responses; never skip validation.
curl --fail --location --retry 5 --retry-all-errors --retry-max-time 180 --connect-timeout 30 "$url" -o "$dest/$archive"
xz -t "$dest/$archive"
tar -xJf "$dest/$archive" --strip-components=1 -C "$dest"
rm "$dest/$archive"
"$dest/blender" --version
