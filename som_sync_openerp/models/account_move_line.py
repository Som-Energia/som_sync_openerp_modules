#  -*- coding: utf-8 -*-
from osv import osv


class AccountMoveLine(osv.osv):
    _name = 'account.move.line'
    _inherit = 'account.move.line'

    MAPPING_FIELDS_TO_SYNC = {
        'id': 'pnt_erp_id',
        'account_id': 'account_id',
        'partner_id': 'partner_id',
        'name': 'name',
        'ref': 'ref',
        'debit': 'debit',
        'credit': 'credit',
    }
    ONLY_MOVES_FIELDS_TO_SYNC = dict(
        MAPPING_FIELDS_TO_SYNC, analytic_account_id='analytic_account_id')
    MAPPING_FK = {
        'account_id': 'account.account',
        'partner_id': 'res.partner',
        'analytic_account_id': 'account.analytic.account',
    }
    MAPPING_CONSTANTS = {
    }

    @staticmethod
    def _allows_sync_analytics(account_code):
        return (account_code or '').startswith(('6', '7'))

    def filter_sync_fields(self, cr, uid, line_id, mapping_fields, context=None):
        if 'analytic_account_id' not in mapping_fields:
            return mapping_fields
        line = self.browse(cr, uid, line_id, context=context)
        if self._allows_sync_analytics(line.account_id.code):
            return mapping_fields
        mapping_fields = mapping_fields.copy()
        del mapping_fields['analytic_account_id']
        return mapping_fields

    def get_default_sync_fk(self, cr, uid, line_id, field, context=None):
        """Return a local default FK for export without changing the source line."""
        if field != 'analytic_account_id' or \
                self.pool.get('odoo.sync')._get_profile(context) != 'only_moves':
            return False
        return self.get_default_analytic_account(cr, uid, line_id, context=context)

    def hook_last_modifications(self, cr, uid, data, context=None):
        if context is None:
            context = {}
        if self.pool.get('odoo.sync')._get_profile(context) == 'only_moves' and \
                not data.get('analytic_account_id'):
            data.pop('analytic_account_id', None)
        data['name'] = data.get('ref', False) or data.get('name', '')
        data.pop('ref', False)
        return data


AccountMoveLine()
