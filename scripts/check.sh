#!/usr/bin/env bash
# Полная проверка: стиль и все тесты. Наборы независимы, поэтому идут одновременно.
cd "$(dirname "$0")/.." || exit 1
py=${PYTHON:-.venv/bin/python}
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
pids=()
run() { "${@:2}" >"$out/$1" 2>&1 & pids+=("$!:$1"); }
run lint "$py" -m ruff check .
run format "$py" -m ruff format --check .
for f in tests/test_*.py; do
  run "$(basename "$f" .py)" "$py" -m pytest -q -p no:cacheprovider --basetemp="$out/tmp-$(basename "$f" .py)" "$f"
done
bad=0
for p in "${pids[@]}"; do
  name=${p#*:}
  if wait "${p%%:*}"; then echo "ок   $name: $(tail -1 "$out/$name")"
  else bad=1; echo "СБОЙ $name"; grep -E '^(FAILED|ERROR|E  )|passed|failed|error' "$out/$name" | cut -c1-300 | head -30; fi
done
exit $bad
