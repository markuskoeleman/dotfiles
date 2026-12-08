#!/usr/bin/env bash

# ==========================================
# Hyprland System Overview
# ==========================================

set -u

# ------------------------------------------
# Brightness
# ------------------------------------------

get_brightness() {
    command -v brightnessctl >/dev/null 2>&1 || {
        printf 'N/A (brightnessctl missing)'
        return
    }

    local current maximum

    current=$(brightnessctl -c backlight g 2>/dev/null) || {
        printf 'N/A (no backlight)'
        return
    }

    maximum=$(brightnessctl -c backlight m 2>/dev/null) || {
        printf 'N/A (no backlight)'
        return
    }

    if [[ "$current" =~ ^[0-9]+$ &&
          "$maximum" =~ ^[0-9]+$ &&
          "$maximum" != "0" ]]; then

        awk -v c="$current" -v m="$maximum" \
            'BEGIN { printf "%.0f%%", (c / m) * 100 }'
    else
        printf 'N/A'
    fi
}

# ------------------------------------------
# Volume
# ------------------------------------------

get_volume() {
    command -v wpctl >/dev/null 2>&1 || {
        printf 'N/A (wpctl missing)'
        return
    }

    local raw value

    raw=$(wpctl get-volume @DEFAULT_AUDIO_SINK@ 2>/dev/null) || {
        printf 'N/A (no audio sink)'
        return
    }

    value=$(awk '{
        for (i = 1; i <= NF; i++) {
            if ($i ~ /^[0-9]+([.][0-9]+)?$/) {
                printf "%.0f%%", $i * 100
                exit
            }
        }
    }' <<< "$raw")

    [[ -n "$value" ]] || value='N/A'

    if [[ "$raw" == *'[MUTED]'* ]]; then
        value+=' (muted)'
    fi

    printf '%s' "$value"
}

# ------------------------------------------
# Wi-Fi
# ------------------------------------------

get_wifi() {
    command -v nmcli >/dev/null 2>&1 || {
        printf 'N/A (nmcli missing)'
        return
    }

    local radio wifi_device connection ssid signal wifi_state

    radio=$(nmcli radio wifi 2>/dev/null || true)

    if [[ -z "$radio" ]]; then
        printf 'Unavailable'
        return
    fi

    if [[ "$radio" == 'disabled' ]]; then
        printf 'Off'
        return
    fi

    # Find the connected Wi-Fi interface.
    wifi_device=$(nmcli -t -f DEVICE,TYPE,STATE device status 2>/dev/null |
        awk -F: '$2 == "wifi" && $3 ~ /^connected/ {
            print $1
            exit
        }')

    if [[ -z "$wifi_device" ]]; then
        wifi_state=$(nmcli -t -f TYPE,STATE device status 2>/dev/null |
            awk -F: '$1 == "wifi" {
                print $2
                exit
            }')

        if [[ -z "$wifi_state" ]]; then
            printf 'No Wi-Fi device'
        elif [[ "$wifi_state" == 'unavailable' ]]; then
            printf 'Unavailable'
        else
            printf 'Disconnected'
        fi

        return
    fi

    # Get the active connection and its SSID.
    connection=$(nmcli -g GENERAL.CONNECTION device show "$wifi_device" 2>/dev/null | head -n 1)

    ssid=''

    if [[ -n "$connection" && "$connection" != '--' ]]; then
        ssid=$(nmcli -g 802-11-wireless.ssid connection show "$connection" 2>/dev/null | head -n 1)
    fi

    [[ -n "$ssid" && "$ssid" != '--' ]] || ssid="$connection"
    [[ -n "$ssid" ]] || ssid='Connected'

    # Read signal strength without triggering a new scan.
    signal=$(nmcli -t -e yes -f IN-USE,SIGNAL device wifi list --rescan no 2>/dev/null |
        awk -F: '$1 == "*" {
            print $NF
            exit
        }')

    if [[ "$signal" =~ ^[0-9]+$ ]]; then
        printf '%s (%s%%)' "$ssid" "$signal"
    else
        printf '%s' "$ssid"
    fi
}

# ------------------------------------------
# Bluetooth
# ------------------------------------------

get_bluetooth() {
    command -v bluetoothctl >/dev/null 2>&1 || {
        printf 'N/A (bluetoothctl missing)'
        return
    }

    local info powered connected

    info=$(bluetoothctl show 2>/dev/null || true)

    powered=$(awk -F': ' '/Powered:/ {
        print tolower($2)
        exit
    }' <<< "$info")

    case "$powered" in
        yes)
            connected=$(bluetoothctl devices Connected 2>/dev/null |
                sed -E 's/^Device [^ ]+ //' |
                paste -sd ', ' -)

            if [[ -n "$connected" ]]; then
                printf 'On · %s' "$connected"
            else
                printf 'On · no devices connected'
            fi
            ;;

        no)
            printf 'Off'
            ;;

        *)
            printf 'Unavailable'
            ;;
    esac
}

# ------------------------------------------
# Battery
# ------------------------------------------

get_battery() {
    local capacity_file capacity status_file status

    for capacity_file in /sys/class/power_supply/BAT*/capacity; do
        [[ -r "$capacity_file" ]] || continue

        capacity=$(<"$capacity_file")

        status_file="${capacity_file%/capacity}/status"
        status=''

        [[ -r "$status_file" ]] && status=$(<"$status_file")

        if [[ -n "$status" ]]; then
            printf '%s%% (%s)' "$capacity" "$status"
        else
            printf '%s%%' "$capacity"
        fi

        return
    done

    printf 'N/A (no battery)'
}

# ------------------------------------------
# Memory
# ------------------------------------------

get_memory() {
    if [[ ! -r /proc/meminfo ]]; then
        printf 'N/A'
        return
    fi

    awk '
        /^MemTotal:/ {
            total = $2
            have_total = 1
        }

        /^MemAvailable:/ {
            available = $2
            have_available = 1
        }

        END {
            if (have_total && have_available) {
                used = total - available

                printf "%.1f / %.1f GiB",
                    used / 1048576,
                    total / 1048576
            } else {
                print "N/A"
            }
        }
    ' /proc/meminfo
}

# ------------------------------------------
# Hyprland Workspaces
# ------------------------------------------

get_workspaces() {
    local current workspaces

    # Current workspace on the focused monitor
    current=$(hyprctl -j activeworkspace 2>/dev/null |
        jq -r '.name // empty')

    if [[ -z "$current" ]]; then
        printf 'Unavailable'
        return
    fi

    # All other nonempty workspaces, across all monitors
    workspaces=$(hyprctl -j workspaces 2>/dev/null |
        jq -r --arg current "$current" '
            [
                .[]
                | select(
                    .name != $current
                    and (.windows // 0) > 0
                )
            ]
            | sort_by(.id)
            | map("○ " + .name)
            | join("  ")
        ')

    printf '● %s' "$current"

    if [[ -n "$workspaces" ]]; then
        printf '  %s' "$workspaces"
    fi
}

# ==========================================
# Build Dashboard
# ==========================================

brightness=$(get_brightness)
volume=$(get_volume)
wifi=$(get_wifi)
bluetooth=$(get_bluetooth)

battery=$(get_battery)
memory=$(get_memory)

workspaces=$(get_workspaces)


message=$(cat <<EOF
SYSTEM · $(date '+%a %d %b · %H:%M')

Brightness: $brightness · Volume: $volume
Wi-Fi: $wifi
Bluetooth: $bluetooth
Battery: $battery
Memory: $memory

Workspaces: $workspaces
EOF
)

# Compact notification
hyprctl notify -1 10000 0 "fontsize:10 $message"
