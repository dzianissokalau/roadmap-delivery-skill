#!/bin/sh
# The plugin supplies the helper path and event as separate argv elements.
# Leave stdin untouched for the JSON reader. Ignore user site startup code.
for interpreter in python3 python3.14 python3.13 python3.12 python3.11 python; do
    if "$interpreter" -I -S -c 'import sys; sys.exit(not (3, 11) <= sys.version_info[:2] < (3, 15))' </dev/null >/dev/null 2>&1; then
        exec "$interpreter" -I -S "$@"
    fi
done

# Without Python we can still distinguish an unrelated working directory.
# Stop at a Git boundary, including a linked worktree's .git file.
root=$(pwd -P) || exit 2
while :; do
    for base in "$root/automation" "$root/roadmaps/automation"; do
        [ -L "$base" ] && continue
        if [ "$base" = "$root/roadmaps/automation" ] && [ -L "$root/roadmaps" ]; then
            continue
        fi
        for state in "$base"/*/delivery_state.json; do
            if [ -f "$state" ] && [ ! -L "$state" ] && [ ! -L "${state%/*}" ]; then
                echo "Roadmap Delivery hooks require Python 3.11 through 3.14 on PATH." >&2
                exit 2
            fi
        done
    done
    [ -e "$root/.git" ] && break
    [ "$root" = / ] && break
    root=${root%/*}
    root=${root:-/}
done
exit 0
