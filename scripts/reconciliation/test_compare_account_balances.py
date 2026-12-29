import csv
import unittest
from io import StringIO

from compare_account_balances import compare, read_balances


def export(rows):
    return read_balances(StringIO('account_code,lines,debit,credit,balance\n' + rows))


class CompareBalancesTest(unittest.TestCase):
    def test_equal_amounts_with_different_scales(self):
        erp = export('001,2,0.30,0.10,0.20\n')
        odoo = export('001,2,0.3,0.1,0.2\n')
        self.assertEqual(compare(erp, odoo, StringIO()), 0)

    def test_detects_offsetting_amounts_counts_and_missing_accounts(self):
        erp = export('001,2,10,10,0\n002,1,1,0,1\n003,1,0,0.01,-0.01\n')
        odoo = export('004,1,0,7,-7\n002,2,1,0,1\n001,2,8,8,0\n')
        output = StringIO()
        self.assertEqual(compare(erp, odoo, output), 4)
        output.seek(0)
        self.assertEqual(list(csv.reader(output))[1:], [
            ['001', 'mismatch', '0', '2', '2', '0'],
            ['002', 'mismatch', '-1', '0', '0', '0'],
            ['003', 'only_erp', '1', '0', '0.01', '-0.01'],
            ['004', 'only_odoo', '-1', '0', '-7', '7'],
        ])

    def test_rejects_unreliable_exports(self):
        for rows in ('', ',1,1,0,1\n', '001,1,1,0,1\n' * 2, '001,1,1,0,2\n',
                     '001,1,NaN,0,0\n', '001,1,1,0\n'):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                export(rows)
