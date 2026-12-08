#!/bin/sh
# Apply physical crops and toggle the Deco LW's 2400x1440 screen region.
set -eu
mode=${1:-toggle}
case "$mode" in init|toggle) ;; *) echo 'Usage: tablet-profile.sh [init|toggle]' >&2; exit 2 ;; esac

# Select tablet-tool interfaces by their reported name, not guessed USB IDs.
inputs=$(swaymsg -r -t get_inputs)
find_tablet() {
    printf '%s\n' "$inputs" | jq -r --arg pattern "$1" '
        .[] | select(.type == "tablet_tool")
        | select(.name | ascii_downcase | test($pattern)) | .identifier'
}
apply() {
    result=$(swaymsg -r -- "input \"$1\" $2") || return 1
    printf '%s\n' "$result" | jq -e 'all(.[]; .success == true)' >/dev/null
}
notify() {
    if command -v notify-send >/dev/null 2>&1; then
        notify-send -t 3000 'Tablet' "$1" || true
    fi
}
g640=$(find_tablet 'star[ _-]*g640' | head -n 1)
deco=$(find_tablet 'deco[ _-]*lw' | head -n 1)
if [ -n "$g640" ]; then
    apply "$g640" 'map_from_region 0x5mm 160x95mm'
fi
if [ -n "$deco" ]; then
    apply "$deco" 'map_from_region 0x4.76mm 254x147.635mm'
fi
[ "$mode" = toggle ] || exit 0
if [ -z "$deco" ]; then
    notify 'Deco LW not found; check swaymsg -t get_inputs.'
    echo 'Deco LW tablet tool not found' >&2
    exit 1
fi

outputs=$(swaymsg -r -t get_outputs)
# Match the physical mode from Hyprland, then use logical layout coordinates.
ultrawide=$(printf '%s\n' "$outputs" | jq -c '[.[] | select(.active and .current_mode.width == 3440 and .current_mode.height == 1440)][0] // empty')
state_file="${XDG_RUNTIME_DIR:?XDG_RUNTIME_DIR not set}/sway-tablet-ultrawide-side"
if [ -n "$ultrawide" ]; then
    # Original configuration sets scale 1. Scale proportionally if changed later.
    geometry=$(printf '%s\n' "$ultrawide" | jq -r '.rect | [.x,.y,.width,.height] | @tsv')
    read -r x y width height <<EOI
$geometry
EOI
    region_width=$((width * 2400 / 3440))
    last=left
    if [ -r "$state_file" ]; then read -r last < "$state_file" || last=left; fi
    if [ "$last" = left ]; then
        x=$((x + width - region_width))
        side=right
        message='Ultrawide: Right-Aligned Workspace'
    else
        side=left
        message='Ultrawide: Left-Aligned Workspace'
    fi
    apply "$deco" "map_to_region $x $y $region_width $height"
    printf '%s\n' "$side" > "$state_file"
    notify "$message"
else
    port=$(printf '%s\n' "$outputs" | jq -r '[.[] | select(.active)] | ([.[] | select(.focused)][0] // [.[] | select(.name == "eDP-1")][0] // .[0] // {}) | .name // empty')
    [ -n "$port" ] || { echo 'No active output found' >&2; exit 1; }
    apply "$deco" "map_to_output \"$port\""
    notify 'Standard 16:9 Aspect Ratio Mode'
fi
