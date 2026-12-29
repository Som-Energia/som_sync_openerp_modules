#!/usr/bin/env bash
# Exercise the runner and real comparator without database access.
set -eu
runner="$(cd "$(dirname "$0")" && pwd)/run_reconciliation.sh"
export ERP_DB=erp ODOO_DB=odoo ERP_COMPANY=1 ODOO_COMPANY=45
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp"
cd "$tmp"

psql() {
    echo "$*" >> "$HOME/calls"
    echo 'account_code,lines,debit,credit,balance'
    if [[ $* == *odoo_account_balances.sql ]]; then
        [[ ${scenario:-} != failure ]] || return 3
        echo "001,${count:-1},10,0,10"
    else
        echo '001,1,10,0,10'
    fi
}
export -f psql

"$runner" 2026 Q4 --checks
[[ $(grep -c 'date_from=2026-10-01 -v date_to=2027-01-01' calls) == 4 ]]
grep -q 'odoo -v company_id=45' calls
grep -q 'erp -v company_id=1' calls
[[ $(wc -l < reconciliation/2026_Q4/run.*/differences.csv) == 1 ]]
log=$(echo reconciliation/2026_Q4/run.*/reconciliation.log)
grep -Fq '[5/5] Comparing account balances' "$log"
grep -Fq 'ERP accounts: 1 | Odoo accounts: 1' "$log"
grep -Fq 'Status: OK | Total:' "$log"

status=0
count=2 "$runner" 2026 Q4 || status=$?
[[ $status == 1 && $(wc -l < calls) == 6 ]]
grep -q '001,mismatch,-1,0,0,0' reconciliation/2026_Q4/run.*/differences.csv
grep -q 'Status: DIFFERENCES' reconciliation/2026_Q4/run.*/reconciliation.log

status=0
scenario=failure "$runner" 2026 Q1 || status=$?
[[ $status == 2 && $(wc -l < calls) == 8 ]]
grep -q 'Status: ERROR' reconciliation/2026_Q1/run.*/reconciliation.log
if compgen -G 'reconciliation/2026_Q1/run.*/differences.csv'; then
    exit 1
fi

status=0
"$runner" 2026 Q5 || status=$?
[[ $status == 2 && $(wc -l < calls) == 8 ]]
