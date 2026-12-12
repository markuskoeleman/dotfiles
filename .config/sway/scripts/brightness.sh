#!/bin/sh

result=$(brightnessctl -m set "$1") || exit 1
brightness=$(printf '%s\n' "$result" | cut -d, -f4)

exec notify-send -a brightness -t 1000 \
    -h string:x-canonical-private-synchronous:brightness \
    "Brightness: $brightness"
