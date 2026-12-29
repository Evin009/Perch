#!/bin/bash
# Fails if a secret, database, or model weight file is in any commit of a range.
# Usage: check_secrets.sh <base>|--all <head>
# Checks every commit in base..head (or all history), and always head itself.
# Prints commits and paths only, never file contents.
# Exit codes: 0 clean, 1 bad file found, 2 could not check.
set -euo pipefail
export LC_ALL=C  # match raw bytes, so any file name works

stop() { echo "Secret check could not run: $1" >&2; exit 2; }

# Reads NUL-separated paths and prints the bad ones. Keep .gitignore in step with this list.
bad_paths() {
    local path
    while IFS= read -r -d '' path; do
        case "/$path" in
            */credentials.json|*/token.json|*/.env|*/.env.*) ;;
            *.db|*.db-wal|*.db-shm|*.db-journal) ;;
            *.sqlite|*.sqlite-wal|*.sqlite-shm|*.sqlite-journal) ;;
            *.sqlite3|*.sqlite3-wal|*.sqlite3-shm|*.sqlite3-journal) ;;
            *.gguf|*.safetensors|*.bin) ;;
            *) case "${path##*/}" in client_secret_*.json) ;; *) continue ;; esac ;;
        esac
        # A control character in a name must not start a new line in the CI log.
        printf '%s %s\n' "$1" "${path//[[:cntrl:]]/?}"
    done
}

[ $# -eq 2 ] || stop "usage: check_secrets.sh <base>|--all <head>"

shallow=$(git rev-parse --is-shallow-repository) || stop "not a git repo"
[ "$shallow" = false ] || stop "this clone is shallow, so commits are missing"

head=$(git rev-parse --verify --quiet "$2^{commit}") || stop "head '$2' is not in this clone"
if [ "$1" = --all ]; then
    range=$head
else
    base=$(git rev-parse --verify --quiet "$1^{commit}") || stop "base '$1' is not in this clone"
    range=$base..$head
fi

commits=$(git rev-list "$range") || stop "cannot list the commits in $range"
[ -n "$commits" ] || commits=$head

# Full file list of each commit, not a diff, so merge commits need no special case.
bad=""
count=0
for commit in $commits; do
    found=$(git ls-tree -r -z --name-only --full-tree "$commit" | bad_paths "$commit") \
        || stop "cannot read commit $commit"
    [ -z "$found" ] || bad="$bad$found"$'\n'
    count=$((count + 1))
done

if [ -n "$bad" ]; then
    echo "These files must not be committed (commit, path):"
    printf '%s' "$bad"
    exit 1
fi
echo "No secrets, databases, or model weights in $count commits."
