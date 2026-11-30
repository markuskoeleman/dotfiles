function co --description 'Open project script'
    source ~/.local/bin/scripts/open_project.fish $argv
end

function rm --wraps=trash-put --description 'alias rm=trash-put'
    trash-put $argv
end

function tu --wraps=uni_tasks.py --description 'alias tu=uni_tasks.py'
    uni_tasks.py $argv
end

function tt --wraps=taskwarrior-tui --description 'alias tt=taskwarrior-tui'
    taskwarrior-tui $argv
end

function light
    gsettings set org.gnome.desktop.interface color-scheme prefer-light
    pkill -USR2 -x foot
end

function dark
    gsettings set org.gnome.desktop.interface color-scheme prefer-dark
    pkill -USR1 -x foot
end

