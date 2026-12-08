#!/usr/bin/bash

if [[ $# -eq 1 ]]; then
    selected=$1
else
    selected=$(find ~/uni/mathcanvas -mindepth 1 -maxdepth 4 "-name" "*.mathcanvas" | sed "s|^$HOME/||" | fzf)
	    # Add home path back
    if [[ -n "$selected" ]]; then
        selected="$HOME/$selected"
    fi
fi

if [[ -z $selected ]]; then
    exit 1
fi

mathcanvas $selected
