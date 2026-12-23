#!/bin/sh
# Installs or updates radiance-cli for this user: the `radiance` command and its Tab completion for bash.
# From a copy of the project it installs that copy, otherwise it downloads the newest version.
set -eu

URL=${RADIANCE_CLI_URL:-https://raw.githubusercontent.com/batvani/radiance-cli/main/radiance}
BIN=$HOME/.local/bin
TAB=${XDG_DATA_HOME:-$HOME/.local/share}/bash-completion/completions
MARK='radiance -- run the radiance inference server from its Docker image'

fail() { echo "install: $1" >&2; exit 1; }
ours() { head -n 5 "$1" 2>/dev/null | grep -qF -e "$MARK"; }

# In a function, so that a download of this script that breaks off halfway runs nothing.
main() {
    command -v python3 >/dev/null || fail "Python 3 is missing. Install it first"
    if [ -e "$BIN/radiance" ] && ! ours "$BIN/radiance"; then
        fail "$BIN/radiance is another program. Move it away first; nothing was changed"
    fi
    mkdir -p "$BIN" "$TAB"
    new=$(mktemp "$BIN/.radiance-XXXXXX")
    trap 'rm -f "$new"' EXIT
    trap 'exit 1' HUP INT TERM

    here=
    case $0 in *install.sh) here=$(dirname "$0")/radiance;; esac
    if [ -n "$here" ] && [ -f "$here" ]; then
        cp "$here" "$new"
    else
        command -v curl >/dev/null || fail "curl is missing. Install it first"
        curl -fsSL "$URL" -o "$new" || fail "could not download $URL"
    fi
    ours "$new" || fail "that is not radiance-cli; nothing was changed"
    python3 "$new" completion > "$new.tab" || { rm -f "$new.tab"; fail "it does not run with this Python; nothing was changed"; }
    chmod 755 "$new"
    mv "$new.tab" "$TAB/radiance"
    mv "$new" "$BIN/radiance"

    echo "installed: $BIN/radiance"
    echo "Tab completion works in new bash terminals"
    found=$(command -v radiance || true)
    if [ -z "$found" ]; then
        echo "$BIN is not in your PATH. Add this line to ~/.bashrc and open a new terminal:"
        echo '  export PATH="$HOME/.local/bin:$PATH"'
    elif ! ours "$found"; then
        echo "note: typing radiance starts another program, $found. Put $BIN first in your PATH"
    fi
    command -v docker >/dev/null || echo "note: Docker is not installed, and radiance needs it"
    echo "Next: radiance start"
}

main
