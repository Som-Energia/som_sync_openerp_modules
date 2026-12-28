#!/usr/bin/env bash
set -eu
umask 077

if [[ $# -lt 2 || $# -gt 3 || ! $1 =~ ^[1-9][0-9]{3}$ ||
      ! $2 =~ ^Q[1-4]$ || ( $# -eq 3 && $3 != --checks ) ]]; then
    echo "Usage: $0 YEAR Q1|Q2|Q3|Q4 [--checks]" >&2
    exit 2
fi

if [[ -z ${ERP_DB:-} || -z ${ODOO_DB:-} ||
      ! ${ERP_COMPANY:-} =~ ^[1-9][0-9]*$ || ! ${ODOO_COMPANY:-} =~ ^[1-9][0-9]*$ ]]; then
    echo "Set ERP_DB, ODOO_DB and positive ERP_COMPANY and ODOO_COMPANY IDs." >&2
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
echo "Output: $out"

export_csv() {
    echo "Exporting $3 ($start to $end, exclusive)"
    psql -X -v ON_ERROR_STOP=1 --csv -d "$1" -v company_id="$2" \
        -v date_from="$start" -v date_to="$end" -f "$scripts/$3.sql" \
        > "$out/$3.csv" || exit 2
}

export_csv "$ERP_DB" "$ERP_COMPANY" erp_account_balances
export_csv "$ODOO_DB" "$ODOO_COMPANY" odoo_account_balances
if [[ ${3:-} == --checks ]]; then
    export_csv "$ERP_DB" "$ERP_COMPANY" erp_date_mismatches
    export_csv "$ERP_DB" "$ERP_COMPANY" erp_invalid_move_lines
fi

python3 "$scripts/compare_account_balances.py" \
    "$out/erp_account_balances.csv" "$out/odoo_account_balances.csv" \
    > "$out/differences.csv"
