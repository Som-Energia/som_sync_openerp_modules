
# -*- coding: utf-8 -*-
from __future__ import absolute_import
from destral import testing
import mock
import requests
from osv import osv
from som_sync_openerp.models import odoo_sync


class TestAccountMove(testing.OOTestCaseWithCursor):

    def setUp(self):
        self.am_obj = self.openerp.pool.get("account.move")
        self.aml_obj = self.openerp.pool.get("account.move.line")
        self.account_obj = self.openerp.pool.get("account.account")
        self.imd_obj = self.openerp.pool.get("ir.model.data")
        self.sync_obj = self.openerp.pool.get("odoo.sync")
        super(TestAccountMove, self).setUp()
        line_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'account_move_line_001')[1]
        line = self.aml_obj.browse(self.cursor, self.uid, line_id)
        self.account_obj.write(self.cursor, self.uid, [line.account_id.id], {'code': '600TEST'})

    def test_move_line_analytic_account_is_sent_for_only_moves_from_static_mapping(self):
        self.assertNotIn(
            'analytic_account_id', self.aml_obj.MAPPING_FIELDS_TO_SYNC)
        self.assertEqual(
            self.aml_obj.ONLY_MOVES_FIELDS_TO_SYNC['analytic_account_id'],
            'analytic_account_id')
        self.assertEqual(
            self.aml_obj.MAPPING_FK['analytic_account_id'],
            'account.analytic.account')

        line_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_line_001"
        )[1]
        line = self.aml_obj.browse(self.cursor, self.uid, line_id)
        company_id = self.openerp.pool.get("res.users").browse(
            self.cursor, self.uid, self.uid
        ).company_id.id
        analytic_id = self.openerp.pool.get("account.analytic.account").create(
            self.cursor,
            self.uid,
            {
                "name": "Static entry analytic account",
                "code": "ENTRY-ANALYTIC-001",
                "company_id": company_id,
                "type": "normal",
                "state": "open",
            },
        )
        analytic_journal_id = self.openerp.pool.get("account.analytic.journal").create(
            self.cursor,
            self.uid,
            {
                "name": "Entry Analytic Journal",
                "code": "EAJ",
                "type": "general",
            },
        )
        self.openerp.pool.get("account.journal").write(
            self.cursor,
            self.uid,
            [line.journal_id.id],
            {"analytic_journal_id": analytic_journal_id},
        )
        self.aml_obj.write(
            self.cursor, self.uid, [line_id], {"analytic_account_id": analytic_id}
        )
        only_moves_context = {"sync_profile": "only_moves"}
        self.sync_obj.update_odoo_id(
            self.cursor, self.uid, "account.account", line.account_id.id, 990,
            context=only_moves_context,
        )
        self.sync_obj.get_or_create_static_odoo_id(
            self.cursor, self.uid, "account.analytic.account", analytic_id, 991,
            context=only_moves_context,
        )

        default_obj = self.openerp.pool.get('account.analytic.default')
        with mock.patch.object(default_obj, 'account_get') as get_default, mock.patch.object(
            self.sync_obj, "get_partner_odoo_id_by_erp_id", return_value=992
        ), mock.patch.object(odoo_sync.requests, "get") as get_remote, mock.patch.object(
            odoo_sync.requests, "post"
        ) as post_remote, mock.patch.object(odoo_sync.requests, "patch") as patch_remote:
            values = self.sync_obj.get_model_vals_to_sync(
                self.cursor,
                self.uid,
                "account.move.line",
                line_id,
                context=only_moves_context,
            )

        self.assertEqual(values["analytic_account_id"], 991)
        self.assertEqual(values["pnt_erp_id"], line_id)
        self.assertFalse(get_default.called)
        self.assertFalse(get_remote.called)
        self.assertFalse(post_remote.called)
        self.assertFalse(patch_remote.called)

    def test_only_moves_omits_analytics_for_balance_sheet_accounts(self):
        line, analytic_id, defaults = self._prepare_move_line_analytic_default()
        context = {'sync_profile': 'only_moves'}
        self.sync_obj.get_or_create_static_odoo_id(
            self.cursor, self.uid, 'account.analytic.account', analytic_id, 991,
            context=context)
        journal_id = self.openerp.pool.get('account.analytic.journal').create(
            self.cursor, self.uid, {'name': 'Export analytics', 'code': 'EXP', 'type': 'general'})
        self.openerp.pool.get('account.journal').write(
            self.cursor, self.uid, [line.journal_id.id], {'analytic_journal_id': journal_id})
        with mock.patch.object(
                self.sync_obj, 'get_partner_odoo_id_by_erp_id', return_value=992
        ), mock.patch.object(defaults, 'account_get', wraps=defaults.account_get) as lookup:
            for code, expected in (('43.0', None), ('4715.0', None), ('600TEST', 991),
                                   ('700TEST', 991)):
                self.account_obj.write(self.cursor, self.uid, [line.account_id.id], {'code': code})
                lookup.reset_mock()
                values = self.sync_obj.get_model_vals_to_sync(
                    self.cursor, self.uid, 'account.move.line', line.id, context=context)
                if expected:
                    self.assertEqual(values['analytic_account_id'], expected)
                else:
                    self.assertNotIn('analytic_account_id', values)
                    lookup.assert_not_called()
                    self.aml_obj.write(
                        self.cursor, self.uid, [line.id], {'analytic_account_id': analytic_id})
                    values = self.sync_obj.get_model_vals_to_sync(
                        self.cursor, self.uid, 'account.move.line', line.id, context=context)
                    self.assertNotIn('analytic_account_id', values)
                    self.aml_obj.write(
                        self.cursor, self.uid, [line.id], {'analytic_account_id': False})

    def _prepare_move_line_analytic_default(self):
        line_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'account_move_line_001')[1]
        self.aml_obj.write(self.cursor, self.uid, [line_id], {
            'analytic_account_id': False, 'date': '2026-01-15',
        })
        line = self.aml_obj.browse(self.cursor, self.uid, line_id)
        company_id = self.openerp.pool.get('res.users').browse(
            self.cursor, self.uid, self.uid).company_id.id
        analytic_id = self.openerp.pool.get('account.analytic.account').create(
            self.cursor, self.uid, {
                'name': 'Default entry analytic account',
                'code': 'ENTRY-DEFAULT', 'company_id': company_id,
                'type': 'normal', 'state': 'open',
            })
        default_obj = self.openerp.pool.get('account.analytic.default')
        default_obj.create(self.cursor, self.uid, {
            'account_id': line.account_id.id, 'analytic_id': analytic_id,
            'date_start': line.date, 'date_stop': line.date,
        })
        self.sync_obj.update_odoo_id(
            self.cursor, self.uid, 'account.account', line.account_id.id, 990,
            context={'sync_profile': 'only_moves'})
        return line, analytic_id, default_obj

    def test_move_line_analytic_default_uses_static_mapping_and_accounting_date(self):
        self._assert_move_line_analytic_default_uses_static_mapping(
            {'sync_profile': 'only_moves'})

    def test_move_line_analytic_default_supports_manual_only_moves_alias(self):
        self._assert_move_line_analytic_default_uses_static_mapping(
            {'only_moves': True, 'only_moves_manual_load': True})

    def _assert_move_line_analytic_default_uses_static_mapping(self, context):
        line, analytic_id, default_obj = self._prepare_move_line_analytic_default()
        for profile, odoo_id in (('all_in', 1991), ('only_moves', 991)):
            self.sync_obj.get_or_create_static_odoo_id(
                self.cursor, self.uid, 'account.analytic.account', analytic_id,
                odoo_id, context={'sync_profile': profile})

        with mock.patch.object(
                default_obj, 'account_get', wraps=default_obj.account_get
        ) as get_default, mock.patch.object(
                self.sync_obj, 'get_partner_odoo_id_by_erp_id', return_value=992
        ), mock.patch.object(
                odoo_sync.requests.sessions.Session, 'request',
                side_effect=AssertionError('Unexpected HTTP request')
        ) as remote_request:
            values = self.sync_obj.get_model_vals_to_sync(
                self.cursor, self.uid, 'account.move.line', line.id, context=context)

        self.assertEqual(values['analytic_account_id'], 991)
        get_default.assert_called_once_with(
            self.cursor, self.uid, account_id=line.account_id.id,
            partner_id=line.partner_id.id, product_id=line.product_id.id,
            user_id=self.uid, date='2026-01-15', access_tariff_id=False, context=context)
        self.assertFalse(remote_request.called)
        self.assertFalse(self.aml_obj.read(
            self.cursor, self.uid, line.id, ['analytic_account_id'])['analytic_account_id'])

    def test_only_moves_selects_analytic_default_by_billed_access_tariff(self):
        line, generic_analytic_id, defaults = self._prepare_move_line_analytic_default()
        cr, uid = self.cursor, self.uid
        context = {'sync_profile': 'only_moves'}
        invoice_obj = self.openerp.pool.get('giscedata.facturacio.factura')
        invoice_id = self.imd_obj.get_object_reference(
            cr, uid, 'giscedata_facturacio', 'factura_0001')[1]
        invoice = invoice_obj.browse(cr, uid, invoice_id)
        analytic_obj = self.openerp.pool.get('account.analytic.account')
        self.sync_obj.get_or_create_static_odoo_id(
            cr, uid, 'account.analytic.account', generic_analytic_id, 991, context=context)
        tariffs = []
        for xml_id, code, remote_id in (
                ('tarifa_20TD', '010107', 992),
                ('tarifa_30TD', '010108', 993),
                ('tarifa_61TD', '010109', 994)):
            tariff_id = self.imd_obj.get_object_reference(
                cr, uid, 'giscedata_polissa', xml_id)[1]
            analytic_id = analytic_obj.copy(cr, uid, generic_analytic_id, {
                'name': code, 'code': code,
            })
            defaults.create(cr, uid, {
                'account_id': line.account_id.id, 'analytic_id': analytic_id,
                'access_tariff_id': tariff_id, 'date_start': line.date, 'date_stop': line.date,
            })
            self.sync_obj.get_or_create_static_odoo_id(
                cr, uid, 'account.analytic.account', analytic_id, remote_id, context=context)
            tariffs.append((tariff_id, remote_id))

        self.openerp.pool.get('account.invoice').write(
            cr, uid, [invoice.invoice_id.id], {'move_id': line.move_id.id})
        with mock.patch.object(self.sync_obj, 'get_partner_odoo_id_by_erp_id', return_value=995):
            # The original invoice tariff has no specific rule.
            for tariff_id, remote_id in [(invoice.tarifa_acces_id.id, 991)] + tariffs:
                invoice_obj.write(cr, uid, [invoice_id], {'tarifa_acces_id': tariff_id})
                values = self.sync_obj.get_model_vals_to_sync(
                    cr, uid, 'account.move.line', line.id, context=context)
                self.assertEqual(values['analytic_account_id'], remote_id)

        self.assertEqual(defaults.account_get(
            cr, uid, account_id=line.account_id.id, date=line.date
        ).analytic_id.id, generic_analytic_id)

    def test_move_line_analytic_default_requires_only_moves_mapping(self):
        line, analytic_id, _ = self._prepare_move_line_analytic_default()
        self.sync_obj.get_or_create_static_odoo_id(
            self.cursor, self.uid, 'account.analytic.account', analytic_id, 1991,
            context={'sync_profile': 'all_in'})
        with mock.patch.object(
                self.sync_obj, 'get_partner_odoo_id_by_erp_id', return_value=992
        ), mock.patch.object(
                odoo_sync.requests.sessions.Session, 'request',
                side_effect=AssertionError('Unexpected HTTP request')
        ) as remote_request:
            with self.assertRaises(odoo_sync.ForeingKeyNotAvailable):
                self.sync_obj.get_model_vals_to_sync(
                    self.cursor, self.uid, 'account.move.line', line.id,
                    context={'sync_profile': 'only_moves'})
        self.assertFalse(remote_request.called)

    def test_move_line_without_default_analytic_is_exported_without_analytics(self):
        self._assert_move_line_without_default_analytic(
            {'sync_profile': 'only_moves'})

    def test_move_line_without_default_analytic_supports_manual_only_moves_alias(self):
        self._assert_move_line_without_default_analytic(
            {'only_moves': True, 'only_moves_manual_load': True})

    def _assert_move_line_without_default_analytic(self, context):
        line, _, default_obj = self._prepare_move_line_analytic_default()
        empty_rule = mock.Mock(analytic_id=False)
        for default in (False, empty_rule):
            with mock.patch.object(
                    default_obj, 'account_get', return_value=default
            ) as get_default, mock.patch.object(
                    self.sync_obj, 'common_sync_model_create_update', return_value=(990, 1)
            ) as sync_fk, mock.patch.object(
                    self.sync_obj, 'get_partner_odoo_id_by_erp_id', return_value=992):
                values = self.sync_obj.get_model_vals_to_sync(
                    self.cursor, self.uid, 'account.move.line', line.id,
                    context=context)
            self.assertTrue(get_default.called)
            self.assertNotIn('analytic_account_id', values)
            self.assertNotIn('account.analytic.account', [
                call[0][2] for call in sync_fk.call_args_list])

    def test_move_line_analytic_default_is_not_used_for_all_in(self):
        line, _, default_obj = self._prepare_move_line_analytic_default()
        with mock.patch.object(default_obj, 'account_get') as get_default, mock.patch.object(
                self.sync_obj, 'common_sync_model_create_update', return_value=(990, 1)
        ), mock.patch.object(
                self.sync_obj, 'get_partner_odoo_id_by_erp_id', return_value=992):
            values = self.sync_obj.get_model_vals_to_sync(
                self.cursor, self.uid, 'account.move.line', line.id,
                context={'sync_profile': 'all_in'})
        self.assertNotIn('analytic_account_id', values)
        self.assertFalse(get_default.called)

    def test_move_analytic_defaults_match_only_present_products(self):
        self._assert_move_analytic_defaults_match_only_present_products(
            {'sync_profile': 'only_moves', 'only_moves_manual_load': True})

    def test_move_analytic_defaults_match_only_present_products_with_alias(self):
        self._assert_move_analytic_defaults_match_only_present_products(
            {'only_moves': True, 'only_moves_manual_load': True})

    def _assert_move_analytic_defaults_match_only_present_products(self, context):
        line, analytic_id, default_obj = self._prepare_move_line_analytic_default()
        # Match the real account-only rule: date bounds would boost its score
        # above the unrelated product rule and hide the regression.
        rule_ids = default_obj.search(self.cursor, self.uid, [
            ('account_id', '=', line.account_id.id),
            ('analytic_id', '=', analytic_id),
        ])
        default_obj.write(self.cursor, self.uid, rule_ids, {
            'date_start': False, 'date_stop': False, 'sequence': 0,
        })
        other_line_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'account_move_line_002')[1]
        self.aml_obj.write(self.cursor, self.uid, [line.id, other_line_id], {
            'analytic_account_id': False, 'product_id': False,
        })
        other_line = self.aml_obj.browse(self.cursor, self.uid, other_line_id)
        self.account_obj.write(
            self.cursor, self.uid, [other_line.account_id.id], {'code': '700TEST'})
        self.assertNotEqual(line.account_id.id, other_line.account_id.id)
        self.sync_obj.update_odoo_id(
            self.cursor, self.uid, 'account.account', other_line.account_id.id,
            993, context=context)
        product_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'product', 'product_product_0')[1]
        company_id = self.openerp.pool.get('res.users').browse(
            self.cursor, self.uid, self.uid).company_id.id
        product_analytic_id = self.openerp.pool.get('account.analytic.account').create(
            self.cursor, self.uid, {
                'name': 'Product entry analytic account', 'code': 'ENTRY-PRODUCT',
                'company_id': company_id, 'type': 'normal', 'state': 'open',
            })
        default_obj.create(self.cursor, self.uid, {
            'product_id': product_id, 'analytic_id': product_analytic_id,
            'sequence': 3,
        })
        for local_id, remote_id in ((analytic_id, 991), (product_analytic_id, 994)):
            self.sync_obj.get_or_create_static_odoo_id(
                self.cursor, self.uid, 'account.analytic.account',
                local_id, remote_id, context=context)

        for selected_product in (False, product_id):
            self.aml_obj.write(self.cursor, self.uid, [other_line_id], {
                'product_id': selected_product,
            })
            source_fields = ['account_id', 'product_id', 'analytic_account_id']
            source_before = self.aml_obj.read(
                self.cursor, self.uid, [line.id, other_line_id], source_fields)
            with mock.patch.object(
                    self.sync_obj, 'get_partner_odoo_id_by_erp_id', return_value=992
            ), mock.patch.object(
                    odoo_sync.requests.sessions.Session, 'request',
                    side_effect=AssertionError('Unexpected HTTP request')
            ) as remote_request:
                values = self.am_obj.get_related_values(
                    self.cursor, self.uid, line.move_id.id, context=context)

            exported = dict((item['account_id'], item) for item in values['lines'])
            self.assertEqual(len(values['lines']), 2)
            self.assertEqual(exported[990]['analytic_account_id'], 991)
            if selected_product:
                self.assertEqual(exported[993]['analytic_account_id'], 994)
            else:
                self.assertNotIn('analytic_account_id', exported[993])
            self.assertEqual(source_before, self.aml_obj.read(
                self.cursor, self.uid, [line.id, other_line_id], source_fields))
            self.assertFalse(remote_request.called)

    @mock.patch.object(odoo_sync.OdooSync, "common_sync_model_create_update")
    def test_synced_move_draft_reset_block_can_be_disabled(self, mock_sync):
        config = self.openerp.pool.get('res.config')
        config.set(self.cursor, self.uid, 'odoo_sync_block_synced_draft_reset', '1')
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_001"
        )[1]
        model_id = self.openerp.pool.get('ir.model').search(
            self.cursor, self.uid, [('model', '=', 'account.move')], limit=1
        )[0]
        self.am_obj.write(self.cursor, self.uid, [move_id], {'state': 'posted'})
        self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id,
            'res_id': move_id,
            'sync_state': 'synced',
        })

        with self.assertRaises(Exception) as error:
            self.am_obj.write(self.cursor, self.uid, [move_id], {'state': 'draft'})

        self.assertIn('synchronized journal entry', str(error.exception))
        self.assertEqual(
            self.am_obj.read(self.cursor, self.uid, move_id, ['state'])['state'],
            'posted',
        )

        config.set(self.cursor, self.uid, 'odoo_sync_block_synced_draft_reset', '0')
        self.am_obj.write(self.cursor, self.uid, [move_id], {'state': 'draft'})
        self.assertEqual(
            self.am_obj.read(self.cursor, self.uid, move_id, ['state'])['state'],
            'draft',
        )

    @mock.patch.object(odoo_sync.OdooSync, "common_sync_model_create_update")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    @mock.patch.object(odoo_sync.OdooSync, "get_model_vals_to_sync")
    @mock.patch('som_sync_openerp.models.odoo_sync.requests.post')
    def test_failed_retry_keeps_move_protected(
            self, mock_post, mock_vals, mock_enabled, mock_sync):
        self.openerp.pool.get('res.config').set(
            self.cursor, self.uid, 'odoo_sync_block_synced_draft_reset', '1')
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_001"
        )[1]
        self.am_obj.write(self.cursor, self.uid, [move_id], {'state': 'posted'})
        self.sync_obj.update_odoo_id(
            self.cursor, self.uid, 'account.move', move_id, 99,
            context={'sync_state': 'synced'})
        mock_enabled.return_value = (True, False, False)
        mock_vals.return_value = {'pnt_erp_id': move_id}
        mock_post.side_effect = requests.exceptions.ConnectionError('Odoo unavailable')

        self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'account.move', 'sync', move_id)

        mock_post.assert_called_once()
        sync_ids = self.sync_obj.search(self.cursor, self.uid, [
            ('model.model', '=', 'account.move'), ('res_id', '=', move_id),
        ])
        sync_record = self.sync_obj.read(
            self.cursor, self.uid, sync_ids[0], ['sync_state', 'odoo_id'])
        self.assertEqual(sync_record['sync_state'], 'error')
        self.assertEqual(sync_record['odoo_id'], 99)
        with self.assertRaises(osv.except_osv) as error:
            self.am_obj.write(self.cursor, self.uid, [move_id], {'state': 'draft'})
        self.assertIn('synchronized journal entry', str(error.exception))
        self.assertEqual(
            self.am_obj.read(self.cursor, self.uid, move_id, ['state'])['state'],
            'posted')

    @mock.patch.object(odoo_sync.OdooSync, "common_sync_model_create_update")
    def test_write_prevents_move_with_odoo_id_and_error_from_returning_to_draft(
            self, mock_sync):
        self.openerp.pool.get('res.config').set(
            self.cursor, self.uid, 'odoo_sync_block_synced_draft_reset', '1')
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_001"
        )[1]
        self.am_obj.write(self.cursor, self.uid, [move_id], {'state': 'posted'})
        self.sync_obj.update_odoo_id(
            self.cursor, self.uid, 'account.move', move_id, 99,
            context={'sync_state': 'error'})

        with self.assertRaises(osv.except_osv) as error:
            self.am_obj.write(self.cursor, self.uid, [move_id], {'state': 'draft'})
        self.assertIn('synchronized journal entry', str(error.exception))
        self.assertEqual(
            self.am_obj.read(self.cursor, self.uid, move_id, ['state'])['state'],
            'posted')

    @mock.patch.object(odoo_sync.OdooSync, "common_sync_model_create_update")
    def test_write_allows_move_without_odoo_id_after_failed_sync(self, mock_sync):
        self.openerp.pool.get('res.config').set(
            self.cursor, self.uid, 'odoo_sync_block_synced_draft_reset', '1')
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_001"
        )[1]
        self.am_obj.write(self.cursor, self.uid, [move_id], {'state': 'posted'})
        self.sync_obj.update_odoo_id(
            self.cursor, self.uid, 'account.move', move_id, False,
            context={'sync_state': 'error'})

        self.am_obj.write(self.cursor, self.uid, [move_id], {'state': 'draft'})

        self.assertEqual(
            self.am_obj.read(self.cursor, self.uid, move_id, ['state'])['state'],
            'draft')

    @mock.patch.object(odoo_sync.OdooSync, "common_sync_model_create_update")
    @mock.patch.object(odoo_sync.OdooSync, "get_partner_odoo_id_by_erp_id")
    def test__get_related_values(self, mock_partner_odoo_id, mock_syncronize_sync):
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_001"
        )[1]
        mock_syncronize_sync.return_value = (99, 1)
        mock_partner_odoo_id.return_value = False

        related_values = self.am_obj.get_related_values(
            self.cursor, self.uid, move_id
        )

        expected_values = {
            'lines': [
                {
                    'pnt_erp_id': self.imd_obj.get_object_reference(
                        self.cursor, self.uid, 'som_sync_openerp', 'account_move_line_002')[1],
                    'account_id': 99,
                    'credit': 1000.0,
                    'name': u'Product A',
                    'partner_id': 99,
                },
                {
                    'pnt_erp_id': self.imd_obj.get_object_reference(
                        self.cursor, self.uid, 'som_sync_openerp', 'account_move_line_001')[1],
                    'account_id': 99,
                    'debit': 1000.0,
                    'name': u'Product A',
                    'partner_id': 99,
                }
            ]

        }
        self.assertEqual(related_values, expected_values)

    @mock.patch.object(odoo_sync.OdooSync, "common_sync_model_create_update")
    @mock.patch.object(odoo_sync.OdooSync, "get_partner_odoo_id_by_erp_id")
    def test__get_related_values_prioritizes_ref_over_name(
            self, mock_partner_odoo_id, mock_syncronize_sync):
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_001"
        )[1]
        line_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_line_001"
        )[1]
        mock_syncronize_sync.return_value = (99, 1)
        mock_partner_odoo_id.return_value = False

        self.aml_obj.write(self.cursor, self.uid, [line_id], {'ref': 'REF-001'})

        related_values = self.am_obj.get_related_values(
            self.cursor, self.uid, move_id
        )

        self.assertIn('REF-001', [line['name'] for line in related_values['lines']])

    @mock.patch.object(odoo_sync.OdooSync, "common_sync_model_create_update")
    @mock.patch.object(odoo_sync.OdooSync, "get_partner_odoo_id_by_erp_id")
    def test_zero_amount_lines_are_skipped_in_both_profiles(
            self, mock_partner_odoo_id, mock_sync):
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'account_move_001')[1]
        move = self.am_obj.browse(self.cursor, self.uid, move_id)
        source = move.line_id[0]
        zero_id = self.aml_obj.create(self.cursor, self.uid, {
            'move_id': move_id, 'name': 'Zero amount',
            'account_id': source.account_id.id,
            'partner_id': source.partner_id.id,
            'journal_id': move.journal_id.id, 'period_id': move.period_id.id,
            'debit': 0, 'credit': 0,
        })
        nonzero_ids = [line.id for line in move.line_id if line.id != zero_id]
        # Small nonzero amounts must not be treated as zero.
        for line in move.line_id:
            if line.id != zero_id:
                self.aml_obj.write(self.cursor, self.uid, [line.id], {
                    'debit': 0.01 if line.debit else 0,
                    'credit': 0.01 if line.credit else 0,
                })
        mock_sync.return_value = (99, 1)
        mock_partner_odoo_id.return_value = False
        for profile in ('all_in', 'only_moves'):
            context = {'sync_profile': profile}
            with mock.patch.object(
                    self.sync_obj, 'get_model_vals_to_sync',
                    wraps=self.sync_obj.get_model_vals_to_sync) as prepare:
                result = self.am_obj.get_related_values(
                    self.cursor, self.uid, move_id, context=context)
            self.assertEqual(sorted(call[0][3] for call in prepare.call_args_list),
                             sorted(nonzero_ids))
            self.assertEqual(len(result['lines']), 2)
            self.assertEqual(sum(line.get('debit', 0) for line in result['lines']), 0.01)
            self.assertEqual(sum(line.get('credit', 0) for line in result['lines']), 0.01)
            self.assertTrue(all(('debit' in line) != ('credit' in line)
                                for line in result['lines']))

    def test_all_zero_lines_are_rejected_before_dependencies_in_both_profiles(self):
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'account_move_001')[1]
        move = self.am_obj.browse(self.cursor, self.uid, move_id)
        self.aml_obj.write(self.cursor, self.uid, [line.id for line in move.line_id], {
            'debit': 0, 'credit': 0,
        })
        for profile in ('all_in', 'only_moves'):
            with mock.patch.object(self.sync_obj, 'get_model_vals_to_sync') as prepare:
                with self.assertRaisesRegexp(ValueError, 'no nonzero journal lines'):
                    self.am_obj.get_related_values(
                        self.cursor, self.uid, move_id,
                        context={'sync_profile': profile})
            prepare.assert_not_called()

    def test__journal_is_syncrozable_True(self):
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_001"
        )[1]

        is_syncrozable = self.am_obj._journal_is_syncrozable(
            self.cursor, self.uid, move_id
        )

        self.assertTrue(is_syncrozable)

    def test__journal_is_syncrozable_False(self):
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_002"
        )[1]

        is_syncrozable = self.am_obj._journal_is_syncrozable(
            self.cursor, self.uid, move_id
        )

        self.assertFalse(is_syncrozable)

    def test__check_special_restrictions_returns_false_when_move_has_blocked_account_prefix(self):
        blocked_line = mock.Mock()
        blocked_line.account_id = mock.Mock(code='572000TEST')
        move = mock.Mock()
        move.journal_id = mock.Mock(som_sync_odoo_account_moves=True)
        move.line_id = [blocked_line]

        with mock.patch.object(self.am_obj, 'browse', return_value=move):
            is_syncrozable = self.am_obj.check_special_restrictions(
                self.cursor, self.uid, 1
            )

        self.assertFalse(is_syncrozable)

    def test__check_special_restrictions_true_when_journal_syncable_and_no_blocked_prefix(self):
        allowed_line = mock.Mock()
        allowed_line.account_id = mock.Mock(code='430000TEST')
        move = mock.Mock()
        move.journal_id = mock.Mock(som_sync_odoo_account_moves=True)
        move.line_id = [allowed_line]

        with mock.patch.object(self.am_obj, 'browse', return_value=move):
            is_syncrozable = self.am_obj.check_special_restrictions(
                self.cursor, self.uid, 1
            )

        self.assertTrue(is_syncrozable)

    @mock.patch.object(odoo_sync.OdooSync, "syncronize")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__post_triggers_sync(
            self, mock_sync_model_enabled_amplified, mock_syncronize):
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_001"
        )[1]
        mock_sync_model_enabled_amplified.return_value = (True, True, True)

        self.am_obj.post(self.cursor, self.uid, [move_id])

        mock_syncronize.assert_called_once_with(
            self.cursor, self.uid, 'account.move', 'create', move_id, context={}
        )

    @mock.patch.object(odoo_sync.OdooSync, "syncronize")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__post_does_not_sync_when_journal_is_not_enabled(
            self, mock_sync_model_enabled_amplified, mock_syncronize):
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_002"
        )[1]
        mock_sync_model_enabled_amplified.return_value = (True, True, True)

        self.am_obj.post(self.cursor, self.uid, [move_id])

        mock_syncronize.assert_not_called()

    @mock.patch.object(odoo_sync.OdooSync, "common_sync_model_create_update")
    def test__post_does_not_sync_invoice_move(self, mock_sync_create_update):
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_001"
        )[1]

        self.am_obj.post(self.cursor, self.uid, [move_id], context={'invoice': True})

        mock_sync_create_update.assert_not_called()

    @mock.patch.object(odoo_sync.OdooSync, "syncronize")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__write_triggers_async(self, mock_sync_model_enabled_amplified, mock_syncronize_sync):
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_001"
        )[1]
        mock_sync_model_enabled_amplified.return_value = (True, True, True)

        # Perform write operation
        self.am_obj.write(
            self.cursor,
            self.uid,
            [move_id],
            {'state': 'posted'},
        )

        mock_syncronize_sync.assert_called_once()

    @mock.patch.object(odoo_sync.OdooSync, "syncronize_sync")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__write_no_triggers_async_journal_disabled_sync(
            self, mock_sync_model_enabled_amplified, mock_syncronize_sync):
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_002"
        )[1]
        mock_sync_model_enabled_amplified.return_value = (True, True, True)

        # Perform write operation
        self.am_obj.write(
            self.cursor,
            self.uid,
            [move_id],
            {'state': 'posted'},
        )

        mock_syncronize_sync.assert_not_called()

    @mock.patch.object(odoo_sync.OdooSync, "syncronize_sync")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__write__autosync_not_enabled_no_trigger(
            self, mock_sync_model_enabled_amplified, mock_syncronize_sync):
        move_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_move_001"
        )[1]
        mock_sync_model_enabled_amplified.return_value = (True, False, False)

        # Perform write operation on a field that does not trigger sync
        self.am_obj.write(
            self.cursor,
            self.uid,
            [move_id],
            {'state': 'posted'},
        )

        # Assert that the sync method was not called
        mock_syncronize_sync.assert_not_called()
        mock_syncronize_sync.assert_not_called()
