"""Export a reconciliation query using the local scripts/dbconfig.py."""
from __future__ import print_function

import csv
import os
import runpy
import sys
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path

try:
    import psycopg2
except ImportError:
    sys.exit('This Python 3 environment requires psycopg2 for reconciliation.')


ROOT = Path(__file__).resolve().parent
QUERIES = {
    'erp_account_balances': 'psycopg',
    'erp_date_mismatches': 'psycopg',
    'erp_invalid_move_lines': 'psycopg',
    'odoo_account_balances': 'psycopg_odoo',
}


def export(name, start, end, out):
    key = QUERIES[name]
    company = 'ODOO_COMPANY' if key == 'psycopg_odoo' else 'ERP_COMPANY'
    params = dict(company_id=int(os.environ[company]), date_from=start, date_to=end)
    sql = (ROOT / (name + '.sql')).read_text(encoding='utf-8')
    with open(os.devnull, 'w') as sink, redirect_stdout(sink), redirect_stderr(sink):
        config = runpy.run_path(str(ROOT.parent / 'dbconfig.py'))[key]
    with closing(psycopg2.connect(**config)) as conn:
        conn.set_session(readonly=True)
        with conn.cursor() as cursor, (Path(out) / (name + '.csv')).open(
                'w', encoding='utf-8', newline='') as stream:
            cursor.execute(sql, params)
            writer = csv.writer(stream)
            writer.writerow([column[0] for column in cursor.description])
            writer.writerows(cursor)


if __name__ == '__main__':
    try:
        export(*sys.argv[1:])
    except (Exception, SystemExit) as error:
        # Configuration and driver exceptions can include connection details.
        print('Export failed ({}). Check dbconfig.py, access and query.'.format(
            type(error).__name__), file=sys.stderr)
        sys.exit(2)
