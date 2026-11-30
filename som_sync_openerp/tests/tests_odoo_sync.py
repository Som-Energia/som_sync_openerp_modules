# -*- coding: utf-8 -*-
from __future__ import absolute_import
import mock
import time

import netsvc
from destral import testing
from osv import osv
from ..models import odoo_sync, payment_order
from som_sync_openerp.models.odoo_exceptions import (
    CreationNotSupportedException, ERPObjectNotExistsException, ForeingKeyNotAvailable
)


class TestOdooSync(testing.OOTestCaseWithCursor):

    def setUp(self):
        self.sync_obj = self.openerp.pool.get("odoo.sync")
        self.imd_obj = self.openerp.pool.get("ir.model.data")
        self.ai_obj = self.openerp.pool.get("account.invoice")
        self.aa_obj = self.openerp.pool.get("account.account")
        self.wf_service = netsvc.LocalService("workflow")
        self.maxDiff = None
        super(TestOdooSync, self).setUp()

    def test_create_odoo_record__notSupported(self):
        with self.assertRaises(CreationNotSupportedException):
            self.sync_obj.create_odoo_record(self.cursor, self.uid, 'res.municipi', {})

    def test_dry_run_common_entrypoints_do_not_schedule_sync(self):
        context = {'is_dry_run': True}
        with mock.patch.object(odoo_sync.OdooSync, 'syncronize') as syncronize, \
                mock.patch.object(odoo_sync.OdooSync, 'syncronize_sync') as syncronize_sync, \
                mock.patch.object(odoo_sync.OdooSync, 'patch_odoo_record') as patch_record, \
                mock.patch.object(
                    odoo_sync.OdooSync, 'patch_odoo_record_sync'
        ) as patch_record_sync:
            sync_result = self.sync_obj.common_sync_model_create_update(
                self.cursor, self.uid, 'res.partner', 'write', 1, context=context
            )
            patch_result = self.sync_obj.common_patch_odoo_record(
                self.cursor, self.uid, 'res.partner', 1, {'name': 'Dry'}, context=context
            )

            self.assertEqual(sync_result, (None, None))
            self.assertEqual(patch_result, (None, None))
            syncronize.assert_not_called()
            syncronize_sync.assert_not_called()
            patch_record.assert_not_called()
            patch_record_sync.assert_not_called()

    @mock.patch.object(payment_order.PaymentOrder, 'update_pending_state_sync')
    @mock.patch.object(odoo_sync.OdooSync, 'patch_odoo_record_sync')
    @mock.patch.object(odoo_sync.OdooSync, 'syncronize_sync')
    @mock.patch('oorq.decorators.setup_redis_connection')
    def test_dry_run_decorated_jobs_are_not_enqueued(
            self, setup_redis, syncronize_sync, patch_record_sync,
            payment_update_sync):
        context = {'is_dry_run': True}
        payment_order_obj = self.openerp.pool.get('payment.order')

        results = [
            self.sync_obj.syncronize(
                self.cursor, self.uid, 'res.partner', 'write', 1, context=context
            ),
            self.sync_obj.patch_odoo_record(
                self.cursor, self.uid, 'res.partner', 1, {}, context=context
            ),
            payment_order_obj.update_pending_state(
                self.cursor, self.uid, 1, context=context
            ),
        ]

        self.assertEqual(results, [False, False, False])
        setup_redis.assert_not_called()
        syncronize_sync.assert_not_called()
        patch_record_sync.assert_not_called()
        payment_update_sync.assert_not_called()

    @mock.patch('som_sync_openerp.models.odoo_sync.requests.get')
    def test_dry_run_polling_entrypoint_does_not_call_odoo(self, requests_get):
        context = {'is_dry_run': True}

        self.sync_obj.poll_payment_order_status_sync(
            self.cursor, self.uid, 'payment.order', 1, context=context
        )

        requests_get.assert_not_called()

    @mock.patch.object(odoo_sync.OdooSync, 'poll_payment_order_status_sync')
    def test_dry_run_sync_pending_entrypoints_do_not_poll(self, poll_status):
        context = {'is_dry_run': True}
        payment_order_obj = self.openerp.pool.get('payment.order')

        result = payment_order_obj.update_pending_state_sync(
            self.cursor, self.uid, 1, context=context
        )

        self.assertFalse(result)
        poll_status.assert_not_called()

    @mock.patch.object(odoo_sync.OdooSync, 'update_odoo_id')
    def test_dry_run_sync_entrypoints_do_not_update_local_sync(self, update_odoo_id):
        context = {'is_dry_run': True}

        self.assertEqual(
            self.sync_obj.syncronize_sync(
                self.cursor, self.uid, 'res.partner', 'write', 1, context=context
            ),
            (False, False),
        )
        self.assertEqual(
            self.sync_obj.patch_odoo_record_sync(
                self.cursor, self.uid, 'res.partner', 1, {}, context=context
            ),
            (False, False),
        )

        update_odoo_id.assert_not_called()

    def test_norma57_file_line_posts_bank_statement_lines(self):
        self.assertEqual(
            odoo_sync.MAPPING_MODELS_POST['norma57.file.line'],
            'bank_statement_lines')

    @mock.patch('som_sync_openerp.models.odoo_sync.requests.post')
    @mock.patch.object(odoo_sync.OdooSync, '_get_conn_params')
    def test_create_odoo_record_accepts_idempotent_success(
            self, mock_get_conn_params, mock_post):
        mock_get_conn_params.return_value = ('http://odoo.test/api/v1/', 'key')
        for status_code in (200, 201):
            response = mock.Mock()
            response.status_code = status_code
            response.text = '{"success": true}'
            response.json.return_value = {
                'success': True,
                'data': {'odoo_id': 42},
            }
            mock_post.return_value = response

            result = self.sync_obj.create_odoo_record(
                self.cursor, self.uid, 'norma57.file.line', {
                    'pnt_erp_id': 81,
                })

            self.assertEqual(
                result, (42, response.text,
                         'http://odoo.test/api/v1/bank_statement_lines'))
            mock_post.assert_called_with(
                'http://odoo.test/api/v1/bank_statement_lines',
                json={'pnt_erp_id': 81},
                headers={
                    'X-API-Key': 'key',
                    'Content-Type': 'application/json',
                    'Accept': 'application/json',
                },
                timeout=30)

    def test_mapping_models_entities_separates_partner_addresses(self):
        self.assertEqual(odoo_sync.MAPPING_MODELS_ENTITIES['res.partner'], 'partner')
        self.assertEqual(
            odoo_sync.MAPPING_MODELS_ENTITIES['res.partner.address'], 'partner')
        self.assertEqual(
            odoo_sync.MAPPING_MODELS_GET_ENTITIES['res.partner.address'],
            'partner_address')

    @mock.patch('som_sync_openerp.models.odoo_sync.requests.get')
    @mock.patch.object(odoo_sync.OdooSync, '_get_conn_params')
    def test_get_odoo_id_by_erp_id_from_odoo_uses_partner_address_entity(
            self, mock_get_conn_params, mock_requests_get):
        mock_get_conn_params.return_value = ('http://odoo.test/api/', 'key')
        mock_requests_get.return_value.status_code = 200
        mock_requests_get.return_value.json.return_value = {
            'success': True,
            'data': {'odoo_id': 42},
        }

        result = self.sync_obj.get_odoo_id_by_erp_id_from_odoo(
            self.cursor, self.uid, 'res.partner.address', 123)

        self.assertEqual(result, 42)
        mock_requests_get.assert_called_once_with(
            'http://odoo.test/api/entities/partner_address/123',
            headers={
                'X-API-Key': 'key',
                'Accept': 'application/json',
            })

    def test_check_erp_record_exist__True(self):
        partner_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_asus'
        )[1]

        res = self.sync_obj.check_erp_record_exist(self.cursor, self.uid, 'res.partner', partner_id)

        self.assertEqual(res, True)

    @mock.patch('som_sync_openerp.models.odoo_sync.sleep', return_value=None)
    def test_check_erp_record_exist__Exception(self, mock_sleep):
        with self.assertRaises(ERPObjectNotExistsException):
            self.sync_obj.check_erp_record_exist(self.cursor, self.uid, 'res.partner', 123456)
        mock_sleep.assert_called()

    def test___create_sync_record__ok(self):
        partner_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_thymbra'
        )[1]
        context = {
            'sync_state': 'synced',
            'update_odoo_created_sync': True,
        }

        sync_id = self.sync_obj._create_sync_record(
            self.cursor, self.uid, 'res.partner', partner_id, 5001, '2024-06-10 12:00:00', context
        )

        sync_record = self.sync_obj.browse(self.cursor, self.uid, sync_id)
        self.assertEqual(sync_record.model.model, 'res.partner')
        self.assertEqual(sync_record.res_id, partner_id)
        self.assertEqual(sync_record.odoo_id, 5001)
        self.assertEqual(sync_record.sync_state, 'synced')

    def test___create_sync_record__error(self):
        partner_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_thymbra'
        )[1]
        context = {
            'sync_state': 'error',
            'odoo_last_update_result': '{"message": "err", "error_code": "INTERNAL_SERVER_ERROR"}',
            'update_last_sync': True,
        }

        sync_id = self.sync_obj._create_sync_record(
            self.cursor, self.uid, 'res.partner', partner_id, 0, '2024-06-10 12:00:00', context
        )

        sync_record = self.sync_obj.browse(self.cursor, self.uid, sync_id)
        self.assertEqual(sync_record.model.model, 'res.partner')
        self.assertEqual(sync_record.res_id, partner_id)
        self.assertEqual(sync_record.odoo_id, 0)
        self.assertEqual(sync_record.sync_state, 'error')

    def test__build_update_vals__syncPartnerAlreadySyncred__ok(self):
        sync_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'odoo_partner_already_syncred'
        )[1]
        context = {
            'sync_state': 'synced',
            'update_last_sync': True,
        }

        vals, update = self.sync_obj._build_update_vals(
            self.cursor, self.uid, sync_id, 1001, '2024-06-10 12:00:00', context
        )

        expected_vals = {
            'odoo_id': 1001,
            'odoo_last_sync_at': '2024-06-10 12:00:00',
            'sync_state': 'synced'
        }
        self.assertEqual(vals, expected_vals)
        self.assertEqual(update, True)

    def test__build_update_vals__syncPartnerAlreadySyncred__okFK(self):
        sync_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'odoo_partner_already_syncred'
        )[1]
        self.sync_obj.write(self.cursor, self.uid, sync_id, {'odoo_id': 1001})
        context = {
            'from_fk_sync': True,
        }

        vals, update = self.sync_obj._build_update_vals(
            self.cursor, self.uid, sync_id, 1001, '2024-06-10 12:00:00', context
        )

        expected_vals = {
            'odoo_id': 1001,
        }
        self.assertEqual(vals, expected_vals)
        self.assertEqual(update, False)

    def test__build_update_vals__syncPartnerAlreadySyncred__withError(self):
        sync_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'odoo_partner_already_syncred'
        )[1]
        context = {
            'sync_state': 'error',
            'odoo_last_update_result': '{"message": "err", "error_code": "INTERNAL_SERVER_ERROR"}',
            'update_last_sync': True,
        }

        vals, update = self.sync_obj._build_update_vals(
            self.cursor, self.uid, sync_id, 1001, '2024-06-10 12:00:00', context
        )

        expected_vals = {
            'odoo_id': 1001,
            'odoo_last_sync_at': '2024-06-10 12:00:00',
            'odoo_last_update_result': '{"message": "err", "error_code": "INTERNAL_SERVER_ERROR"}',
            'sync_state': 'error'
        }
        self.assertEqual(vals, expected_vals)
        self.assertEqual(update, True)

    def test__update_odoo_id__error_preserves_existing_odoo_id(self):
        sync_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'odoo_partner_already_syncred'
        )[1]
        self.sync_obj.write(self.cursor, self.uid, sync_id, {'odoo_id': 1001})
        sync_record = self.sync_obj.browse(self.cursor, self.uid, sync_id)

        self.sync_obj.update_odoo_id(
            self.cursor, self.uid, sync_record.model.model, sync_record.res_id,
            False, context={
                'sync_state': 'error',
                'odoo_last_update_result': 'Request failed',
                'update_last_sync': True,
            })

        sync_record = self.sync_obj.browse(self.cursor, self.uid, sync_id)
        self.assertEqual(sync_record.odoo_id, 1001)
        self.assertEqual(sync_record.sync_state, 'error')

    def test__build_update_vals__syncCountryStateError_withOk(self):
        sync_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'odoo_country_state_error'
        )[1]
        context = {
            'sync_state': 'synced',
            'update_last_sync': True,
        }

        vals, update = self.sync_obj._build_update_vals(
            self.cursor, self.uid, sync_id, 1001, '2024-06-10 12:00:00', context
        )

        expected_vals = {
            'odoo_id': 1001,
            'odoo_last_sync_at': '2024-06-10 12:00:00',
            'sync_state': 'synced'
        }
        self.assertEqual(vals, expected_vals)
        self.assertEqual(update, True)

    def test__get_or_create_static_odoo_id__create(self):
        afp_obj = self.openerp.pool.get("account.fiscal.position")
        afp_id = afp_obj.create(self.cursor, self.uid, {'name': 'Test Static AFP'}, context={})

        param_odoo_id = 123
        odoo_id = self.sync_obj.get_or_create_static_odoo_id(
            self.cursor, self.uid, 'account.fiscal.position', afp_id, param_odoo_id, context={}
        )
        self.assertEqual(odoo_id, param_odoo_id)
        odoo_id = self.sync_obj.get_or_create_static_odoo_id(
            self.cursor, self.uid, 'account.fiscal.position', afp_id, False, context={}
        )
        self.assertEqual(odoo_id, param_odoo_id)

        os_ids = self.sync_obj.search(self.cursor, self.uid, [
            ('model.model', '=', 'account.fiscal.position'),
            ('res_id', '=', afp_id),
        ])
        self.assertEqual(len(os_ids), 1)
        os_record = self.sync_obj.browse(self.cursor, self.uid, os_ids[0])
        self.assertEqual(os_record.odoo_id, param_odoo_id)

    def test_analytic_accounts_are_registered_as_static_models(self):
        self.assertIn('account.analytic.account', odoo_sync.STATIC_MODELS)
        self.assertTrue(self.sync_obj.sync_model_enabled_amplified(
            self.cursor, self.uid, 'account.analytic.account')[0])

    def test_analytic_account_static_sync_uses_saved_mapping_only(self):
        analytic_obj = self.openerp.pool.get('account.analytic.account')
        account_id = analytic_obj.create(self.cursor, self.uid, {
            'name': 'Static analytic account',
            'code': '010101',
            'company_id': self.openerp.pool.get('res.users').browse(
                self.cursor, self.uid, self.uid).company_id.id,
            'type': 'normal',
            'state': 'open',
        })
        with mock.patch.object(
                odoo_sync.OdooSync, 'get_or_create_static_odoo_id',
                return_value=777) as get_static_mapping, \
                mock.patch.object(
                    odoo_sync.OdooSync, 'create_odoo_record') as create_remote, \
                mock.patch.object(odoo_sync.requests, 'get') as get_remote, \
                mock.patch.object(odoo_sync.requests, 'post') as post_remote, \
                mock.patch.object(odoo_sync.requests, 'patch') as patch_remote:
            result = self.sync_obj.syncronize_sync(
                self.cursor, self.uid, 'account.analytic.account', 'sync',
                account_id, context={'is_static': True, 'odoo_id': 777})

        self.assertEqual(result, (777, account_id))
        get_static_mapping.assert_called_once()
        self.assertFalse(create_remote.called)
        self.assertFalse(get_remote.called)
        self.assertFalse(post_remote.called)
        self.assertFalse(patch_remote.called)

    def test__get_or_create_static_odoo_id__existing_update(self):
        afp_obj = self.openerp.pool.get("account.fiscal.position")
        afp_id = afp_obj.create(self.cursor, self.uid, {'name': 'Test Static AFP'}, context={})

        param_odoo_id = 123
        odoo_id = self.sync_obj.get_or_create_static_odoo_id(
            self.cursor, self.uid, 'account.fiscal.position', afp_id, param_odoo_id, context={}
        )
        self.assertEqual(odoo_id, param_odoo_id)

        os_ids_1 = self.sync_obj.search(self.cursor, self.uid, [
            ('model.model', '=', 'account.fiscal.position'),
            ('res_id', '=', afp_id),
        ])
        self.assertEqual(len(os_ids_1), 1)

        param_odoo_id2 = 456
        odoo_id = self.sync_obj.get_or_create_static_odoo_id(
            self.cursor, self.uid, 'account.fiscal.position', afp_id, param_odoo_id2, context={}
        )

        os_ids_2 = self.sync_obj.search(self.cursor, self.uid, [
            ('model.model', '=', 'account.fiscal.position'),
            ('res_id', '=', afp_id),
        ])
        self.assertEqual(len(os_ids_2), 1)
        self.assertEqual(os_ids_1[0], os_ids_2[0])
        self.assertEqual(odoo_id, param_odoo_id2)

    def test__get_or_create_static_odoo_id__just_get(self):
        afp_obj = self.openerp.pool.get("account.fiscal.position")
        afp_id = afp_obj.create(self.cursor, self.uid, {'name': 'Test Static AFP'}, context={})

        param_odoo_id = 123
        odoo_id = self.sync_obj.get_or_create_static_odoo_id(
            self.cursor, self.uid, 'account.fiscal.position', afp_id, param_odoo_id, context={}
        )
        self.assertEqual(odoo_id, param_odoo_id)

    def test__get_or_create_static_odoo_id__enforces_static_state(self):
        afp_obj = self.openerp.pool.get("account.fiscal.position")
        afp_id = afp_obj.create(
            self.cursor, self.uid, {'name': 'Test Static AFP'}, context={})
        self.sync_obj.get_or_create_static_odoo_id(
            self.cursor, self.uid, 'account.fiscal.position', afp_id, 123,
            context={})
        sync_ids = self.sync_obj.search(self.cursor, self.uid, [
            ('model.model', '=', 'account.fiscal.position'),
            ('res_id', '=', afp_id),
        ])
        self.sync_obj.write(
            self.cursor, self.uid, sync_ids, {'sync_state': 'draft'})

        self.assertEqual(
            self.sync_obj.get_or_create_static_odoo_id(
                self.cursor, self.uid, 'account.fiscal.position', afp_id, 123,
                context={}),
            123)
        self.assertEqual(
            self.sync_obj.read(
                self.cursor, self.uid, sync_ids[0], ['sync_state'])['sync_state'],
            'static')

    def test__get_analytic_account_odoo_id__uses_exact_identity_endpoint(self):
        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = {
            'success': True,
            'data': {
                'odoo_id': 801,
                'reference': '010101',
                'company_id': 42,
                'plan_id': 12,
                'company_name': 'Som Energia SCCL Assentaments',
                'plan_name': 'Project',
            },
        }
        with mock.patch.object(
                odoo_sync.OdooSync, '_get_conn_params',
                return_value=('https://odoo.test/api/v1/', 'api-key')), \
                mock.patch.object(odoo_sync.requests, 'get', return_value=response) as get:
            result = self.sync_obj.get_analytic_account_odoo_id(
                self.cursor, self.uid, '010101', 42, 12,
                'Som Energia SCCL Assentaments', 'Project')

        self.assertEqual(result, 801)
        get.assert_called_once_with(
            'https://odoo.test/api/v1/analytic_accounts',
            params={
                'reference': '010101',
                'company_id': 42,
                'plan_id': 12,
            },
            headers={'X-API-Key': 'api-key', 'Accept': 'application/json'},
            timeout=30,
        )

    def test__get_analytic_account_odoo_id__raises_on_ambiguous_identity(self):
        response = mock.Mock()
        response.status_code = 409
        response.json.return_value = {
            'success': False,
            'error_code': 'AMBIGUOUS_RECORD',
            'message': 'Multiple records match the provided identity',
        }
        with mock.patch.object(
                odoo_sync.OdooSync, '_get_conn_params',
                return_value=('https://odoo.test/api/v1/', 'api-key')), \
                mock.patch.object(odoo_sync.requests, 'get', return_value=response):
            with self.assertRaises(osv.except_osv):
                self.sync_obj.get_analytic_account_odoo_id(
                    self.cursor, self.uid, '010101', 42, 12,
                    'Som Energia SCCL Assentaments', 'Project')

    def test__sync_model_enabled_amplified__setting_ok(self):
        sync_model_config_obj = self.openerp.pool.get('odoo.sync.model.config')
        config_ids = sync_model_config_obj.search(self.cursor, self.uid, [])

        self.assertTrue(config_ids)

        for cfg in sync_model_config_obj.browse(self.cursor, self.uid, config_ids):
            self.assertTrue(cfg.model_id)
            self.assertIsInstance(cfg.auto_sync, bool)
            self.assertIsInstance(cfg.async_enabled, bool)

    def test__sync_model_enabled_amplified__enabled_async_disabled_auto(self):
        sync_model_config_obj = self.openerp.pool.get('odoo.sync.model.config')
        config_ids = sync_model_config_obj.search(self.cursor, self.uid, [])
        sync_model_config_obj.write(
            self.cursor, self.uid, config_ids,
            {
                'auto_sync': False,
                'async_enabled': True,
            }
        )

        for model in [
            'account.account',
            'res.country.state',
            'res.country',
            'res.municipi',
            'res.partner',
            'res.partner.address',
            'res.partner.bank'
        ]:
            res = self.sync_obj.sync_model_enabled_amplified(
                self.cursor, self.uid, model
            )
            self.assertEqual(res, (True, False, True))

    def test__sync_model_enabled_amplified__all_enabled(self):
        sync_model_config_obj = self.openerp.pool.get('odoo.sync.model.config')
        config_ids = sync_model_config_obj.search(self.cursor, self.uid, [])
        sync_model_config_obj.write(
            self.cursor, self.uid, config_ids,
            {
                'auto_sync': True,
                'async_enabled': True,
            }
        )

        for model in [
            'account.account',
            'res.country.state',
            'res.country',
            'res.municipi',
            'res.partner',
            'res.partner.address',
            'res.partner.bank'
        ]:
            res = self.sync_obj.sync_model_enabled_amplified(
                self.cursor, self.uid, model
            )

            self.assertEqual(res, (True, True, True))

    def test___clean_context_update_data(self):
        context = {
            'sync_state': 'synced',
            'odoo_last_sync_at': '2024-06-10 12:00:00',
            'odoo_last_update_result': '{"message": "ok", "error_code": "NONE"}',
            'update_last_sync': True,
            'update_odoo_created_sync': True,
            'from_fk_sync': True,
        }

        cleaned_context = self.sync_obj._clean_context_update_data(self.cursor, self.uid, context)

        expected_context = {
            'odoo_last_sync_at': '2024-06-10 12:00:00',
            'from_fk_sync': True,
        }
        self.assertEqual(cleaned_context, expected_context)

    @mock.patch.object(odoo_sync.OdooSync, "common_sync_model_create_update")
    def test__get_model_vals_to_sync__partner(self, mock_common_sync_model_create_update):
        mock_common_sync_model_create_update.return_value = (2, 2)
        partner_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_asus'
        )[1]

        vals = self.sync_obj.get_model_vals_to_sync(
            self.cursor, self.uid, 'res.partner', partner_id
        )

        account_41_id = self.aa_obj.search(self.cursor, self.uid, [('code', 'like', '4100%0')])[0]
        account_43_id = self.aa_obj.search(self.cursor, self.uid, [('code', 'like', '4300%0')])[0]
        self.assertEqual(self.sync_obj.common_sync_model_create_update.call_count, 2)
        self.sync_obj.common_sync_model_create_update.assert_has_calls([
            mock.call(mock.ANY, self.uid, 'account.account', 'sync',
                      account_43_id, {'from_fk_sync': True}),
            mock.call(mock.ANY, self.uid, 'account.account', 'sync',
                      account_41_id, {'from_fk_sync': True}),
        ])
        expected_vals = {
            'is_company': True,
            'is_customer': True,
            'is_supplier': True,
            'lang': 'es_ES',
            'name': u'ASUStek',
            'pnt_erp_id': mock.ANY,
            'property_account_payable_id': 2,
            'property_account_position_id': None,
            'property_account_receivable_id': 2,
            'property_inbound_payment_method_line_id': None,
            'property_payment_term_id': None,
            'type': 'contact',
            'vat': u'S2903826B'
        }
        self.assertEqual(vals, expected_vals)

    def test__get_model_vals_to_patch__partner_uses_write_delta(self):
        partner_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_asus'
        )[1]

        vals = self.sync_obj.get_model_vals_to_patch(
            self.cursor, self.uid, 'res.partner', partner_id,
            {'name': u'Updated ASUStek'}
        )

        self.assertEqual(vals, {'name': u'Updated ASUStek'})

    @mock.patch.object(odoo_sync.OdooSync, "common_sync_model_create_update")
    def test__get_model_vals_to_patch__resolves_foreign_keys(
            self, mock_common_sync_model_create_update):
        partner_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_asus'
        )[1]
        account_id = self.aa_obj.search(
            self.cursor, self.uid, [('code', 'like', '4300%0')])[0]
        mock_common_sync_model_create_update.return_value = (123, account_id)

        vals = self.sync_obj.get_model_vals_to_patch(
            self.cursor, self.uid, 'res.partner', partner_id,
            {'property_account_receivable': account_id}
        )

        self.assertEqual(vals, {'property_account_receivable_id': 123})
        mock_common_sync_model_create_update.assert_called_once_with(
            self.cursor, self.uid, 'account.account', 'sync', account_id,
            {'from_fk_sync': True})

    def test__get_model_vals_to_patch__includes_related_values(self):
        partner_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_asus'
        )[1]
        rp_obj = self.openerp.pool.get('res.partner')
        original_get_related_values = rp_obj.get_related_values
        rp_obj.get_related_values = mock.MagicMock(
            return_value={'property_outbound_payment_method_line_id': 123})
        self.addCleanup(
            lambda: setattr(
                rp_obj, 'get_related_values', original_get_related_values))

        vals = self.sync_obj.get_model_vals_to_patch(
            self.cursor, self.uid, 'res.partner', partner_id,
            {'payment_type_supplier': 1}
        )

        self.assertEqual(
            vals, {'property_outbound_payment_method_line_id': 123})

    def test__get_model_vals_to_patch__clears_outbound_payment_method(self):
        partner_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_asus'
        )[1]

        vals = self.sync_obj.get_model_vals_to_patch(
            self.cursor, self.uid, 'res.partner', partner_id,
            {'payment_type_supplier': False}
        )

        self.assertEqual(
            vals, {'property_outbound_payment_method_line_id': None})

    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "get_odoo_id_by_erp_id")
    @mock.patch.object(odoo_sync.OdooSync, "get_odoo_id_by_erp_id_from_odoo")
    @mock.patch.object(odoo_sync.OdooSync, "common_sync_model_create_update")
    def test__get_model_vals_to_sync__partner_address(
            self, mock_common_sync_model_create_update, mock_partner_odoo_id,
            mock_local_partner_odoo_id, mock_update_odoo_id):
        mock_common_sync_model_create_update.return_value = (3, 3)
        mock_local_partner_odoo_id.return_value = False
        mock_partner_odoo_id.return_value = (3, True)
        address_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_address_8'
        )[1]
        address = self.openerp.pool.get('res.partner.address').browse(
            self.cursor, self.uid, address_id
        )

        vals = self.sync_obj.get_model_vals_to_sync(
            self.cursor, self.uid, 'res.partner.address', address_id
        )

        self.assertEqual(self.sync_obj.common_sync_model_create_update.call_count, 0)
        mock_partner_odoo_id.assert_called_once_with(
            mock.ANY, self.uid, 'res.partner', 3, return_status=True,
            context={'from_fk_sync': True})
        mock_update_odoo_id.assert_called_once_with(
            mock.ANY, self.uid, 'res.partner', 3, 3,
            context={'sync_state': 'synced', 'update_last_sync': True, 'from_fk_sync': True})
        expected_vals = {
            'city': u'Wavre',
            'email': '',
            'is_company': False,
            'is_customer': True,
            'is_supplier': False,
            'lang': 'es_ES',
            'name': u'Sylvie Lelitre',
            'parent_id': 3,
            'phone': address.phone,
            'pnt_erp_id': 10,
            'state_id': None,
            'street': u'69 rue de Chimay',
            'type': 'invoice',
            'zip': u'5478'
        }
        self.assertEqual(vals, expected_vals)

    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "get_odoo_id_by_erp_id")
    @mock.patch.object(odoo_sync.OdooSync, "get_odoo_id_by_erp_id_from_odoo")
    @mock.patch.object(odoo_sync.OdooSync, "get_erp_id_by_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "common_sync_model_create_update")
    def test__get_model_vals_to_sync__invoice(
            self, mock_syncronize_sync, mock_erp_id, mock_partner_odoo_id,
            mock_local_partner_odoo_id, mock_update_odoo_id):
        mock_syncronize_sync.return_value = (2, 2)
        mock_local_partner_odoo_id.return_value = False
        mock_partner_odoo_id.return_value = (2, True)
        sales_account_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'account', 'a_sale'
        )[1]
        sales_account = self.aa_obj.browse(self.cursor, self.uid, sales_account_id)
        mock_erp_id.return_value = sales_account_id
        invoice_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'invoice_0001'
        )[1]

        vals = self.sync_obj.get_model_vals_to_sync(
            self.cursor, self.uid, 'account.invoice', invoice_id
        )

        expected_vals = {
            'amount_tax': 0.0,
            'amount_total': 1000.0,
            'amount_untaxed': 1000.0,
            'date': '2026-01-16',
            'fiscal_position_id': None,
            'invoice_date': '2026-01-16',
            'invoice_line_ids': [{
                'account_id': 2,
                'extra_operations_erp': 1,
                'name': 'Agrupaci\xc3\xb3 {}'.format(sales_account.code),
                'price_unit': 1000.0,
                'quantity': 1,
                'quantity_erp': 1,
            }],
            'invoice_payment_term_id': None,
            'journal_id': 2,
            'move_type': u'out_invoice',
            'number': u'INV0001',
            'partner_id': 2,
            'pnt_erp_id': invoice_id,
            'preferred_payment_method_line_id': None,
        }
        self.assertEqual(vals, expected_vals)
        partner_id = self.ai_obj.browse(self.cursor, self.uid, invoice_id).partner_id.id
        mock_partner_odoo_id.assert_called_once_with(
            mock.ANY, self.uid, 'res.partner', partner_id, return_status=True,
            context={'from_fk_sync': True})
        mock_update_odoo_id.assert_called_once_with(
            mock.ANY, self.uid, 'res.partner', partner_id, 2,
            context={'sync_state': 'synced', 'update_last_sync': True, 'from_fk_sync': True})
        partner_sync_call = mock.call(
            mock.ANY, self.uid, 'res.partner', 'sync', partner_id, {'from_fk_sync': True})
        self.assertNotIn(partner_sync_call, mock_syncronize_sync.call_args_list)

    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "get_odoo_id_by_erp_id")
    @mock.patch.object(odoo_sync.OdooSync, "get_odoo_id_by_erp_id_from_odoo")
    @mock.patch.object(odoo_sync.OdooSync, "get_erp_id_by_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "common_sync_model_create_update")
    def test__get_model_vals_to_sync__invoice_partner_falls_back_to_sync(
            self, mock_syncronize_sync, mock_erp_id, mock_partner_odoo_id,
            mock_local_partner_odoo_id, mock_update_odoo_id):
        mock_syncronize_sync.return_value = (2, 2)
        mock_local_partner_odoo_id.return_value = False
        mock_partner_odoo_id.return_value = (False, True)
        iva_tax_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, "som_sync_openerp", "account_tax_iva"
        )[1]
        mock_erp_id.return_value = iva_tax_id
        invoice_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'invoice_0001'
        )[1]
        partner_id = self.ai_obj.browse(self.cursor, self.uid, invoice_id).partner_id.id

        vals = self.sync_obj.get_model_vals_to_sync(
            self.cursor, self.uid, 'account.invoice', invoice_id
        )

        self.assertEqual(vals['partner_id'], 2)
        mock_partner_odoo_id.assert_called_once_with(
            mock.ANY, self.uid, 'res.partner', partner_id, return_status=True,
            context={'from_fk_sync': True})
        mock_update_odoo_id.assert_not_called()
        mock_syncronize_sync.assert_any_call(
            mock.ANY, self.uid, 'res.partner', 'sync', partner_id, {'from_fk_sync': True})

    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "get_odoo_id_by_erp_id_from_odoo")
    @mock.patch.object(odoo_sync.OdooSync, "get_odoo_id_by_erp_id")
    def test__get_partner_odoo_id_by_erp_id__uses_local_mapping(
            self, mock_local_odoo_id, mock_remote_odoo_id, mock_update_odoo_id):
        mock_local_odoo_id.return_value = 2
        mock_remote_odoo_id.return_value = (2, True)

        odoo_id = self.sync_obj.get_partner_odoo_id_by_erp_id(self.cursor, self.uid, 1)

        self.assertEqual(odoo_id, 2)
        mock_local_odoo_id.assert_called_once_with(
            mock.ANY, self.uid, 'res.partner', 1, context=None)
        mock_remote_odoo_id.assert_called_once_with(
            mock.ANY, self.uid, 'res.partner', 1, return_status=True, context=None)
        mock_update_odoo_id.assert_not_called()

    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "get_odoo_id_by_erp_id_from_odoo")
    @mock.patch.object(odoo_sync.OdooSync, "get_odoo_id_by_erp_id")
    def test__get_partner_odoo_id_by_erp_id__refreshes_stale_local_mapping(
            self, mock_local_odoo_id, mock_remote_odoo_id, mock_update_odoo_id):
        mock_local_odoo_id.return_value = 2
        mock_remote_odoo_id.return_value = (3, True)

        odoo_id = self.sync_obj.get_partner_odoo_id_by_erp_id(self.cursor, self.uid, 1)

        self.assertEqual(odoo_id, 3)
        mock_update_odoo_id.assert_called_once_with(
            mock.ANY, self.uid, 'res.partner', 1, 3,
            context={'sync_state': 'synced', 'update_last_sync': True})

    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "get_odoo_id_by_erp_id_from_odoo")
    @mock.patch.object(odoo_sync.OdooSync, "get_odoo_id_by_erp_id")
    def test__get_partner_odoo_id_by_erp_id__fails_on_remote_failure(
            self, mock_local_odoo_id, mock_remote_odoo_id, mock_update_odoo_id):
        mock_local_odoo_id.return_value = 2
        mock_remote_odoo_id.return_value = (False, False)

        with self.assertRaises(ForeingKeyNotAvailable):
            self.sync_obj.get_partner_odoo_id_by_erp_id(self.cursor, self.uid, 1)

        mock_update_odoo_id.assert_not_called()

    @mock.patch('som_sync_openerp.models.odoo_sync.requests.get')
    @mock.patch.object(odoo_sync.OdooSync, "_get_conn_params")
    def test__get_odoo_id_by_erp_id_from_odoo__remote_failure_is_inconclusive(
            self, mock_get_conn_params, mock_requests_get):
        mock_get_conn_params.return_value = ('http://odoo.test/api/', 'key')
        mock_requests_get.side_effect = odoo_sync.requests.ConnectionError()

        result = self.sync_obj.get_odoo_id_by_erp_id_from_odoo(
            self.cursor, self.uid, 'res.partner', 1, return_status=True)

        self.assertEqual(result, (False, False))

    @mock.patch('som_sync_openerp.models.odoo_sync.requests.get')
    @mock.patch.object(odoo_sync.OdooSync, "_get_conn_params")
    def test__get_odoo_id_by_erp_id_from_odoo__server_error_is_inconclusive(
            self, mock_get_conn_params, mock_requests_get):
        mock_get_conn_params.return_value = ('http://odoo.test/api/', 'key')
        mock_requests_get.return_value.status_code = 500

        result = self.sync_obj.get_odoo_id_by_erp_id_from_odoo(
            self.cursor, self.uid, 'res.partner', 1, return_status=True)

        self.assertEqual(result, (False, False))

    def test__get_dict_to_patch(self):
        erp_data = {
            'name': 'Test Name modified',
            'active': True,
            'parent_id': 5,
            'country_id': None,
        }
        odoo_record = {
            'id': 10,
            'name': 'Test Name',
            'active': True,
            'parent_id': [5, 'Parent Name'],
            'country_id': False,
        }

        dict_to_patch = self.sync_obj.get_dict_to_patch(
            self.cursor, self.uid, erp_data, odoo_record)

        modified_fields = {
            'name': 'Test Name modified',
        }
        self.assertEqual(dict_to_patch, modified_fields)

    @mock.patch.object(odoo_sync.OdooSync, "syncronize")
    def test__common_sync_model_create_update_draft_invoice(self, mock_syncronize_sync):
        invoice_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'invoice_0001'
        )[1]

        self.sync_obj.common_sync_model_create_update(
            self.cursor, self.uid, 'account.invoice', 'sync', invoice_id, {})

        mock_syncronize_sync.assert_not_called()

    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    @mock.patch.object(odoo_sync.OdooSync, "syncronize")
    def test__common_sync_model_create_update_async_processes_all_ids(
            self, mock_syncronize, mock_sync_model_enabled_amplified):
        mock_sync_model_enabled_amplified.return_value = (True, True, True)
        partner_asus_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_asus')[1]
        partner_thymbra_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_thymbra')[1]
        partner_ids = [partner_asus_id, partner_thymbra_id]

        result = self.sync_obj.common_sync_model_create_update(
            self.cursor, self.uid, 'res.partner', 'create', partner_ids, {})

        self.assertEqual(result, (None, None))
        mock_syncronize.assert_has_calls([
            mock.call(
                mock.ANY, self.uid, 'res.partner', 'create', partner_asus_id, context={}),
            mock.call(
                mock.ANY, self.uid, 'res.partner', 'create', partner_thymbra_id, context={}),
        ])
        self.assertEqual(mock_syncronize.call_count, len(partner_ids))

    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    @mock.patch.object(odoo_sync.OdooSync, "syncronize_sync")
    def test__common_sync_model_create_update_sync_processes_all_ids(
            self, mock_syncronize_sync, mock_sync_model_enabled_amplified):
        mock_sync_model_enabled_amplified.return_value = (True, True, False)
        mock_syncronize_sync.side_effect = [(10, 1), (20, 2)]
        partner_asus_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_asus')[1]
        partner_thymbra_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_thymbra')[1]
        partner_ids = [partner_asus_id, partner_thymbra_id]

        result = self.sync_obj.common_sync_model_create_update(
            self.cursor, self.uid, 'res.partner', 'sync', partner_ids, {})

        self.assertEqual(result, (20, 2))
        mock_syncronize_sync.assert_has_calls([
            mock.call(
                mock.ANY, self.uid, 'res.partner', 'sync', partner_asus_id, context={}),
            mock.call(
                mock.ANY, self.uid, 'res.partner', 'sync', partner_thymbra_id, context={}),
        ])
        self.assertEqual(mock_syncronize_sync.call_count, len(partner_ids))

    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    @mock.patch.object(odoo_sync.OdooSync, "syncronize_sync")
    def test__common_sync_model_create_update_sync_continues_after_record_error(
            self, mock_syncronize_sync, mock_sync_model_enabled_amplified):
        mock_sync_model_enabled_amplified.return_value = (True, True, False)
        mock_syncronize_sync.side_effect = [
            (10, 1),
            Exception('sync failed'),
            (30, 3),
        ]
        partner_ids = [1, 2, 3]

        result = self.sync_obj.common_sync_model_create_update(
            self.cursor, self.uid, 'res.partner', 'sync', partner_ids, {})

        self.assertEqual(result, (30, 3))
        mock_syncronize_sync.assert_has_calls([
            mock.call(mock.ANY, self.uid, 'res.partner', 'sync', 1, context={}),
            mock.call(mock.ANY, self.uid, 'res.partner', 'sync', 2, context={}),
            mock.call(mock.ANY, self.uid, 'res.partner', 'sync', 3, context={}),
        ])
        self.assertEqual(mock_syncronize_sync.call_count, len(partner_ids))

    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    @mock.patch.object(odoo_sync.OdooSync, "syncronize")
    def test__common_sync_model_create_update_open_invoice(
            self, mock_syncronize_sync, mock_sync_model_enabled_amplified):
        mock_sync_model_enabled_amplified.return_value = (True, True, True)
        invoice_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'invoice_0001'
        )[1]
        self.wf_service.trg_validate(
            self.uid, 'account.invoice', invoice_id, 'invoice_open', self.cursor
        )

        self.sync_obj.common_sync_model_create_update(
            self.cursor, self.uid, 'account.invoice', 'sync', invoice_id, {})

        # Check 2 calls to the deferred synchronization job.
        # Open invoice (write) and sync (common_sync_model_create_update)
        self.assertEqual(mock_syncronize_sync.call_count, 2)
        mock_syncronize_sync.assert_has_calls([
            mock.call(mock.ANY, self.uid, u'account.invoice', 'create',
                      invoice_id, context={'history_pending_state': 1}),
            mock.call(mock.ANY, self.uid, u'account.invoice', 'sync',
                      invoice_id, context={}),
        ])

    def helper_open_and_pay_invoice(self):
        invoice_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'invoice_0001'
        )[1]
        month = 'period_{0}'.format(int(time.strftime('%m')))
        period_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'account', month
        )[1]
        account_id = self.aa_obj.search(self.cursor, self.uid, [('code', '=', '570000')])[0]
        journal_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'account_journal_sales_syncronizable'
        )[1]
        self.wf_service.trg_validate(
            self.uid, 'account.invoice', invoice_id, 'invoice_open', self.cursor
        )
        return invoice_id, period_id, account_id, journal_id

    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    @mock.patch.object(odoo_sync.OdooSync, "syncronize")
    def test__common_sync_model_create_update_paid_invoice(
            self, mock_syncronize_sync, mock_sync_model_enabled_amplified):
        mock_sync_model_enabled_amplified.return_value = (True, True, True)
        invoice_id, period_id, account_id, journal_id = self.helper_open_and_pay_invoice()
        self.ai_obj.pay_and_reconcile(
            self.cursor, self.uid, [invoice_id], 1000,
            account_id, period_id, journal_id, account_id, period_id, journal_id
        )

        self.sync_obj.common_sync_model_create_update(
            self.cursor, self.uid, 'account.invoice', 'sync', invoice_id, {})

        # Check 2 calls because opening the invoice schedules synchronization.
        # Open invoice (write) and sync (common_sync_model_create_update)
        self.assertEqual(mock_syncronize_sync.call_count, 2)
        mock_syncronize_sync.assert_has_calls([
            mock.call(mock.ANY, self.uid, u'account.invoice', 'create',
                      invoice_id, context={'history_pending_state': 1}),
            mock.call(mock.ANY, self.uid, u'account.invoice', 'sync',
                      invoice_id, context={}),
        ])
        self.assertEqual(self.ai_obj.browse(self.cursor, self.uid, invoice_id).state, 'paid')

    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    @mock.patch.object(odoo_sync.OdooSync, "syncronize_sync")
    def test__common_sync_model_create_update_paid_invoice_no_sync(
            self, mock_syncronize_sync, mock_sync_model_enabled_amplified):
        mock_sync_model_enabled_amplified.return_value = (True, False, False)
        invoice_id, period_id, account_id, journal_id = self.helper_open_and_pay_invoice()
        mock_sync_model_enabled_amplified.return_value = (True, True, True)

        self.ai_obj.pay_and_reconcile(
            self.cursor, self.uid, [invoice_id], 1000,
            account_id, period_id, journal_id, account_id, period_id, journal_id
        )

        self.assertEqual(self.sync_obj.syncronize_sync.call_count, 0)
        self.assertEqual(self.ai_obj.browse(self.cursor, self.uid, invoice_id).state, 'paid')

    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "create_odoo_record")
    @mock.patch.object(odoo_sync.OdooSync, "exists_in_odoo")
    @mock.patch.object(odoo_sync.OdooSync, "get_partner_odoo_id_by_erp_id")
    @mock.patch.object(odoo_sync.OdooSync, "get_model_vals_to_sync")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__syncronize_sync__create_record_patched_api(
            self, mock_sync_model_enabled_amplified, mock_get_model_vals_to_sync,
            mock_get_partner_odoo_id, mock_exists_in_odoo, mock_create_odoo_record,
            mock_update_odoo_id):
        partner_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_asus'
        )[1]
        mock_sync_model_enabled_amplified.return_value = (True, True, False)
        mock_get_model_vals_to_sync.return_value = {
            'pnt_erp_id': partner_id,
            'name': u'ASUStek',
        }
        mock_get_partner_odoo_id.return_value = False
        mock_exists_in_odoo.return_value = (False, False, False)
        mock_create_odoo_record.return_value = (4321, '', 'http://example.com/api/res.partner')

        odoo_id, erp_id = self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'res.partner', 'sync', partner_id, context={}
        )

        self.assertEqual(odoo_id, 4321)
        self.assertEqual(erp_id, partner_id)
        mock_create_odoo_record.assert_called_once_with(
            mock.ANY, self.uid, 'res.partner',
            {'pnt_erp_id': partner_id, 'name': u'ASUStek'}, context={}
        )
        mock_update_odoo_id.assert_called_once_with(
            mock.ANY, self.uid, 'res.partner', partner_id, 4321, context=mock.ANY
        )

    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_record")
    @mock.patch.object(odoo_sync.OdooSync, "get_partner_odoo_id_by_erp_id")
    @mock.patch.object(odoo_sync.OdooSync, "get_model_vals_to_patch")
    def test__patch_odoo_record_sync__updates_partner(
            self, mock_get_model_vals_to_patch, mock_get_partner_odoo_id,
            mock_update_odoo_record, mock_update_odoo_id):
        partner_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_asus'
        )[1]
        vals = {'name': u'ASUStek'}
        mock_get_model_vals_to_patch.return_value = vals
        mock_get_partner_odoo_id.return_value = 9999
        mock_update_odoo_record.return_value = (
            True, '', 'http://example.com/api/res.partner/9999/partner_id')

        odoo_id, erp_id = self.sync_obj.patch_odoo_record_sync(
            self.cursor, self.uid, 'res.partner', partner_id, vals, context={}
        )

        self.assertEqual(odoo_id, 9999)
        self.assertEqual(erp_id, partner_id)
        mock_update_odoo_record.assert_called_once_with(
            mock.ANY, self.uid, 'res.partner', 9999, partner_id,
            vals, {}
        )
        mock_get_model_vals_to_patch.assert_called_once_with(
            self.cursor, self.uid, 'res.partner', partner_id, vals, context={})
        mock_update_odoo_id.assert_called_once_with(
            mock.ANY, self.uid, 'res.partner', partner_id, 9999, context=mock.ANY
        )

    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_record")
    @mock.patch.object(odoo_sync.OdooSync, "get_partner_odoo_id_by_erp_id")
    @mock.patch.object(odoo_sync.OdooSync, "get_model_vals_to_patch")
    def test__patch_odoo_record_sync__clears_outbound_payment_method(
            self, mock_get_model_vals_to_patch, mock_get_partner_odoo_id,
            mock_update_odoo_record, mock_update_odoo_id):
        partner_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_asus'
        )[1]
        clear_vals = {'property_outbound_payment_method_line_id': None}
        mock_get_model_vals_to_patch.return_value = clear_vals
        mock_get_partner_odoo_id.return_value = 9999
        mock_update_odoo_record.return_value = (
            True, '', 'http://example.com/api/res.partner/9999/partner_id')

        self.sync_obj.patch_odoo_record_sync(
            self.cursor, self.uid, 'res.partner', partner_id,
            {'payment_type_supplier': False}, context={})

        mock_update_odoo_record.assert_called_once_with(
            mock.ANY, self.uid, 'res.partner', 9999, partner_id,
            clear_vals, {})

    @mock.patch.object(odoo_sync.OdooSync, "syncronize_sync")
    @mock.patch.object(odoo_sync.OdooSync, "patch_odoo_record_sync")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__common_patch_odoo_record__does_not_use_sync_lifecycle(
            self, mock_sync_model_enabled_amplified, mock_patch_odoo_record_sync,
            mock_syncronize_sync):
        partner_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_asus'
        )[1]
        mock_sync_model_enabled_amplified.return_value = (True, True, False)
        mock_patch_odoo_record_sync.return_value = (9999, partner_id)

        self.sync_obj.common_patch_odoo_record(
            self.cursor, self.uid, 'res.partner', partner_id,
            {'name': u'ASUStek'}, context={})

        mock_patch_odoo_record_sync.assert_called_once_with(
            self.cursor, self.uid, 'res.partner', partner_id,
            {'name': u'ASUStek'}, context={})
        mock_syncronize_sync.assert_not_called()

    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_record")
    @mock.patch.object(odoo_sync.OdooSync, "get_partner_odoo_id_by_erp_id")
    @mock.patch.object(odoo_sync.OdooSync, "get_model_vals_to_sync")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__syncronize_sync__partner_sync_does_not_patch(
            self, mock_sync_model_enabled_amplified, mock_get_model_vals_to_sync,
            mock_get_partner_odoo_id, mock_update_odoo_record,
            mock_update_odoo_id):
        partner_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_asus'
        )[1]
        mock_sync_model_enabled_amplified.return_value = (True, True, False)
        mock_get_model_vals_to_sync.return_value = {
            'pnt_erp_id': partner_id,
            'name': u'ASUStek',
        }
        mock_get_partner_odoo_id.return_value = 9999

        odoo_id, erp_id = self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'res.partner', 'sync', partner_id, context={}
        )

        self.assertEqual(odoo_id, 9999)
        self.assertEqual(erp_id, partner_id)
        mock_update_odoo_record.assert_not_called()
        mock_update_odoo_id.assert_called_once_with(
            mock.ANY, self.uid, 'res.partner', partner_id, 9999, context=mock.ANY
        )

    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    @mock.patch.object(odoo_sync.OdooSync, "get_or_create_static_odoo_id")
    def test__syncronize_sync__static_model(
            self, mock_get_or_create_static_odoo_id, mock_sync_model_enabled_amplified):
        afp_obj = self.openerp.pool.get("account.fiscal.position")
        afp_id = afp_obj.create(self.cursor, self.uid, {'name': 'Test Static AFP 2'}, context={})
        mock_get_or_create_static_odoo_id.return_value = 777

        odoo_id, erp_id = self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'account.fiscal.position', 'sync', afp_id,
            context={'odoo_id': 777}
        )

        self.assertEqual(odoo_id, 777)
        self.assertEqual(erp_id, afp_id)
        mock_get_or_create_static_odoo_id.assert_called_once_with(
            mock.ANY, self.uid, 'account.fiscal.position', afp_id, 777, {'odoo_id': 777}
        )
        mock_sync_model_enabled_amplified.assert_not_called()

    @mock.patch.object(odoo_sync.OdooSync, "get_model_vals_to_sync")
    @mock.patch.object(odoo_sync.OdooSync, "exists_in_odoo")
    @mock.patch.object(odoo_sync.OdooSync, "get_odoo_id_by_erp_id")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__syncronize_sync__from_fk_sync_shortcut(
            self, mock_sync_model_enabled_amplified, mock_get_odoo_id_by_erp_id,
            mock_exists_in_odoo, mock_get_model_vals_to_sync):
        account_id = self.aa_obj.search(
            self.cursor, self.uid, [('code', 'like', '4300%0')])[0]
        mock_sync_model_enabled_amplified.return_value = (True, True, False)
        mock_get_odoo_id_by_erp_id.return_value = 555

        odoo_id, erp_id = self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'account.account', 'sync', account_id,
            context={'from_fk_sync': True}
        )

        self.assertEqual(odoo_id, 555)
        self.assertEqual(erp_id, account_id)
        mock_get_odoo_id_by_erp_id.assert_called_once_with(
            mock.ANY, self.uid, 'account.account', account_id, context={'from_fk_sync': True}
        )
        mock_exists_in_odoo.assert_not_called()
        mock_get_model_vals_to_sync.assert_not_called()

    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "create_odoo_record")
    @mock.patch.object(odoo_sync.OdooSync, "get_model_vals_to_sync")
    @mock.patch.object(odoo_sync.OdooSync, "exists_in_odoo")
    @mock.patch.object(odoo_sync.OdooSync, "get_odoo_id_by_erp_id")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__syncronize_sync__no_from_fk_sync(
            self, mock_sync_model_enabled_amplified, mock_get_odoo_id_by_erp_id,
            mock_exists_in_odoo, mock_get_model_vals_to_sync,
            mock_create_odoo_record, mock_update_odoo_id):
        account_id = self.aa_obj.search(
            self.cursor, self.uid, [('code', 'like', '4300%0')])[0]
        mock_sync_model_enabled_amplified.return_value = (True, True, False)
        mock_exists_in_odoo.return_value = (False, False, False)
        mock_get_model_vals_to_sync.return_value = {
            'pnt_erp_id': account_id,
            'code': u'4300TEST',
            'name': u'Account Test'
        }
        mock_create_odoo_record.return_value = (321, '', 'http://example.com/api/res.partner')

        odoo_id, erp_id = self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'account.account', 'sync', account_id, context={}
        )

        self.assertEqual(odoo_id, 321)
        self.assertEqual(erp_id, account_id)
        mock_get_odoo_id_by_erp_id.assert_not_called()
        mock_exists_in_odoo.assert_called_once()
        mock_get_model_vals_to_sync.assert_called_once_with(
            mock.ANY, self.uid, 'account.account', account_id, context={}
        )
        mock_create_odoo_record.assert_called_once_with(
            mock.ANY, self.uid, 'account.account',
            {'pnt_erp_id': account_id, 'code': u'4300TEST', 'name': u'Account Test'},
            context={}
        )
        mock_update_odoo_id.assert_called_once_with(
            mock.ANY, self.uid, 'account.account', account_id, 321, context=mock.ANY
        )

    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "update_erp_id")
    @mock.patch.object(odoo_sync.OdooSync, "get_model_vals_to_sync")
    @mock.patch.object(odoo_sync.OdooSync, "exists_in_odoo")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__syncronize_sync__mapped_account_does_not_link_erp_id(
            self, mock_sync_model_enabled_amplified, mock_exists_in_odoo,
            mock_get_model_vals_to_sync, mock_update_erp_id, mock_update_odoo_id):
        account_id = self.aa_obj.search(
            self.cursor, self.uid, [('code', 'like', '4300%0')])[0]
        self.aa_obj.write(self.cursor, self.uid, account_id, {
            'code': '400000100001',
            'odoo_account_code': '400000100',
        })
        mock_sync_model_enabled_amplified.return_value = (True, True, False)
        mock_exists_in_odoo.return_value = (83513, False, {})
        mock_get_model_vals_to_sync.return_value = {
            'pnt_erp_id': account_id,
            'code': '400000100',
            'name': u'Account Test',
        }

        odoo_id, erp_id = self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'account.account', 'sync', account_id, context={}
        )

        self.assertEqual((odoo_id, erp_id), (83513, account_id))
        mock_update_erp_id.assert_not_called()
        mock_update_odoo_id.assert_called_once_with(
            mock.ANY, self.uid, 'account.account', account_id, 83513, context=mock.ANY
        )

    def _excluded_account_id(self):
        account_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'account', 'account_unpaid'
        )[1]
        self.aa_obj.write(self.cursor, self.uid, account_id, {
            'code': '500000001',
            'odoo_account_code': False,
        })
        return account_id

    @mock.patch.object(odoo_sync.OdooSync, '_get_conn_params')
    @mock.patch.object(odoo_sync.OdooSync, 'update_odoo_id')
    @mock.patch.object(odoo_sync.OdooSync, 'get_odoo_id_by_erp_id')
    @mock.patch.object(odoo_sync.OdooSync, 'sync_model_enabled_amplified',
                       return_value=(True, True, False))
    def test_excluded_account__direct_sync_has_no_side_effects(
            self, enabled, local_mapping, update_odoo_id, connection):
        account_id = self._excluded_account_id()

        for action in ('create', 'sync'):
            self.assertEqual(self.sync_obj.syncronize_sync(
                self.cursor, self.uid, 'account.account', action, account_id
            ), (False, False))

        local_mapping.assert_not_called()
        update_odoo_id.assert_not_called()
        connection.assert_not_called()

    @mock.patch.object(odoo_sync.OdooSync, '_get_conn_params')
    @mock.patch.object(odoo_sync.OdooSync, 'update_odoo_id')
    @mock.patch.object(odoo_sync.OdooSync, 'sync_model_enabled_amplified',
                       return_value=(True, True, False))
    def test_excluded_account__fk_only_reuses_manual_local_mapping(
            self, enabled, update_odoo_id, connection):
        account_id = self._excluded_account_id()
        model_id = self.openerp.pool.get('ir.model').search(
            self.cursor, self.uid, [('model', '=', 'account.account')], limit=1
        )[0]
        self.assertEqual(self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'account.account', 'sync', account_id,
            context={'from_fk_sync': True}
        ), (False, account_id))
        self.assertFalse(self.sync_obj.search(self.cursor, self.uid, [
            ('model', '=', model_id), ('res_id', '=', account_id),
        ]))

        sync_id = self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id, 'res_id': account_id,
            'odoo_id': 83513, 'sync_state': 'synced',
        })
        fields = ['odoo_id', 'sync_state', 'odoo_last_sync_at', 'odoo_last_update_result']
        before = self.sync_obj.read(self.cursor, self.uid, sync_id, fields)

        self.assertEqual(self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'account.account', 'sync', account_id,
            context={'from_fk_sync': True}
        ), (83513, account_id))
        self.assertEqual(self.sync_obj.read(self.cursor, self.uid, sync_id, fields), before)
        update_odoo_id.assert_not_called()
        connection.assert_not_called()

    @mock.patch.object(odoo_sync.OdooSync, '_get_conn_params')
    @mock.patch.object(odoo_sync.OdooSync, 'sync_model_enabled_amplified',
                       return_value=(True, True, False))
    def test_excluded_account__missing_mapping_errors_on_dependent_object(
            self, enabled, connection):
        account_id = self._excluded_account_id()
        line_obj = self.openerp.pool.get('account.invoice.line')
        line_id = line_obj.search(self.cursor, self.uid, [], limit=1)[0]
        line_obj.write(self.cursor, self.uid, [line_id], {'account_id': account_id})

        self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'account.invoice.line', 'sync', line_id
        )

        sync_id = self.sync_obj.search(self.cursor, self.uid, [
            ('model.model', '=', 'account.invoice.line'), ('res_id', '=', line_id),
        ])[0]
        sync = self.sync_obj.read(
            self.cursor, self.uid, sync_id, ['sync_state', 'odoo_last_update_result']
        )
        self.assertEqual(sync['sync_state'], 'error')
        self.assertIn('account.account,{}'.format(account_id), sync['odoo_last_update_result'])
        self.assertFalse(self.sync_obj.search(self.cursor, self.uid, [
            ('model.model', '=', 'account.account'), ('res_id', '=', account_id),
        ]))
        connection.assert_not_called()

    @mock.patch('som_sync_openerp.models.payment_order.PaymentOrder.get_sync_state_on_creation')
    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "create_odoo_record")
    @mock.patch.object(odoo_sync.OdooSync, "get_model_vals_to_sync")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__syncronize_sync__payment_order_first_create_sets_pending(
            self, mock_sync_model_enabled_amplified, mock_get_model_vals_to_sync,
            mock_create_odoo_record, mock_update_odoo_id, mock_get_sync_state):
        payment_order_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'remesa_0001'
        )[1]
        mock_sync_model_enabled_amplified.return_value = (True, True, False)
        mock_get_model_vals_to_sync.return_value = {
            'pnt_erp_id': payment_order_id,
        }
        mock_create_odoo_record.return_value = (4321, '', 'http://example.com/api/res.partner')
        mock_get_sync_state.return_value = 'pending'

        odoo_id, erp_id = self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'payment.order', 'sync', payment_order_id, context={}
        )

        self.assertEqual(odoo_id, 4321)
        self.assertEqual(erp_id, payment_order_id)
        mock_update_odoo_id.assert_called_once()
        _, kwargs = mock_update_odoo_id.call_args
        self.assertEqual(kwargs['context']['sync_state'], 'pending')

    @mock.patch('som_sync_openerp.models.payment_order.PaymentOrder.get_sync_state_on_creation')
    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "create_odoo_record")
    @mock.patch.object(odoo_sync.OdooSync, "get_model_vals_to_sync")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__syncronize_sync__payment_order_retry_after_error_keeps_pending(
            self, mock_sync_model_enabled_amplified, mock_get_model_vals_to_sync,
            mock_create_odoo_record, mock_update_odoo_id, mock_get_sync_state):
        payment_order_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'remesa_0001'
        )[1]
        model_id = self.openerp.pool.get('ir.model').search(
            self.cursor, self.uid, [('model', '=', 'payment.order')], limit=1
        )[0]
        self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id,
            'res_id': payment_order_id,
            'sync_state': 'error',
        })
        mock_sync_model_enabled_amplified.return_value = (True, True, False)
        mock_get_model_vals_to_sync.return_value = {
            'pnt_erp_id': payment_order_id,
        }
        mock_create_odoo_record.return_value = (4321, '', 'http://example.com/api/res.partner')
        mock_get_sync_state.return_value = 'pending'

        odoo_id, erp_id = self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'payment.order', 'sync', payment_order_id, context={}
        )

        self.assertEqual(odoo_id, 4321)
        self.assertEqual(erp_id, payment_order_id)
        mock_update_odoo_id.assert_called_once()
        _, kwargs = mock_update_odoo_id.call_args
        self.assertEqual(kwargs['context']['sync_state'], 'pending')

    @mock.patch('som_sync_openerp.models.payment_order.PaymentOrder.get_sync_state_on_creation')
    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "create_odoo_record")
    @mock.patch.object(odoo_sync.OdooSync, "get_model_vals_to_sync")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__syncronize_sync__payment_order_splitted_first_create_sets_synced(
            self, mock_sync_model_enabled_amplified, mock_get_model_vals_to_sync,
            mock_create_odoo_record, mock_update_odoo_id, mock_get_sync_state):
        payment_order_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'som_sync_openerp', 'remesa_0001'
        )[1]
        mock_sync_model_enabled_amplified.return_value = (True, True, False)
        mock_get_model_vals_to_sync.return_value = {
            'pnt_erp_id': payment_order_id,
        }
        mock_create_odoo_record.return_value = (4321, '', 'http://example.com/api/res.partner')
        mock_get_sync_state.return_value = 'synced'

        odoo_id, erp_id = self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'payment.order', 'sync', payment_order_id, context={}
        )

        self.assertEqual(odoo_id, 4321)
        self.assertEqual(erp_id, payment_order_id)
        mock_update_odoo_id.assert_called_once()
        _, kwargs = mock_update_odoo_id.call_args
        self.assertEqual(kwargs['context']['sync_state'], 'synced')

    @mock.patch.object(odoo_sync.OdooSync, "common_update_pending_state")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__syncronize_sync__pending_uses_sync_id(
            self, mock_sync_model_enabled_amplified, mock_common_update_pending_state):
        model_id = self.openerp.pool.get('ir.model').search(
            self.cursor, self.uid, [('model', '=', 'payment.order')], limit=1
        )[0]
        sync_id = self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id,
            'res_id': 987654,
            'sync_state': 'pending',
        })
        mock_sync_model_enabled_amplified.return_value = (True, True, False)
        mock_common_update_pending_state.return_value = True

        result = self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'payment.order', 'sync', 987654, context={}
        )

        self.assertTrue(result)
        mock_common_update_pending_state.assert_called_once_with(
            self.cursor, self.uid, sync_id, context={'update_pending_state_sync': True}
        )

    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "create_odoo_record")
    @mock.patch.object(odoo_sync.OdooSync, "get_model_vals_to_sync")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__syncronize_sync__pending_without_handler_retries_generic_sync(
            self, mock_sync_model_enabled_amplified, mock_get_model_vals_to_sync,
            mock_create_odoo_record, mock_update_odoo_id):
        model_id = self.openerp.pool.get('ir.model').search(
            self.cursor, self.uid, [('model', '=', 'norma57.file.line')], limit=1
        )[0]
        self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id,
            'res_id': 987655,
            'sync_state': 'pending',
        })
        mock_sync_model_enabled_amplified.return_value = (True, True, False)
        mock_get_model_vals_to_sync.return_value = {'pnt_erp_id': 987655}
        mock_create_odoo_record.return_value = (4322, '', 'http://example.com/api')

        result = self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'norma57.file.line', 'sync', 987655, context={}
        )

        self.assertEqual(result, (4322, 987655))
        mock_create_odoo_record.assert_called_once()
        mock_update_odoo_id.assert_called_once()

    @mock.patch.object(odoo_sync.OdooSync, "update_odoo_id")
    @mock.patch.object(odoo_sync.OdooSync, "common_update_pending_state")
    @mock.patch.object(odoo_sync.OdooSync, "create_odoo_record")
    @mock.patch.object(odoo_sync.OdooSync, "sync_model_enabled_amplified")
    def test__syncronize_sync__pending_manual_action_skips_retry(
            self, mock_sync_model_enabled_amplified, mock_create_odoo_record,
            mock_common_update_pending_state, mock_update_odoo_id):
        model_id = self.openerp.pool.get('ir.model').search(
            self.cursor, self.uid, [('model', '=', 'payment.order')], limit=1
        )[0]
        self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id,
            'res_id': 987654,
            'sync_state': 'pending_manual_act',
        })
        mock_sync_model_enabled_amplified.return_value = (True, True, False)

        result = self.sync_obj.syncronize_sync(
            self.cursor, self.uid, 'payment.order', 'sync', 987654, context={}
        )

        self.assertFalse(result)
        mock_common_update_pending_state.assert_not_called()
        mock_create_odoo_record.assert_not_called()
        mock_update_odoo_id.assert_not_called()

    @mock.patch('som_sync_openerp.models.payment_order.PaymentOrder.update_pending_state')
    def test_common_update_pending_state__calls_update_pending_state(
            self, mock_update_pending_state):
        # Create a sync record with pending state for payment.order
        model_id = self.openerp.pool.get('ir.model').search(
            self.cursor, self.uid, [('model', '=', 'payment.order')], limit=1
        )[0]
        sync_id = self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id,
            'res_id': 123,
            'sync_state': 'pending',
        })

        mock_update_pending_state.return_value = True

        result = self.sync_obj.common_update_pending_state(self.cursor, self.uid, sync_id)

        self.assertTrue(result)
        mock_update_pending_state.assert_called_once_with(
            self.cursor, self.uid, 123, context={}
        )

    def test_common_update_pending_state__not_pending(self):
        # Create a sync record with synced state
        model_id = self.openerp.pool.get('ir.model').search(
            self.cursor, self.uid, [('model', '=', 'payment.order')], limit=1
        )[0]
        sync_id = self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id,
            'res_id': 123,
            'sync_state': 'synced',
        })

        result = self.sync_obj.common_update_pending_state(self.cursor, self.uid, sync_id)

        self.assertFalse(result)

    def test_common_update_pending_state__pending_manual_action(self):
        model_id = self.openerp.pool.get('ir.model').search(
            self.cursor, self.uid, [('model', '=', 'payment.order')], limit=1
        )[0]
        sync_id = self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id,
            'res_id': 123,
            'sync_state': 'pending_manual_act',
        })

        result = self.sync_obj.common_update_pending_state(self.cursor, self.uid, sync_id)

        self.assertFalse(result)

    def test_common_update_pending_state__no_update_pending_state_method(self):
        # Create a sync record for a model without update_pending_state method
        model_id = self.openerp.pool.get('ir.model').search(
            self.cursor, self.uid, [('model', '=', 'res.partner')], limit=1
        )[0]
        sync_id = self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id,
            'res_id': 456,
            'sync_state': 'pending',
        })

        result = self.sync_obj.common_update_pending_state(self.cursor, self.uid, sync_id)

        self.assertFalse(result)

    @mock.patch.object(odoo_sync.OdooSync, "common_update_pending_state")
    def test__cron_update_pending_state__skips_pending_manual_action(
            self, mock_common_update_pending_state):
        model_id = self.openerp.pool.get('ir.model').search(
            self.cursor, self.uid, [('model', '=', 'payment.order')], limit=1
        )[0]
        pending_sync_id = self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id,
            'res_id': 123,
            'sync_state': 'pending',
        })
        self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id,
            'res_id': 456,
            'sync_state': 'pending_manual_act',
        })

        self.sync_obj._cron_update_pending_state(self.cursor, self.uid)

        mock_common_update_pending_state.assert_called_once_with(
            self.cursor, self.uid, pending_sync_id, context={}
        )


class TestOdooUrlRecord(testing.OOTestCaseWithCursor):
    """Test cases for odoo_url_record computed field"""

    def setUp(self):
        self.sync_obj = self.openerp.pool.get("odoo.sync")
        self.imd_obj = self.openerp.pool.get("ir.model.data")
        super(TestOdooUrlRecord, self).setUp()

    def test_odoo_url_record__no_model(self):
        """Test odoo_url_record returns False when model is not set"""
        # Create sync record without model
        sync_id = self.sync_obj.create(self.cursor, self.uid, {
            'res_id': 1,
            'odoo_id': 100,
            'sync_state': 'synced',
        }, context={})

        sync_record = self.sync_obj.browse(self.cursor, self.uid, sync_id)
        self.assertFalse(sync_record.odoo_url_record)

    def test_odoo_url_record__no_res_id(self):
        """Test odoo_url_record returns False when res_id is not set"""
        ir_model_obj = self.openerp.pool.get("ir.model")
        model_id = ir_model_obj.search(
            self.cursor, self.uid, [('model', '=', 'res.partner')], limit=1
        )[0]

        sync_id = self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id,
            'odoo_id': 100,
            'sync_state': 'synced',
        }, context={})

        sync_record = self.sync_obj.browse(self.cursor, self.uid, sync_id)
        self.assertFalse(sync_record.odoo_url_record)

    def test_odoo_url_record__no_odoo_id(self):
        """Test odoo_url_record returns False when odoo_id is not set"""
        ir_model_obj = self.openerp.pool.get("ir.model")
        model_id = ir_model_obj.search(
            self.cursor, self.uid, [('model', '=', 'res.partner')], limit=1
        )[0]

        partner_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_thymbra'
        )[1]

        sync_id = self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id,
            'res_id': partner_id,
            'sync_state': 'synced',
        }, context={})

        sync_record = self.sync_obj.browse(self.cursor, self.uid, sync_id)
        self.assertFalse(sync_record.odoo_url_record)

    def test_odoo_url_record__partner_with_valid_data(self):
        """Test odoo_url_record returns correct URL for res.partner"""
        ir_model_obj = self.openerp.pool.get("ir.model")
        model_id = ir_model_obj.search(
            self.cursor, self.uid, [('model', '=', 'res.partner')], limit=1
        )[0]

        partner_id = self.imd_obj.get_object_reference(
            self.cursor, self.uid, 'base', 'res_partner_thymbra'
        )[1]

        odoo_id = 160440
        sync_id = self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id,
            'res_id': partner_id,
            'odoo_id': odoo_id,
            'sync_state': 'synced',
        }, context={})

        sync_record = self.sync_obj.browse(self.cursor, self.uid, sync_id)
        # Expected: http://odoo_url/odoo/contacts/160440
        # Note: odoo_url is extracted from res.config 'odoo_url_api'
        self.assertIsNotNone(sync_record.odoo_url_record)
        self.assertIn('/odoo/contacts/{}'.format(odoo_id), sync_record.odoo_url_record)

    def test_odoo_url_record__with_mock_odoo_url_api(self):
        """Test odoo_url_record builds correct URL from odoo_url_api config"""
        self.openerp.pool.get("res.config")

        # Mock the _get_conn_params method to return a specific URL
        with mock.patch.object(
            self.sync_obj, '_get_conn_params'
        ) as mock_get_conn:
            mock_get_conn.return_value = ('http://localhost:8069/api/v1', 'test_key')

            ir_model_obj = self.openerp.pool.get("ir.model")
            model_id = ir_model_obj.search(
                self.cursor, self.uid, [('model', '=', 'res.partner')], limit=1
            )[0]

            partner_id = self.imd_obj.get_object_reference(
                self.cursor, self.uid, 'base', 'res_partner_thymbra'
            )[1]

            odoo_id = 160440
            sync_id = self.sync_obj.create(self.cursor, self.uid, {
                'model': model_id,
                'res_id': partner_id,
                'odoo_id': odoo_id,
                'sync_state': 'synced',
            }, context={})

            sync_record = self.sync_obj.browse(self.cursor, self.uid, sync_id)
            # Expected: http://localhost:8069/odoo/contacts/160440
            expected_url = 'http://localhost:8069/odoo/contacts/{}'.format(odoo_id)
            self.assertEqual(sync_record.odoo_url_record, expected_url)

    def test_odoo_url_record__model_without_endpoint_method(self):
        """Test odoo_url_record returns False for models without get_endpoint_odoo_record_suffix"""
        ir_model_obj = self.openerp.pool.get("ir.model")
        # res.country model doesn't have get_endpoint_odoo_record_suffix method
        model_id = ir_model_obj.search(
            self.cursor, self.uid, [('model', '=', 'res.country')], limit=1
        )[0]

        sync_id = self.sync_obj.create(self.cursor, self.uid, {
            'model': model_id,
            'res_id': 1,
            'odoo_id': 200,
            'sync_state': 'synced',
        }, context={})

        sync_record = self.sync_obj.browse(self.cursor, self.uid, sync_id)
        self.assertFalse(sync_record.odoo_url_record)

    def test_format_response(self):
        response = {
            'message': 'Error message',
            'error_code': 'ERROR_CODE',
        }
        formatted_response = self.sync_obj.format_response(response)
        expected_formatted_response = '{\n  "message": "Error message", \n  "error_code": "ERROR_CODE"\n}'  # noqa: E501
        self.assertEqual(formatted_response, expected_formatted_response)

        response = 'Not a dict'
        formatted_response = self.sync_obj.format_response(response)
        expected_formatted_response = 'Not a dict'
        self.assertEqual(formatted_response, expected_formatted_response)

        response = '{"success": false, "message": "Validation error in request parameters", "error_code": "INVALID_PARAMETERS", "data": {"validation_errors": [{"type": "extra_forbidden", "loc": ["vat"], "msg": "Extra inputs are not permitted", "input": "PS123456789\u00a0"}]}}'  # noqa: E501
        formatted_response = self.sync_obj.format_response(response)
        expected_formatted_response = u'{\n  "data": {\n    "validation_errors": [\n      {\n        "msg": "Extra inputs are not permitted", \n        "loc": [\n          "vat"\n        ], \n        "type": "extra_forbidden", \n        "input": "PS123456789\xa0"\n      }\n    ]\n  }, \n  "message": "Validation error in request parameters", \n  "error_code": "INVALID_PARAMETERS", \n  "success": false\n}'  # noqa: E501
        self.assertEqual(expected_formatted_response, formatted_response)
