#!/bin/sh
# Configure the G640 and Deco LW under Sway.
# init: apply the matching crop and mapping without toggling sides.
# toggle: flip ultrawide sides, or map to the focused output.
set -eu

mode=${1:-toggle}
case "$mode" in
    init|toggle) ;;
    *) echo 'Usage: tablet-profile.sh [init|toggle]' >&2; exit 2 ;;
esac

inputs=$(swaymsg -r -t get_inputs)

find_tablet() {
    printf '%s\n' "$inputs" | jq -r --arg pattern "$1" '
        [.[] | select(.type == "tablet_tool")
        | select(.name | ascii_downcase | test($pattern))][0].identifier // empty'
}

apply() {
    result=$(swaymsg -r -- "input \"$1\" $2") || return 1
    printf '%s\n' "$result" |
        jq -e 'length > 0 and all(.[]; .success == true)' >/dev/null
}

notify() {
    if command -v notify-send >/dev/null 2>&1; then
        notify-send -t 3000 'Tablet' "$1" || true
    fi
}

# Compute a centered crop using the tablet's native aspect ratio and
# the mapped region's logical width/height. Sway accepts 0..1 fractions.
crop_for_target() {
    LC_ALL=C awk -v tw="$1" -v th="$2" -v sw="$3" -v sh="$4" '
        BEGIN {
            if (tw <= 0 || th <= 0 || sw <= 0 || sh <= 0)
                exit 1
            x = y = 0

            if (sw * th > sh * tw)
                y = (1 - tw * sh / (th * sw)) / 2
            else if (sw * th < sh * tw)
                x = (1 - th * sw / (tw * sh)) / 2

            printf "%.9fx%.9f %.9fx%.9f\n", x, y, 1-x, 1-y
        }'
}

g640=$(find_tablet 'star[ _-]*g640')
deco=$(find_tablet 'deco[ _-]*lw')

# Keep the existing G640 crop unchanged.
if [ -n "$g640" ]; then
    apply "$g640" 'map_from_region 0x5mm 160x95mm'
fi

if [ -z "$deco" ]; then
    [ "$mode" = init ] && exit 0
    notify 'Deco LW not found; check swaymsg -t get_inputs.'
    echo 'Deco LW tablet tool not found' >&2
    exit 1
fi

outputs=$(swaymsg -r -t get_outputs)

# Prefer the 3440x1440 ultrawide while it is active in landscape mode.
ultrawide=$(printf '%s\n' "$outputs" | jq -c '
    [.[] | select(
        .active
        and .current_mode.width == 3440
        and .current_mode.height == 1440
        and .rect.width > .rect.height
    )][0] // empty')

if [ -n "$ultrawide" ]; then
    geometry=$(printf '%s\n' "$ultrawide" |
        jq -r '.rect | [.x,.y,.width,.height] | @tsv')
    read -r x y width height <<EOI
$geometry
EOI

    # 2400x1440 at scale 1; preserve the 5:3 region at other scales.
    # Round to the nearest whole logical pixel.
    region_width=$(( (height * 5 + 1) / 3 ))

    if [ "$region_width" -le 0 ] || [ "$region_width" -gt "$width" ]; then
        echo 'Invalid ultrawide mapping geometry' >&2
        exit 1
    fi

    state_file="${XDG_RUNTIME_DIR:?XDG_RUNTIME_DIR not set}/sway-tablet-ultrawide-side"
    last=left
    if [ -r "$state_file" ]; then
        read -r last < "$state_file" || last=left
    fi
    case "$last" in left|right) ;; *) last=left ;; esac

    side=$last
    if [ "$mode" = toggle ]; then
        case "$last" in
            left) side=right ;;
            right) side=left ;;
        esac
    fi

    case "$side" in
        right)
            x=$((x + width - region_width))
            message='Ultrawide: Right-Aligned Workspace'
            ;;
        left)
            message='Ultrawide: Left-Aligned Workspace'
            ;;
    esac

    # The Deco LW is natively 5:3, matching this region.
    # Explicitly reset any previous physical crop.
    apply "$deco" 'map_from_region 0x0 1x1'
    apply "$deco" "map_to_region $x $y $region_width $height"
    printf '%s\n' "$side" > "$state_file"
else
    # Prefer the focused output, then the laptop, then any active output.
    target=$(printf '%s\n' "$outputs" | jq -c '
        [.[] | select(.active and .rect.width > 0 and .rect.height > 0)]
        | ([.[] | select(.focused)][0]
            // [.[] | select(.name == "eDP-1")][0]
            // .[0] // empty)')

    if [ -z "$target" ]; then
        [ "$mode" = init ] && exit 0
        echo 'No active output found' >&2
        exit 1
    fi

    geometry=$(printf '%s\n' "$target" |
        jq -r '[.name,.rect.width,.rect.height] | @tsv')
    read -r port width height <<EOI
$geometry
EOI

    # Deco LW native active area: 254 x 152.4 mm (5:3).
    # Logical geometry accounts for output rotation and scaling.
    crop=$(crop_for_target 254 152.4 "$width" "$height")
    apply "$deco" "map_from_region $crop"
    apply "$deco" "map_to_output \"$port\""
    message="$port: ${width}x${height} aspect ratio"
fi

if [ "$mode" = toggle ]; then
    notify "$message"
fi
