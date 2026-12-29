"""Compare two quarterly exports and write discrepancies to stdout as CSV."""

from __future__ import print_function

import argparse
import csv
import sys
from decimal import Decimal, InvalidOperation


FIELDS = ['account_code', 'lines', 'debit', 'credit', 'balance']


def read_balances(stream):
    reader = csv.reader(stream, strict=True)
    if next(reader, None) != FIELDS:
        raise ValueError('Expected header: ' + ','.join(FIELDS))
    balances = {}
    for row in reader:
        try:
            code, count, debit, credit, balance = row
            if not code.strip() or code in balances:
                raise ValueError('Missing or duplicate account code: ' + code)
            amounts = tuple(map(Decimal, (debit, credit, balance)))
            if not all(value.is_finite() for value in amounts):
                raise ValueError('Non-finite amount')
            if int(count) <= 0 or amounts[0] - amounts[1] != amounts[2]:
                raise ValueError('Invalid count or inconsistent balance for ' + code)
            balances[code] = (int(count),) + amounts
        except (ValueError, InvalidOperation) as error:
            raise ValueError('Line {}: {}'.format(reader.line_num, error))
    if not balances:
        raise ValueError('Empty export; check company and dates')
    return balances


def compare(erp, odoo, output):
    writer = csv.writer(output)
    writer.writerow(['account_code', 'status'] + ['delta_' + field for field in FIELDS[1:]])
    differences = 0
    for code in sorted(set(erp) | set(odoo)):
        if code not in erp:
            status = 'only_odoo'
        elif code not in odoo:
            status = 'only_erp'
        elif erp[code] != odoo[code]:
            status = 'mismatch'
        else:
            continue
        left = erp.get(code, (0,) * 4)
        right = odoo.get(code, (0,) * 4)
        writer.writerow([code, status] + [a - b for a, b in zip(left, right)])
        differences += 1
    return differences


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('erp')
    parser.add_argument('odoo')
    args = parser.parse_args()
    exports = []
    for path in (args.erp, args.odoo):
        try:
            with open(path, encoding='utf-8-sig', newline='') as stream:
                exports.append(read_balances(stream))
        except (OSError, ValueError, csv.Error) as error:
            parser.error('{}: {}'.format(path, error))
    differences = compare(exports[0], exports[1], sys.stdout)
    print('ERP accounts: {} | Odoo accounts: {}'.format(len(exports[0]), len(exports[1])),
          file=sys.stderr)
    print('Accounts with differences: {}'.format(differences), file=sys.stderr)
    return int(differences > 0)


if __name__ == '__main__':
    sys.exit(main())
