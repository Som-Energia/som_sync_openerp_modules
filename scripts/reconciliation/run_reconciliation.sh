#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ $# -lt 2 || $# -gt 3 || ! $1 =~ ^[1-9][0-9]{3}$ ||
      ! $2 =~ ^Q[1-4]$ || ( $# -eq 3 && $3 != --checks ) ]]; then
    echo "Usage: $0 YEAR Q1|Q2|Q3|Q4 [--checks]" >&2
    exit 2
fi

if [[ ! ${ERP_COMPANY:-} =~ ^[1-9][0-9]*$ || ! ${ODOO_COMPANY:-} =~ ^[1-9][0-9]*$ ]]; then
    echo "Set positive ERP_COMPANY and ODOO_COMPANY IDs." >&2
    exit 2
fi

year=$1
case "$2" in
    Q1) start=$year-01-01; end=$year-04-01 ;;
    Q2) start=$year-04-01; end=$year-07-01 ;;
    Q3) start=$year-07-01; end=$year-10-01 ;;
    Q4) start=$year-10-01; end=$((year + 1))-01-01 ;;
esac

scripts=$(cd "$(dirname "$0")" && pwd) || exit 2
base="$HOME/reconciliation/${year}_$2"
mkdir -p "$base" || exit 2
out=$(mktemp -d "$base/run.XXXXXXXX") || exit 2
log() {
    echo "$*" | tee -a "$out/reconciliation.log" >&2
}

elapsed() {
    local seconds=$((SECONDS - $1))
    printf '%02d:%02d:%02d' "$((seconds / 3600))" "$((seconds / 60 % 60))" "$((seconds % 60))"
}

started=$SECONDS
step=0
steps=3
if [[ ${3:-} == --checks ]]; then
    steps=5
fi
status=ERROR
trap 'log "Finished: $(date -Is) | Status: $status | Total: $(elapsed "$started")"' EXIT
log "Reconciliation $year $2 | Started: $(date -Is) | Output: $out"

heartbeat() {
    # CSV goes directly to disk. The pipe stays open until the query exits.
    while true; do
        read -r -t 30 && continue
        (( $? > 128 )) || return 0
        log "[$step/$steps] $1 running... $(elapsed "$step_start")"
    done
}

export_csv() {
    local step_start=$SECONDS
    step=$((step + 1))
    log "[$step/$steps] Exporting $1 ($start to $end, exclusive)"
    {
        python3 -B "$scripts/export_csv.py" "$1" "$start" "$end" "$out" || exit 2
    } | heartbeat "$1" || {
        log "$1 failed after $(elapsed "$step_start")"
        exit 2
    }
    local rows
    rows=$(wc -l < "$out/$1.csv")
    log "$1: $((rows - 1)) rows | $(elapsed "$step_start")"
}

export_csv erp_account_balances
export_csv odoo_account_balances
if [[ ${3:-} == --checks ]]; then
    export_csv erp_date_mismatches
    export_csv erp_invalid_move_lines
fi

step_start=$SECONDS
log "[$steps/$steps] Comparing account balances"
result=0
{
    python3 "$scripts/compare_account_balances.py" \
        "$out/erp_account_balances.csv" "$out/odoo_account_balances.csv" \
        > "$out/differences.csv"
} 2>&1 | tee -a "$out/reconciliation.log" >&2 || {
    # A log write failure is not a comparison mismatch.
    codes=("${PIPESTATUS[@]}")
    [[ ${codes[1]} == 0 ]] || exit 2
    result=${codes[0]}
}
case "$result" in
    0) status=OK ;;
    1) status=DIFFERENCES ;;
    *) exit 2 ;;
esac
log "Comparison: $(elapsed "$step_start")"
exit "$result"
