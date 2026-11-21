#!/usr/bin/env bash
set -euo pipefail
tools_dir="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$tools_dir/../../../.." && pwd)"
py="${KIRO_PYTHON:-$repo/backend/.venv/bin/python}"
pg_bin="${KIRO_PG_BIN:-$(pg_config --bindir)}"
work="$(mktemp -d /tmp/kiro-summary.XXXXXX)"
out="${1:-$repo/test-results/portfolio-summary-$(date +%Y%m%d-%H%M%S).json}"
"$pg_bin/initdb" -D "$work/db" -U kiro_eval --no-locale --encoding=UTF8 --auth-local=trust --auth-host=reject >/dev/null
"$pg_bin/pg_ctl" -D "$work/db" -l "$work/postgres.log" -o "-k $work -p 55437 -c listen_addresses=''" -w start
cleanup() {
  "$pg_bin/pg_ctl" -D "$work/db" -m fast -w stop && rm -rf -- "$work"
}
trap cleanup EXIT
"$pg_bin/createdb" -h "$work" -p 55437 -U kiro_eval kiro_summary_eval
"$py" "$tools_dir/measure.py" "$work" "$out" --seed
