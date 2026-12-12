#!/bin/sh

sink="@DEFAULT_AUDIO_SINK@"

case "$1" in
    mute)
        wpctl set-mute "$sink" toggle || exit 1
        ;;
    *)
        wpctl set-volume -l 1 "$sink" "$1" || exit 1
        ;;
esac

volume=$(wpctl get-volume "$sink") || exit 1

case "$volume" in
    *MUTED*) text="Muted" ;;
    *) text=$(printf '%s\n' "$volume" | awk '{printf "%.0f%%", $2 * 100}') ;;
esac

exec notify-send -a volume -t 1000 \
    -h string:x-canonical-private-synchronous:volume \
    "Volume: $text"
