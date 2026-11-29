#!/usr/bin/env bash
# Explicit static encrypted export installation; no root or Apache changes.
set -euo pipefail
umask 077
[[ $# == 1 && $(id -u) != 0 ]] || { echo "Usage (webmaster): bash deploy/install-quote-snapshot.sh DOCUMENTROOT"; exit 1; }
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
campaign=$(cd -- "$HOME/.local/share/wikidebia-mia" && pwd -P)
docroot=$(cd -- "$1" && pwd -P)
py="$campaign/venv/bin/python"
key="$campaign/quote-receipts.key"
[[ $(git -C "$repo" symbolic-ref --short HEAD) == main ]]
[[ -f "$campaign/state/works.sqlite3" && -x "$py" && -w "$docroot" ]]
[[ $(cat "$repo/.state/deployed-commit") == "$(git -C "$repo" rev-parse HEAD)" ]]
systemctl --user show-environment >/dev/null
if [[ ! -e "$key" && ! -L "$key" ]]; then
  (set -C; "$py" -c 'import secrets; print(secrets.token_hex(32))' > "$key")
fi
[[ -f "$key" && ! -L "$key" ]]
# First validate the actual export and atomic encrypted publication.
"$py" -B "$repo/kit/scripts/wikidebia_quote_receipt_snapshot.py" publish \
  --project-root "$repo" --resolver-root "$campaign/resolver" --state "$campaign/state" \
  --key-file "$key" --docroot "$docroot"
units="$HOME/.config/systemd/user"
mkdir -p "$units"
for name in wikidebia-quote-snapshot.service wikidebia-quote-snapshot.timer; do
  [[ ! -L "$units/$name" && ( ! -e "$units/$name" || -f "$units/$name" ) ]]
done
# The renderer escapes all literal systemd arguments; no secret values in units.
unit=$("$py" "$repo/deploy/render-quote-snapshot-service.py" "$repo" "$campaign" "$docroot")
printf '%s\n' "$unit" > "$units/wikidebia-quote-snapshot.service"
cat > "$units/wikidebia-quote-snapshot.timer" <<'EOF'
[Unit]
Description=Refresh encrypted Wikidebia receipt snapshot every five minutes
[Timer]
OnCalendar=*:0/5
Persistent=true
[Install]
WantedBy=timers.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now wikidebia-quote-snapshot.timer
systemctl --user list-timers wikidebia-quote-snapshot.timer --no-pager
