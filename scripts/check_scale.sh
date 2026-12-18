#!/usr/bin/env bash
# Lint the design with queue counts and flow table sizes other than the
# defaults.
#
# NUM_Q and FLOWS are parameters of nic_top, so each configuration is one
# verilator -Wall run with -G overrides. Catches widths and loops that only
# work at 2 queues and 16 flows. Elaboration only, no simulation.
#
# Usage: check_scale.sh <verilator> <lint_dir> "<src files>"
set -u

VERILATOR="$1"; LINT="$2"; SRCS="$3"

# queues flows
CONFIGS=("1 4" "2 16" "4 16" "4 64")
fail=0

for cfg in "${CONFIGS[@]}"; do
  read -r q f <<< "$cfg"
  printf '  %-24s ' "$q queues, $f flows"
  # shellcheck disable=SC2086
  if err=$("$VERILATOR" --lint-only -Wall --timing --top-module nic_top \
             -GNUM_Q="$q" -GFLOWS="$f" \
             "$LINT/waivers.vlt" "$LINT/waivers_scale.vlt" $SRCS 2>&1); then
    echo "elaborates clean"
  else
    echo "FAIL"
    echo "$err" | grep -E '^%(Error|Warning)' | head -8 | sed 's/^/      /'
    fail=1
  fi
done

exit $fail
