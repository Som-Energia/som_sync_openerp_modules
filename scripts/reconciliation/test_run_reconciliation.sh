#!/usr/bin/env bash
# Copy only the reconciliation tools; never load the user's dbconfig.py.
set -eu
export ERP_COMPANY=1 ODOO_COMPANY=45
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp"
mkdir "$tmp/tools"
cp "$(dirname "$0")"/{*.py,*.sql,run_reconciliation.sh} "$tmp/tools/"
runner="$tmp/tools/run_reconciliation.sh"
cd "$tmp"

cat > dbconfig.py <<'PY'
psycopg = dict(database='erp', password='fixture-secret')
psycopg_odoo = dict(database='odoo', password='fixture-secret')
print(psycopg)
PY
cat > tools/psycopg2.py <<'PY'
import os
from unittest.mock import MagicMock

def connect(database, password):
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.description = [(k,) for k in ('account_code', 'lines', 'debit', 'credit', 'balance')]
    def execute(sql, params):
        conn.set_session.assert_called_once_with(readonly=True)
        assert params['company_id'] == {'erp': 1, 'odoo': 45}[database]
        with open('calls', 'a') as calls:
            print(database, params['date_from'], params['date_to'], file=calls)
        if database == 'odoo' and os.getenv('scenario') == 'failure':
            raise RuntimeError(password)
    cursor.execute.side_effect = execute
    count = os.getenv('count', 1) if database == 'odoo' else 1
    cursor.__iter__.return_value = [('001', count, 10, 0, 10)]
    return conn
PY

"$runner" 2026 Q4 --checks > output 2>&1
[[ $(grep -c '2026-10-01 2027-01-01' calls) == 4 ]]
[[ $(grep -c '^erp ' calls) == 3 ]]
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
scenario=failure "$runner" 2026 Q1 >> output 2>&1 || status=$?
if grep -rq 'fixture-secret' output reconciliation; then
    exit 1
fi
[[ $status == 2 && $(wc -l < calls) == 8 ]]
grep -q 'Status: ERROR' reconciliation/2026_Q1/run.*/reconciliation.log
if compgen -G 'reconciliation/2026_Q1/run.*/differences.csv'; then
    exit 1
fi

status=0
"$runner" 2026 Q5 || status=$?
[[ $status == 2 && $(wc -l < calls) == 8 ]]
