#!/bin/sh
set -eu
bundle=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
metadata="${XDG_DATA_HOME:-$HOME/.local/share}/com.emage.bv4cam"
locator="$metadata/storage-location.txt"
if [ -n "${LENS_DATA_DIR:-}" ]; then
    data=$LENS_DATA_DIR
elif [ -f "$locator" ]; then
    data=$(iconv -f UTF-16 -t UTF-8 "$locator")
elif [ -f "$metadata/data/config.json" ]; then
    data="$metadata/data"
else
    data=$(zenity --file-selection --directory --title="BV 4CAM — Choose workstation data storage")
fi
case "$data" in
    /*) ;;
    *) printf '%s\n' "Select an absolute data folder." >&2; exit 1 ;;
esac
mkdir -p "$data/logs"
if [ -z "${LENS_DATA_DIR:-}" ] && [ ! -f "$locator" ]; then
    mkdir -p "$metadata"
    (set -C; printf '%s' "$data" | iconv -f UTF-8 -t UTF-16 > "$locator")
fi
log="$data/logs/offline-runtime-setup.log"
printf 'Setting up offline ML runtimes. Progress log: %s\n' "$log"
if ! "$bundle/Runtime/python/3.12/bin/python3" -I "$bundle/Runtime/install_runtime.py" --data "$data" >> "$log" 2>&1; then
    tail -n 30 "$log" >&2
    exit 1
fi
printf '%s\n' "Setup completed."
for app in "$bundle"/*.AppImage; do
    if [ -f "$app" ]; then
        export LENS_DATA_DIR="$data"
        exec "$app" "$@"
    fi
done
