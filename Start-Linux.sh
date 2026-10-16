#!/bin/sh
# Local portable launcher. Existing data and credentials are never overwritten.
set -eu
release_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
export LENS_DATA_DIR="${LENS_DATA_DIR:-$release_dir/data}"
mkdir -p "$LENS_DATA_DIR/tmp"
# Keep service extraction on the data drive, not the Ubuntu root filesystem.
export TMPDIR="$LENS_DATA_DIR/tmp"
application="$release_dir/dist/linux/BV-4CAM-Linux/bv-4cam-desktop"
if [ -x "$release_dir/bv-4cam-desktop" ]; then
  application="$release_dir/bv-4cam-desktop"
fi
if [ ! -x "$application" ]; then
  printf '%s\n' 'Linux desktop build is missing. See README_LINUX.md.' >&2
  exit 1
fi
exec "$application" "$@"
