#!/bin/sh
# swap: Z1RC left <-> right of the XPS
# rotate: landscape <-> portrait, preserving its chosen side
set -eu

action=${1:-}
case "$action" in
    swap|rotate) ;;
    *) echo 'Usage: display-layout.sh swap|rotate' >&2; exit 2 ;;
esac

# Change to 90 if that matches the physical stand orientation better.
portrait=270
laptop_name=eDP-1
# Vertical alignment relative to the laptop: top, center, or bottom.
alignment=bottom

notify() {
    if command -v notify-send >/dev/null 2>&1; then
        notify-send -t 3000 'Display' "$1" || true
    fi
}

if ! outputs=$(swaymsg -r -t get_outputs); then
    notify 'Unable to query Sway outputs.'
    exit 1
fi

# Until its EDID is known, identify the portable by its native mode.
# This intentionally does not match the 3440x1440 ultrawide.
portable=$(printf '%s\n' "$outputs" | jq -c --arg laptop "$laptop_name" '
    [.[] | select(
        .active and .name != $laptop
        and .current_mode.width == 2560
        and .current_mode.height == 1600
    )] | if length == 1 then .[0] else empty end
')
if [ -z "$portable" ]; then
    notify 'No unique active Z1RC found.'
    exit 0
fi

laptop=$(printf '%s\n' "$outputs" | jq -c --arg name "$laptop_name" '
    .[] | select(.active and .name == $name)
')
count=$(printf '%s\n' "$outputs" | jq '[.[] | select(.active)] | length')

# Do not inadvertently overlap a third display.
if [ "$count" -gt 2 ] || { [ -z "$laptop" ] && [ "$count" -gt 1 ]; }; then
    notify 'Unsupported multi-monitor layout; no changes made.'
    echo 'Only the XPS + Z1RC layout or the Z1RC alone is supported.' >&2
    exit 1
fi

geometry=$(printf '%s\n' "$portable" |
    jq -r '[.name,.rect.x,.rect.width,.rect.height,.transform] | @tsv')
read -r name px pw ph transform <<EOF
$geometry
EOF

next=$transform
width=$pw
height=$ph

if [ "$action" = rotate ]; then
    case "$transform" in
        normal|180|flipped|flipped-180) next=$portrait ;;
        90|270|flipped-90|flipped-270) next=normal ;;
        *)
            notify "Unexpected display transform: $transform"
            echo "Unexpected transform: $transform" >&2
            exit 1
            ;;
    esac
    # A quarter turn exchanges logical width and height at the same scale.
    width=$ph
    height=$pw
fi

if [ -n "$laptop" ]; then
    geometry=$(printf '%s\n' "$laptop" |
        jq -r '.rect | [.x,.width,.height] | @tsv')
    read -r lx lw lh <<EOF
$geometry
EOF

    if [ "$px" -lt "$lx" ]; then side=left; else side=right; fi
    if [ "$action" = swap ]; then
        case "$side" in left) side=right ;; right) side=left ;; esac
    fi

    # Calculate the portable's position relative to the laptop.
    # Keep the horizontal edges adjacent, with configurable vertical alignment.
    case "$side" in
        left)  x=$((-width)) ;;
        right) x=$lw ;;
    esac
    case "$alignment" in
        top)    y=0 ;;
        center) y=$(( (lh - height) / 2 )) ;;
        bottom) y=$((lh - height)) ;;
        *)
            notify "Invalid display alignment: $alignment"
            exit 1
            ;;
    esac
    # Translate the entire arrangement into non-negative layout coordinates.
    # The relative positions are unchanged, avoiding application issues with
    # negative global coordinates. Explicitly position both outputs.
    laptop_x=0
    laptop_y=0
    if [ "$x" -lt 0 ]; then
        laptop_x=$((-x))
        x=0
    fi
    if [ "$y" -lt 0 ]; then
        laptop_y=$((-y))
        y=0
    fi
    command="output \"$laptop_name\" pos $laptop_x $laptop_y; output \"$name\" transform $next pos $x $y"
    location="$side of laptop"
else
    # Rotation is also usable when the Z1RC is the only active display.
    if [ "$action" != rotate ]; then
        notify 'Laptop display inactive; cannot swap sides.'
        exit 0
    fi
    command="output \"$name\" transform $next pos 0 0"
    location='only active display'
fi

if ! result=$(swaymsg -r -- "$command"); then
    notify 'Display configuration failed.'
    printf '%s\n' "$result" >&2
    exit 1
fi
if ! printf '%s\n' "$result" | jq -e 'length > 0 and all(.[]; .success == true)' >/dev/null; then
    notify 'Display configuration failed.'
    printf '%s\n' "$result" >&2
    exit 1
fi

case "$next" in
    90|270|flipped-90|flipped-270) orientation=Portrait ;;
    *) orientation=Landscape ;;
esac
notify "Z1RC: $orientation · $location"
