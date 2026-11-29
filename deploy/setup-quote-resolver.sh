#!/usr/bin/env bash
# Explicit Codex setup, install only the reviewed producer and requirements.
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
root=".state/quote-resolver-code"
pin=$(python -B - <<'PY'
import ast
from pathlib import Path
for node in ast.parse(Path("kit/scripts/wikidebia_quote_index_collect.py").read_text()).body:
    if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "RESOLVER_COMMIT" for t in node.targets):
        print(ast.literal_eval(node.value))
        break
else:
    raise SystemExit("resolver pin missing")
PY
)
[[ "$pin" =~ ^[a-f0-9]{40}$ ]]
[[ ! -L .state ]]
mkdir -p .state
if [[ ! -e "$root" && ! -L "$root" ]]; then
  git init --quiet "$root"
fi
[[ ! -L "$root" && -d "$root/.git" && ! -L "$root/.git" ]]
if ! git -C "$root" cat-file -e "$pin^{commit}"; then
  git -C "$root" fetch --depth=1 --no-tags https://github.com/wikinuma/wikidebia-quote-resolver.git "$pin"
fi
# Read requirements from the reviewed Git object; never execute arbitrary HEAD.
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
git -C "$root" show "$pin:requirements-navigation.txt" > "$tmp/requirements-navigation.txt"
git -C "$root" show "$pin:requirements.txt" > "$tmp/requirements.txt"
python -m pip install -r "$tmp/requirements-navigation.txt" -r kit/requirements-quote-receipts.txt
