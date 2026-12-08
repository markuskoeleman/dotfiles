#!/bin/sh
# Same ACPI lid path as the original config; native bindswitch handles later events.
if grep -qi 'closed' /proc/acpi/button/lid/LID0/state 2>/dev/null; then
    swaymsg 'output eDP-1 disable' >/dev/null
fi
