#  -*- coding: utf-8 -*-
from __future__ import absolute_import
from time import sleep

from osv import osv, fields
from oorq.decorators import job
import requests
from datetime import datetime
from service.security import Sudo
from .odoo_exceptions import CreationNotSupportedException, ERPObjectNotExistsException, UpdateNotSupportedException, ForeingKeyNotAvailable  # noqa: E501
import logging
import json

from base_extended_som.utils import is_dry_run, skip_job_in_dry_run

try:
    STRING_TYPES = (basestring,)
    INTEGER_TYPES = (int, long)
except NameError:
    STRING_TYPES = (str,)
    INTEGER_TYPES = (int,)


FF_ENABLE_ODOO_SYNC = True  # TODO: as variable in res.config ??

# Mapping of models entities to update erp_id in Odoo: key -> erp model, value -> odoo entity name
MAPPING_MODELS_ENTITIES = {
    'account.account': 'account',
    'account.invoice': 'invoice',
    'payment.order': 'payment_orders',
    'res.country.state': 'state',
    'res.country': 'country',
    'res.municipi': 'city',
    'res.partner': 'partner',
    'res.partner.address': 'partner',
    'res.partner.bank': 'bank',
    'account.invoice.fraccionament.fraccionaments': 'payment',
}

# Mapping of models to entities used only to retrieve an Odoo ID by ERP ID.
# OpenERP partner addresses are child res.partner records in Odoo.
MAPPING_MODELS_GET_ENTITIES = dict(MAPPING_MODELS_ENTITIES)
MAPPING_MODELS_GET_ENTITIES['account.move'] = 'entry'
MAPPING_MODELS_GET_ENTITIES['res.partner.address'] = 'partner_address'

SYNC_PROFILES = [('all_in', 'All in'), ('only_moves', 'Only moves'), ('shared', 'Shared')]
ONLY_MOVES_MODELS = ('account.move', 'account.move.line', 'account.journal',
                     'account.account', 'res.partner', 'account.analytic.account')

STATIC_MODELS = [
    'account.analytic.account',
    'account.fiscal.position',
    'account.journal',
    'account.payment.term',
    'account.tax',
    'payment.type',
    'res.country',
]

# Mapping of models: key -> erp model, value -> odoo endpoint sufix
MAPPING_MODELS_GET = {
    'account.account': 'accounts',
    'res.country.state': 'states',
    'res.country': 'countries',
    'res.municipi': 'cities',
    'res.partner': 'partners',
    'res.partner.address': 'partners',
    'res.partner.bank': 'banks',
}

# Mapping of models to post endpoint sufix: key -> erp model, value -> odoo endpoint sufix
MAPPING_MODELS_POST = {
    'account.account': 'accounts',
    'account.invoice': 'invoices',
    'account.move': 'entries',
    'payment.order': 'payment_orders',
    'res.country.state': 'states',
    'res.partner': 'partners',
    'res.partner.address': 'partners',
    'res.partner.bank': 'banks',
    'giscedata.facturacio.devolucio': 'payment_order_refunds',
    'norma57.file.line': 'bank_statement_lines',
}

# Mapping of modles to patch
MAPPING_MODELS_PATCH = {
    'res.partner': 'partners',
    'res.partner.address': 'partners',
}

# Models that always check local odoo.sync table before any API call,
# regardless of context (same shortcut as from_fk_sync for non-patchable models).
MAPPING_MODELS_CHECK_LOCAL = [
    'account.invoice.fraccionament',
]


class OdooSync(osv.osv):
    "Sync manager"

    _name = "odoo.sync"
    _description = 'Syncronization manager'

    def should_block_draft_reset(self, cursor, uid, model, ids, context=None):
        config = self.pool.get('res.config')
        enabled = config.get(cursor, uid, 'odoo_sync_block_synced_draft_reset', '0')
        if enabled != '1':
            return False

        records = self.pool.get(model).read(cursor, uid, ids, ['state'], context=context)
        non_draft_ids = [record['id'] for record in records if record['state'] != 'draft']
        return bool(self.get_synced_record_ids(
            cursor, uid, model, non_draft_ids, context=context))

    def get_synced_record_ids(self, cursor, uid, model, res_ids, context=None):
        """Return local IDs linked to Odoo or successfully synchronized.

        A failed retry changes sync_state to error but keeps the Odoo ID.
        Those records must remain protected against returning to draft.
        """
        if not res_ids:
            return []
        sync_ids = self.search(cursor, uid, [
            ('model.model', '=', model),
            ('res_id', 'in', res_ids),
            '|',
            ('odoo_id', '>', 0),
            ('sync_state', 'in', ['synced', 'synced_with_warning']),
        ], context=context)
        if not sync_ids:
            return []
        sync_records = self.read(cursor, uid, sync_ids, ['res_id'], context=context)
        return [record['res_id'] for record in sync_records if record.get('res_id')]

    def _get_profile(self, context=None):
        context = context or {}
        profile = context.get('sync_profile') or (
            'only_moves' if context.get('only_moves') else 'all_in')
        if profile not in dict(SYNC_PROFILES):
            raise osv.except_osv('Configuration error', 'Unknown synchronization profile.')
        if context.get('only_moves') and profile != 'only_moves':
            raise osv.except_osv('Configuration error', 'Conflicting synchronization profiles.')
        return profile

    def _mapping_profile(self, cursor, uid, model, erp_id, context=None):
        profile = self._get_profile(context)
        if model == 'account.account':
            if not self.pool.get(model).is_sync_excluded(
                    cursor, uid, erp_id, context=context):
                return 'shared'
            if profile == 'shared':
                raise osv.except_osv('Configuration error',
                                     'Group 5 accounts require a company-specific profile.')
        return profile

    def _mapping_domain(self, cursor, uid, model, erp_id, context=None):
        return [('model.model', '=', model), ('res_id', '=', erp_id),
                ('sync_profile', '=', self._mapping_profile(
                    cursor, uid, model, erp_id, context))]

    def _check_profile_model(self, model, context=None):
        profile = self._get_profile(context)
        if profile == 'only_moves' and model not in ONLY_MOVES_MODELS:
            raise osv.except_osv('Synchronization error',
                                 'Model {} is not allowed in only_moves.'.format(model))
        if profile == 'shared' and model != 'account.account':
            raise osv.except_osv('Synchronization error',
                                 'Only account.account has a shared mapping.')

    def _fields_to_sync(self, cursor, uid, model, record_id, context=None):
        self._check_profile_model(model, context)
        model_obj = self.pool.get(model)
        mapping_fields = model_obj.MAPPING_FIELDS_TO_SYNC
        if self._get_profile(context) == 'only_moves':
            mapping_fields = getattr(model_obj, 'ONLY_MOVES_FIELDS_TO_SYNC', mapping_fields)
            if hasattr(model_obj, 'filter_sync_fields'):
                return model_obj.filter_sync_fields(
                    cursor, uid, record_id, mapping_fields, context=context)
        return mapping_fields

    def _validate_profile_attempt(self, cursor, uid, model, ids, context=None):
        """Persist rejected attempts without admitting them to the sync engine."""
        context = context or {}
        # Invalid or conflicting profile names remain configuration errors.
        profile = self._get_profile(context)
        try:
            self._check_profile_model(model, context)
        except osv.except_osv as error:
            model_id = self.pool.get('ir.model').search(
                cursor, uid, [('model', '=', model)], limit=1)[0]
            origins = [flag for flag in (
                'from_fk_sync', 'only_moves_retry', 'only_moves_cron',
                'only_moves_manual_load') if context.get(flag)]
            values = {
                'sync_state': 'error',
                'odoo_last_sync_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                'odoo_last_update_result': self.format_response(
                    'Profile validation rejected: {}. Origin: {}'.format(
                        error, ', '.join(origins) or 'direct/event')),
            }
            for erp_id in ids if isinstance(ids, list) else [ids]:
                # Use the attempted profile, not account-sharing classification.
                domain = [('model', '=', model_id), ('res_id', '=', erp_id),
                          ('sync_profile', '=', profile)]
                with Sudo(uid=1, gid=0):
                    existing = self.search(cursor, uid, domain, limit=1)
                    if existing:
                        self.write(cursor, uid, existing, values, context=context)
                    else:
                        diagnostic = dict(values, model=model_id, res_id=erp_id,
                                          sync_profile=profile, odoo_id=False)
                        # Only this diagnostic path bypasses mapping validation.
                        super(OdooSync, self).create(
                            cursor, uid, diagnostic, context=context)
            return False
        return True

    def create(self, cursor, uid, vals, context=None):
        vals = vals.copy()
        model = False
        if vals.get('model'):
            model = self.pool.get('ir.model').read(
                cursor, uid, vals['model'], ['model'])['model']
        profile_context = dict(context or {})
        if vals.get('sync_profile'):
            profile_context['sync_profile'] = vals['sync_profile']
        self._check_profile_model(model, profile_context)
        vals['sync_profile'] = self._mapping_profile(
            cursor, uid, model, vals.get('res_id'), profile_context)
        return super(OdooSync, self).create(cursor, uid, vals, context=context)

    def _get_conn_params(self, cursor, uid, context=None):
        config_obj = self.pool.get('res.config')
        profile = self._get_profile(context)
        try:
            odoo_url_api = config_obj.get(cursor, uid, 'odoo_url_api', 'http://localhost:8069/api/')
            if profile == 'only_moves':
                odoo_api_key = config_obj.get(cursor, uid, 'odoo_api_key_only_moves', False)
            else:
                # Shared account events and retries retain the existing connection.
                odoo_api_key = config_obj.get(cursor, uid, 'odoo_api_key', 'secret')
        except Exception:
            raise osv.except_osv('Configuration error',
                                 'Odoo connection parameters not found.')
        if profile == 'only_moves' and (not odoo_api_key or odoo_api_key == '###'):
            raise osv.except_osv('Configuration error',
                                 'odoo_api_key_only_moves is not configured; no fallback allowed.')
        return odoo_url_api, odoo_api_key

    def get_analytic_account_odoo_id(
            self, cursor, uid, reference, company_id, plan_id,
            expected_company_name, expected_plan_name, context=None):
        """Resolve an existing Odoo analytic account by its full identity."""
        if not reference or not isinstance(reference, STRING_TYPES):
            raise osv.except_osv(
                'Analytic account lookup error',
                'An analytic account reference is required.')
        if not expected_company_name or not expected_plan_name:
            raise osv.except_osv(
                'Analytic account lookup error',
                'Expected Odoo company and plan names are required.')
        if any(isinstance(value, bool) or not isinstance(value, INTEGER_TYPES) or value <= 0
               for value in (company_id, plan_id)):
            raise osv.except_osv(
                'Analytic account lookup error',
                'Positive Odoo company and plan IDs are required.')

        odoo_url_api, odoo_api_key = self._get_conn_params(
            cursor, uid, context=context)
        api_base = odoo_url_api.rstrip('/')
        if api_base.endswith('/api'):
            api_base = '{}/v1'.format(api_base)
        url = '{}/analytic_accounts'.format(api_base)
        identity = '{}/{}/{}'.format(reference, company_id, plan_id)
        try:
            response = requests.get(
                url,
                params={
                    'reference': reference,
                    'company_id': company_id,
                    'plan_id': plan_id,
                },
                headers={
                    'X-API-Key': odoo_api_key,
                    'Accept': 'application/json',
                },
                timeout=30,
            )
        except requests.RequestException as error:
            raise osv.except_osv(
                'Analytic account lookup error',
                'Could not resolve Odoo analytic account {}: {}'.format(
                    identity, error))

        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        if response.status_code != 200 or not payload.get('success'):
            error_code = payload.get('error_code', 'INVALID_RESPONSE')
            message = payload.get('message', 'No valid response from Odoo.')
            raise osv.except_osv(
                'Analytic account lookup error',
                'Could not resolve Odoo analytic account {} (HTTP {}, {}): {}'.format(
                    identity, response.status_code, error_code, message))

        data = payload.get('data')
        odoo_id = data.get('odoo_id') if isinstance(data, dict) else False
        if (isinstance(odoo_id, bool) or not isinstance(odoo_id, INTEGER_TYPES)
                or odoo_id <= 0 or data.get('reference') != reference
                or data.get('company_id') != company_id
                or data.get('plan_id') != plan_id
                or data.get('company_name') != expected_company_name
                or data.get('plan_name') != expected_plan_name):
            raise osv.except_osv(
                'Analytic account lookup error',
                'Odoo returned an invalid identity for analytic account {}.'.format(
                    identity))
        return odoo_id

    def sync_model_enabled_amplified(self, cursor, uid, model):
        """
            odoo.sync.model.config records:
                model_id: ir.model
                auto_sync: sync triggered automatically when create, write or unlink occurs
                    in ERP, otherwise sync only on-demand.
                async_enabled: if True, sync is done asynchronously.
        """
        sync_model_config_obj = self.pool.get('odoo.sync.model.config')
        sync_model_config_ids = sync_model_config_obj.search(cursor, uid, [
            ('model_id.model', '=', model),
        ], limit=1)

        if sync_model_config_ids:
            cfg = sync_model_config_obj.browse(cursor, uid, sync_model_config_ids[0])
            return True, cfg.auto_sync, cfg.async_enabled

        return False, False, False

    def common_sync_model_create_update(self, cursor, uid, model, action, ids, context=None):
        """
        Sync model records on create or update actions.

        ``ids`` accepts a single ID or a list; every eligible record is
        attempted independently. Async synchronization schedules every record
        and returns ``(None, None)``. Synchronous synchronization returns the
        ``(odoo_id, erp_id)`` result from the last successfully processed record.
        """
        if context is None:
            context = {}
        if is_dry_run(context):
            return None, None
        if not self._validate_profile_attempt(cursor, uid, model, ids, context):
            return None, None
        if self._get_profile(context) == 'only_moves' and not (
                action == 'sync' and any(context.get(flag) for flag in (
                    'from_fk_sync', 'only_moves_retry', 'only_moves_cron',
                    'only_moves_manual_load'))):
            return None, None
        try:
            if not isinstance(ids, list):
                ids = [ids]
            sync_enabled, auto_sync, async_enabled = (
                self.sync_model_enabled_amplified(cursor, uid, model))
            if action == 'sync':
                auto_sync = True  # force sync for on-demand
            if not (sync_enabled and auto_sync):
                return None, None
            model_obj = self.pool.get(model)
            # check special restriction for some models
            has_special_restrictions = hasattr(
                model_obj, 'check_special_restrictions')
            result = (None, None)
            for _id in ids:
                try:
                    if has_special_restrictions and not \
                            model_obj.check_special_restrictions(
                                cursor, uid, _id, context=context):
                        logger = logging.getLogger('openerp.odoo.sync')
                        logger.info(
                            "Special restrictions not passed for record {} of model {}, "
                            "skipping sync".format(_id, model))
                        continue
                    if async_enabled and not context.get('from_fk_sync', False):
                        # Use job queue for async sync
                        self.syncronize(
                            cursor, uid, model, action, _id, context=context)
                    else:
                        # Sync synchronously
                        result = self.syncronize_sync(
                            cursor, uid, model, action, _id, context=context)
                except Exception:
                    logger = logging.getLogger('openerp.odoo.sync')
                    logger.exception(
                        "Error during synchronization of record {} of model {}, "
                        "skipping sync".format(_id, model))
            return result
        except Exception:
            logger = logging.getLogger('openerp.odoo.sync')
            logger.exception(
                "Error during common_sync_model_create_update for model {}".format(model))

    def common_patch_odoo_record(self, cursor, uid, model, ids, vals, context=None):
        if context is None:
            context = {}
        if is_dry_run(context):
            return None, None
        if not self._validate_profile_attempt(cursor, uid, model, ids, context):
            return None, None
        if self._get_profile(context) == 'only_moves':
            return None, None
        try:
            if not isinstance(ids, list):
                ids = [ids]
            sync_enabled, auto_sync, async_enabled = (
                self.sync_model_enabled_amplified(cursor, uid, model))
            if not (sync_enabled and auto_sync):
                return None, None
            has_special_restrictions = hasattr(
                self.pool.get(model), 'check_special_restrictions')
            for openerp_id in ids:
                if has_special_restrictions and not \
                        self.pool.get(model).check_special_restrictions(
                            cursor, uid, openerp_id, context=context):
                    logger = logging.getLogger('openerp.odoo.sync')
                    logger.info(
                        "Special restrictions not passed for record {} of model {}, "
                        "skipping sync".format(openerp_id, model))
                    continue
                if async_enabled:
                    self.patch_odoo_record(
                        cursor, uid, model, openerp_id, vals, context=context)
                    return None, None
                return self.patch_odoo_record_sync(
                    cursor, uid, model, openerp_id, vals, context=context)
        except Exception:
            logger = logging.getLogger('openerp.odoo.sync')
            logger.exception("Error during PATCH scheduling for model {}".format(model))

    def _clean_context_update_data(self, cursor, uid, context=None):
        if context is None:
            context = {}
        res = context.copy()
        res.pop('update_last_sync', False)
        res.pop('update_odoo_created_sync', False)
        res.pop('update_odoo_updated_sync', False)
        res.pop('odoo_last_update_result', False)
        res.pop('sync_state', False)
        res.pop('odoo_id', False)
        return res

    def _get_related_values_to_sync(self, rp_obj, cursor, uid, id, context=None):
        if hasattr(rp_obj, 'get_related_values'):
            return rp_obj.get_related_values(cursor, uid, id, context=context)
        return {}

    def get_model_vals_to_sync(self, cursor, uid, model, id, context=None):
        if context is None:
            context = {}
        rp_obj = self.pool.get(model)

        mapping_fields = self._fields_to_sync(cursor, uid, model, id, context=context)

        result_data = {}

        has_mapping_fk = (
            hasattr(rp_obj, 'MAPPING_FK') and rp_obj.MAPPING_FK
            and isinstance(rp_obj.MAPPING_FK, dict)
        )
        keys_no_direct_read = (
            rp_obj.MAPPING_FK.keys() if has_mapping_fk
            else []
        )

        # Read fields that are not foreign keys or related fields
        keys_to_read = [
            key for key in mapping_fields.keys()
            if key not in keys_no_direct_read
        ]
        # TODO: check in prod if record id is already created when async
        data = {}
        if keys_to_read:
            data = rp_obj.read(cursor, uid, id, keys_to_read)

        result_data.update(self._get_related_values_to_sync(
            rp_obj, cursor, uid, id, context=context))

        # Read and sync foreign key fields
        if has_mapping_fk:
            keys_fk = [key for key in mapping_fields.keys()
                       if key in rp_obj.MAPPING_FK.keys()]
            if keys_fk:
                context_copy = self._clean_context_update_data(cursor, uid, context)
                context_copy['from_fk_sync'] = True
            for fk_field in keys_fk:
                model_fk = rp_obj.MAPPING_FK[fk_field]
                id_fk = rp_obj.read(cursor, uid, id, [fk_field])[fk_field]
                id_fk = id_fk[0] if id_fk else False
                # Resolve local defaults before translating ERP IDs to Odoo IDs.
                if not id_fk and hasattr(rp_obj, 'get_default_sync_fk'):
                    id_fk = rp_obj.get_default_sync_fk(
                        cursor, uid, id, fk_field, context=context)
                if not id_fk:
                    data[fk_field] = None
                else:
                    odoo_id = False
                    if model_fk == 'res.partner':
                        odoo_id = self.get_partner_odoo_id_by_erp_id(
                            cursor, uid, id_fk, context=context_copy)
                    if not odoo_id:
                        odoo_id, _ = self.common_sync_model_create_update(
                            cursor, uid, model_fk, 'sync', id_fk, context_copy)
                    if not odoo_id:
                        raise ForeingKeyNotAvailable("{},{}".format(model_fk, id_fk))
                    data[fk_field] = odoo_id

        # Map fields to sync
        for erp_key, odoo_key in mapping_fields.items():
            if erp_key in data:
                result_data[odoo_key] = data[erp_key]

        # Add constant fields
        has_mapping_constants = (
            hasattr(rp_obj, 'MAPPING_CONSTANTS') and rp_obj.MAPPING_CONSTANTS
            and isinstance(rp_obj.MAPPING_CONSTANTS, dict)
        )
        if has_mapping_constants:
            result_data.update(rp_obj.MAPPING_CONSTANTS)

        # Check False string fields and convert to empty string
        for key, value in result_data.items():
            if not (value is False or value is None):
                continue
            # get field type
            field_obj = rp_obj._columns.get(key, False)
            if field_obj and field_obj._type == 'char':
                result_data[key] = ''

        # Hook last modifications
        has_hook_last_modifications = hasattr(rp_obj, 'hook_last_modifications')
        if has_hook_last_modifications and callable(getattr(rp_obj, 'hook_last_modifications')):
            hook_data = rp_obj.hook_last_modifications(cursor, uid, result_data, context=context)
            result_data.update(hook_data)

        return result_data

    def get_partner_odoo_id_by_erp_id(self, cursor, uid, erp_id, context=None):
        local_odoo_id = self.get_odoo_id_by_erp_id(
            cursor, uid, 'res.partner', erp_id, context=context)
        odoo_id, is_conclusive = self.get_odoo_id_by_erp_id_from_odoo(
            cursor, uid, 'res.partner', erp_id, return_status=True, context=context)
        if not is_conclusive:
            raise ForeingKeyNotAvailable('res.partner,{}'.format(erp_id))
        if not odoo_id:
            return False
        if odoo_id != local_odoo_id:
            mapping_context = dict(context or {}, sync_state='synced', update_last_sync=True)
            self.update_odoo_id(
                cursor, uid, 'res.partner', erp_id, odoo_id,
                context=mapping_context)
        return odoo_id

    def check_erp_record_exist(self, cursor, uid, model, openerp_id):
        rp_obj = self.pool.get(model)
        max_attemps = 5
        attemp_n = 0
        while attemp_n < max_attemps:
            exists_erp_record = rp_obj.read(cursor, uid, openerp_id, ['name'])
            if not exists_erp_record:
                print("ERP RECORD NOT FOUND:", model, openerp_id)
                attemp_n += 1
                sleep(5)
            else:
                break
        if attemp_n == max_attemps:
            print("MAX ATTEMPS REACHED. SKIPPING SYNC FOR RECORD:", model, openerp_id)
            raise ERPObjectNotExistsException("{},{}".format(model, openerp_id))
        return True

    def get_dict_to_patch(self, cursor, uid, erp_data, odoo_data):
        modified_fields = {}
        for key in odoo_data.keys():
            if key in erp_data:
                odoo_field_data = odoo_data[key]
                if isinstance(odoo_field_data, list):
                    odoo_field_data = odoo_field_data[0]
                if isinstance(odoo_field_data, dict):
                    odoo_field_data = odoo_field_data['id']
                erp_value = False if erp_data[key] is None else erp_data[key]
                if erp_value != odoo_field_data:
                    modified_fields[key] = erp_data[key]
        return modified_fields

    def get_model_vals_to_patch(self, cursor, uid, model, openerp_id, vals,
                                context=None):
        if context is None:
            context = {}

        rp_obj = self.pool.get(model)
        patch_data = {}
        mapping_fields = rp_obj.MAPPING_FIELDS_TO_SYNC
        mapping_fk = getattr(rp_obj, 'MAPPING_FK', {})
        for erp_key, value in vals.items():
            if erp_key not in mapping_fields:
                continue
            odoo_key = mapping_fields[erp_key]
            if erp_key in mapping_fk:
                if not value:
                    patch_data[odoo_key] = None
                    continue
                model_fk = mapping_fk[erp_key]
                if model_fk == 'res.partner':
                    odoo_id = self.get_partner_odoo_id_by_erp_id(
                        cursor, uid, value, context=context)
                else:
                    fk_context = self._clean_context_update_data(
                        cursor, uid, context)
                    fk_context['from_fk_sync'] = True
                    odoo_id, _ = self.common_sync_model_create_update(
                        cursor, uid, model_fk, 'sync', value, fk_context)
                if not odoo_id:
                    raise ForeingKeyNotAvailable(
                        "{},{}".format(model_fk, value))
                patch_data[odoo_key] = odoo_id
                continue
            if value is False or value is None:
                field_obj = rp_obj._columns.get(erp_key, False)
                patch_data[odoo_key] = '' if field_obj and field_obj._type == 'char' else value
            else:
                patch_data[odoo_key] = value

        if hasattr(rp_obj, 'get_related_values'):
            patch_data.update(
                rp_obj.get_related_values(cursor, uid, openerp_id, context=context))
        if hasattr(rp_obj, 'get_related_values_to_patch'):
            patch_data.update(rp_obj.get_related_values_to_patch(
                cursor, uid, openerp_id, vals, context=context))
        if hasattr(rp_obj, 'hook_last_modifications'):
            patch_data.update(
                rp_obj.hook_last_modifications(cursor, uid, patch_data, context=context))
        return patch_data

    @skip_job_in_dry_run
    @job(queue='sync_odoo', timeout=3600, on_commit=True)
    def patch_odoo_record(self, cursor, uid, model, openerp_id, vals, context=None):
        if context is None:
            context = {}
        context['update_last_sync'] = True
        self.patch_odoo_record_sync(
            cursor, uid, model, openerp_id, vals, context=context)

    def patch_odoo_record_sync(self, cursor, uid, model, openerp_id, vals,
                               context=None):
        if context is None:
            context = {}
        if is_dry_run(context):
            return False, False
        if not self._validate_profile_attempt(cursor, uid, model, openerp_id, context):
            return False, False
        if self._get_profile(context) == 'only_moves':
            return False, False
        if isinstance(openerp_id, list):
            openerp_id = openerp_id[0]

        odoo_id, erp_id = False, False
        sync_vals = {}
        logger = logging.getLogger('openerp.odoo.sync')

        try:
            self.check_erp_record_exist(cursor, uid, model, openerp_id)
            rp_obj = self.pool.get(model)

            if model == 'res.partner':
                odoo_id = self.get_partner_odoo_id_by_erp_id(
                    cursor, uid, openerp_id, context=context)
                if odoo_id:
                    erp_id = openerp_id
            else:
                endpoint_suffix = rp_obj.get_endpoint_suffix(
                    cursor, uid, openerp_id, context=context)
                if not endpoint_suffix:
                    return False, False
                odoo_id, erp_id, _ = self.exists_in_odoo(
                    cursor, uid, model, endpoint_suffix, openerp_id, context=context)

            # A write never creates or links records. The create/sync lifecycle owns that.
            if not odoo_id or not erp_id:
                return False, False

            patch_data = self.get_model_vals_to_patch(
                cursor, uid, model, openerp_id, vals, context=context)
            success, msg, endpoint = None, False, False
            if patch_data:
                success, msg, endpoint = self.update_odoo_record(
                    cursor, uid, model, odoo_id, erp_id, patch_data, context)
            sync_vals.update({
                'sync_state': 'synced' if success is not False else 'error',
                'update_last_sync': True,
            })
            if patch_data:
                sync_vals.update({
                    'odoo_last_update_result': self.format_response(msg),
                    'odoo_last_sync_request': self.format_response(patch_data),
                    'odoo_last_sync_endpoint': endpoint,
                })
        except Exception as e:
            logger.exception("Unexpected error during PATCH of {}".format(model))
            sync_vals.update({
                'sync_state': 'error',
                'odoo_last_update_result': self.format_response(e),
                'update_last_sync': True,
            })
        finally:
            if sync_vals:
                final_context = context.copy()
                final_context.update(sync_vals)
                self.update_odoo_id(
                    cursor, uid, model, openerp_id, odoo_id, context=final_context)

        return odoo_id, erp_id

    @skip_job_in_dry_run
    @job(queue='sync_odoo', timeout=3600, on_commit=True)
    def syncronize(self, cursor, uid,
                   model, action, openerp_id, context=None):
        if context is None:
            context = {}
        context['update_last_sync'] = True
        self.syncronize_sync(cursor, uid, model, action, openerp_id, context=context)

    def syncronize_sync(self, cursor, uid, model,
                        action, openerp_id, context=None):
        """
        Synchronizes a record between ERP and Odoo.
        """
        if context is None:
            context = {}
        if is_dry_run(context):
            return False, False
        if not self._validate_profile_attempt(cursor, uid, model, openerp_id, context):
            return False, False
        context = context.copy()

        # Ensure openerp_id is an integer if passed as a list
        if isinstance(openerp_id, list):
            openerp_id = openerp_id[0]

        # Check if model is static
        if model in STATIC_MODELS or context.get('is_static', False):
            odoo_id = self.get_or_create_static_odoo_id(
                cursor, uid, model, openerp_id, context.get('odoo_id', False), context
            )
            return odoo_id, openerp_id

        # Early return if synchronization is disabled for this specific model
        # in this case auto_sync and async_enabled are not relevant.
        # We need this check for on-demand syncs.
        sync_enabled, _, _ = (
            self.sync_model_enabled_amplified(cursor, uid, model))
        if not sync_enabled:
            return False, False

        rp_obj = self.pool.get(model)

        # Excluded accounts are managed manually. Only reuse local FK mappings;
        # return before the finally block can create or update a sync record.
        if model == 'account.account' and rp_obj.is_sync_excluded(
                cursor, uid, openerp_id, context=context):
            if context.get('from_fk_sync'):
                return self.get_odoo_id_by_erp_id(
                    cursor, uid, model, openerp_id, context=context), openerp_id
            return False, False

        # Check if odoo.sync object exists
        logger = logging.getLogger('openerp.odoo.sync')
        sync_obj = self.pool.get('odoo.sync')
        sync_id = sync_obj.search(cursor, uid, self._mapping_domain(
            cursor, uid, model, openerp_id, context), limit=1)
        sync_state_before_retry = False
        if sync_id:
            sync_state_before_retry = sync_obj.read(
                cursor, uid, sync_id[0], ['sync_state'])['sync_state']
            if sync_state_before_retry == 'pending' and hasattr(
                    rp_obj, 'update_pending_state'):
                logger.info("Update Odoo state of record {} of model {}".format(openerp_id, model))
                context['update_pending_state_sync'] = True
                return self.common_update_pending_state(cursor, uid, sync_id[0], context=context)
            if sync_state_before_retry == 'pending_manual_act':
                logger.info(
                    "Skipping sync for record {} of model {}. Manual action required".format(
                        openerp_id, model)
                )
                return False

        erp_data = {}
        odoo_id, erp_id, odoo_metadata = False, False, False

        # Initialize sync status tracking
        sync_vals = {}
        logger.info("Odoo syncronize {} with id {}".format(model, openerp_id))

        try:
            # Verify record existence in the local ERP database
            self.check_erp_record_exist(cursor, uid, model, openerp_id)

            # If the sync is triggered from a FK sync and the model is not in the patch list,
            # we can directly get the odoo_id by erp_id without checking endpoint suffix.
            # If exists it means that the record in Odoo already exists and is linked with erp_id.
            # This shortcut is to avoid doing unnecessary API calls to Odoo in FK syncs.
            # Models in MAPPING_MODELS_CHECK_LOCAL always use this shortcut, regardless of context.
            # only_moves entry jobs also recheck mappings to tolerate duplicate queued jobs.
            if (context.get('from_fk_sync') or model in MAPPING_MODELS_CHECK_LOCAL
                    or (model == 'account.move' and self._get_profile(context) == 'only_moves')) \
                    and not MAPPING_MODELS_PATCH.get(model, False):
                erp_id = openerp_id
                odoo_id = self.get_odoo_id_by_erp_id(
                    cursor, uid, model, erp_id, context=context)
                if odoo_id:
                    return odoo_id, erp_id

            if model == 'res.partner':
                # The ERP id is the canonical partner identity. VAT is only a fallback
                # for legacy partners that have not yet been linked to the ERP.
                odoo_id = self.get_partner_odoo_id_by_erp_id(
                    cursor, uid, openerp_id, context=context)
                if odoo_id:
                    erp_id = openerp_id

            if not odoo_id:
                has_get = hasattr(rp_obj, 'get_endpoint_suffix')
                if not has_get:
                    # If no method to get endpoint suffix, we cannot check if record exists in Odoo
                    odoo_id = False
                else:
                    # Check if the record already exists in Odoo
                    endpoint_suffix = rp_obj.get_endpoint_suffix(
                        cursor, uid, openerp_id, context=context)
                    odoo_id, erp_id, odoo_metadata = self.exists_in_odoo(
                        cursor, uid, model, endpoint_suffix, openerp_id, context=context)

            # ERP data preparation for sync
            erp_data = self.get_model_vals_to_sync(
                cursor, uid, model, openerp_id, context=context)

            if odoo_id:
                if not erp_id:
                    account = False
                    if model == 'account.account':
                        account = rp_obj.browse(
                            cursor, uid, openerp_id, context=context)
                    if account and len(account.code or '') == 12 and \
                            account.odoo_account_code:
                        # Several ERP accounts can share the same Odoo account code.
                        erp_id = openerp_id
                        sync_vals.update({
                            'sync_state': 'synced',
                            'update_last_sync': True,
                        })
                    else:
                        # Case: Record exists in Odoo but the link (erp_id) is missing
                        if self.update_erp_id(
                                cursor, uid, model, odoo_id, openerp_id,
                                context=context):
                            erp_id = openerp_id
                            sync_vals.update({
                                'sync_state': 'synced',
                                'update_last_sync': True,
                            })
                        else:
                            sync_vals.update({
                                'sync_state': 'error',
                                'odoo_last_update_result': 'Failed to link ERP_ID in Odoo',
                                'update_last_sync': True,
                            })
                else:
                    # Case: Already linked.
                    if not context.get('from_fk_sync', False):
                        sync_vals.update({
                            'sync_state': 'synced',
                            'update_last_sync': True,
                        })

            else:
                # Case: Record does not exist in Odoo, proceed to create it
                odoo_id, msg, endpoint = self.create_odoo_record(
                    cursor, uid, model, erp_data, context=context)
                if odoo_id:
                    erp_id = openerp_id
                # A successful duplicate lookup does not report a new creation.
                if msg:
                    msg_formated = self.format_response(msg)
                    sync_vals.update({
                        'odoo_last_update_result': msg_formated,
                        'update_odoo_created_sync': True,
                    })
                elif odoo_id and model == 'account.move':
                    sync_vals['odoo_last_update_result'] = (
                        'Recovered mapping to existing Odoo move.')
                sync_state = 'synced' if odoo_id else 'error'
                if odoo_id and hasattr(rp_obj, 'get_sync_state_on_creation') and (
                        not sync_id or sync_state_before_retry == 'error'):
                    sync_state = rp_obj.get_sync_state_on_creation(
                        cursor, uid, openerp_id, context=context)

                sync_vals.update({
                    'odoo_last_sync_request': self.format_response(erp_data),
                    'odoo_last_sync_endpoint': endpoint,
                    'sync_state': sync_state,
                })

                has_hook_after_odoo_creation = hasattr(rp_obj, 'hook_after_odoo_creation')
                if has_hook_after_odoo_creation:
                    rp_obj.hook_after_odoo_creation(cursor, uid, msg, sync_vals)

        except (
            CreationNotSupportedException,
            UpdateNotSupportedException, ForeingKeyNotAvailable
        ) as e:
            sync_vals.update({
                'sync_state': 'error',
                'odoo_last_update_result': self.format_response(str(e)),
                'update_last_sync': True,
                'odoo_last_sync_request': self.format_response(erp_data),
            })
        except Exception as e:
            # Catch unexpected errors (Connection, Timeouts, etc.)
            # TODO: better exception information
            logger.exception("Unexpected error during synchronization of {}".format(model))
            sync_vals.update({
                'sync_state': 'error',
                'odoo_last_update_result': self.format_response(e),
                'update_last_sync': True,
                'odoo_last_sync_request': self.format_response(erp_data),
            })
        finally:
            # Single point of persistence for the sync log
            # Merge operation results into the context for the final DB update
            final_context = context.copy()
            final_context.update(sync_vals)
            self.update_odoo_id(cursor, uid, model, openerp_id, odoo_id, context=final_context)

        return odoo_id, erp_id

    def get_or_create_static_odoo_id(
            self, cursor, uid, model, openerp_id, odoo_id=False, context=None):
        if context is None:
            context = {}
        sync_ids = self.search(cursor, uid, self._mapping_domain(
            cursor, uid, model, openerp_id, context))
        if sync_ids:
            # sync record exists and we check if we need to update odoo_id
            sync_id = sync_ids[0]
            sync_record = self.read(
                cursor, uid, sync_id, ['odoo_id', 'sync_state'])
            current_odoo_id = sync_record['odoo_id']
            sync_vals = {}
            if odoo_id and odoo_id != current_odoo_id:
                sync_vals['odoo_id'] = odoo_id
            if sync_record['sync_state'] != 'static':
                sync_vals['sync_state'] = 'static'
            if sync_vals:
                self.write(cursor, uid, sync_id, sync_vals, context=context)
            return odoo_id or current_odoo_id

        # No sync record exists → create only if we have odoo_id
        if not odoo_id:
            return False

        # we create the static sync record
        self.create(cursor, uid, {
            'model': self.pool.get('ir.model').search(
                cursor, uid, [('model', '=', model)], limit=1)[0],
            'res_id': openerp_id,
            'odoo_id': odoo_id,
            'sync_state': 'static',
            'sync_profile': self._mapping_profile(cursor, uid, model, openerp_id, context),
        }, context=context)
        return odoo_id

    def create_odoo_record(self, cursor, uid, model, data, context=None):
        if context is None:
            context = {}
        odoo_url_api, odoo_api_key = self._get_conn_params(cursor, uid, context=context)
        post_sufix = MAPPING_MODELS_POST.get(model, False)
        if hasattr(self.pool.get(model), 'get_mapping_model_post'):
            pnt_erp_id = data.get('pnt_erp_id', False)
            post_sufix = self.pool.get(model).get_mapping_model_post(
                cursor, uid, pnt_erp_id, context=context)
        if post_sufix:
            url_base = '{}{}'.format(odoo_url_api, post_sufix)
            headers = {
                "X-API-Key": odoo_api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            response = requests.post(url_base, json=data, headers=headers, timeout=30)
            if response.status_code in (200, 201):
                data_response = response.json()
                if data_response and 'success' in data_response and \
                        data_response.get('success', False):
                    odoo_id = data_response['data']['odoo_id']
                    return odoo_id, response.text, url_base
            elif response.status_code == 409 and model == 'account.invoice':
                # 409 Conflicto - ERP ID o número de factura duplicado: Actualitzem odoo_id.
                data_response = response.json()
                if data_response and 'success' in data_response and \
                        not data_response.get('success', False) and \
                        data_response.get('error_code', False) == 'DUPLICATE_INVOICE_NUMBER':
                    odoo_id = self.get_odoo_id_by_erp_id_from_odoo(
                        cursor, uid, model, data.get('pnt_erp_id', False))
                    if odoo_id:
                        return odoo_id, False, url_base
                    else:
                        return False, response.text, url_base
            elif (response.status_code == 409 and model == 'account.move'
                  and post_sufix == 'entries' and self._get_profile(context) == 'only_moves'):
                try:
                    conflict = response.json()
                except ValueError:
                    return False, response.text, url_base
                erp_id = data.get('pnt_erp_id')
                if (erp_id and isinstance(conflict, dict)
                        and conflict.get('success') is False
                        and conflict.get('error_code') == 'DUPLICATE_KEY_VALUE'):
                    odoo_id, _ = self.get_odoo_id_by_erp_id_from_odoo(
                        cursor, uid, model, erp_id, return_status=True, context=context)
                    if odoo_id:
                        return odoo_id, False, url_base
                return False, response.text, url_base
            else:
                return False, response.text, url_base
        else:
            raise CreationNotSupportedException(model)
        return False, False, False

    def update_odoo_record(self, cursor, uid, model, odoo_id, erp_id, data, context=None):
        if context is None:
            context = {}
        # TODO: needs an endpoint with PATCH operation to implement this
        odoo_url_api, odoo_api_key = self._get_conn_params(cursor, uid, context=context)
        url_base = '{}{}/{}/{}'.format(
            odoo_url_api, MAPPING_MODELS_PATCH.get(model), odoo_id, erp_id)
        headers = {
            "X-API-Key": odoo_api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        response = requests.patch(url_base, json=data, headers=headers)
        if response.status_code == 200:
            data = response.json()
            if data and 'success' in data and data.get('success', False):
                return True, response.text, url_base
        return False, response.text, url_base

    def exists_in_odoo(self, cursor, uid, model, url_sufix, erp_id, context=None):
        if context is None:
            context = {}
        # if context.get('from_fk_sync') and not MAPPING_MODELS_PATCH.get(model, False):
        #     odoo_id = self.get_odoo_id_by_erp_id(cursor, uid, model, erp_id)
        #     if odoo_id:
        #         return odoo_id, erp_id, {}

        data = self.get_odoo_data(cursor, uid, model, url_sufix, context)
        if not data:
            return False, False, False
        if isinstance(data, list):
            if len(data) == 0:
                return False, False, False
            else:  # we filter by erp_id
                data = [d for d in data if d.get('erp_id', False) == erp_id]
                if len(data) == 0:
                    return False, False, False
                data = data[0]
        metadata = data.get('metadata', [{}])[0]
        return data.get('odoo_id', False), data.get('erp_id', False), metadata

    def get_odoo_data(self, cursor, uid, model, url_sufix, context=None):
        if context is None:
            context = {}
        odoo_url_api, odoo_api_key = self._get_conn_params(cursor, uid, context=context)
        url_base = '{}{}/{}'.format(odoo_url_api, MAPPING_MODELS_GET.get(model), url_sufix)
        headers = {
            "X-API-Key": odoo_api_key,
            "Accept": "application/json",
        }
        response = requests.get(url_base, headers=headers)
        if response.status_code == 200:
            data = response.json()
            if data and 'success' in data and data.get('success', False):
                return data.get('data')
        return False

    def update_odoo_id(self, cursor, uid, model, openerp_id, odoo_id, context=None):
        if context is None:
            context = {}

        str_now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        ids = self.search(cursor, uid, self._mapping_domain(
            cursor, uid, model, openerp_id, context))

        if not ids:
            return self._create_sync_record(
                cursor, uid, model, openerp_id, odoo_id, str_now, context
            )
        else:
            vals, update = self._build_update_vals(
                cursor, uid, ids[0], odoo_id, str_now, context
            )
            if update:
                with Sudo(uid=1, gid=0):
                    self.write(cursor, uid, ids, vals, context=context)

        return True

    def _create_sync_record(self, cursor, uid, model, openerp_id, odoo_id, str_now, context):
        model_id = self.pool.get('ir.model').search(
            cursor, uid, [('model', '=', model)], limit=1
        )[0]

        vals = {
            'model': model_id,
            'res_id': openerp_id,
            'odoo_id': odoo_id,
            'odoo_last_sync_at': str_now,
            'sync_state': context.get('sync_state', 'draft'),
            'sync_profile': self._mapping_profile(cursor, uid, model, openerp_id, context),
        }

        if context.get('update_odoo_created_sync'):
            vals.update({
                'odoo_created_at': str_now,
            })

        if context.get('odoo_last_sync_request'):
            vals.update({
                'odoo_last_sync_request': context['odoo_last_sync_request'],
            })

        if context.get('odoo_last_update_result'):
            vals.update({
                'odoo_last_update_result': context['odoo_last_update_result'],
            })

        if context.get('odoo_last_sync_endpoint'):
            vals.update({
                'odoo_last_sync_endpoint': context['odoo_last_sync_endpoint'],
            })

        with Sudo(uid=1, gid=0):
            return self.create(cursor, uid, vals)

    def _build_update_vals(self, cursor, uid, id, odoo_id, str_now, context):
        vals = {'odoo_id': odoo_id} if odoo_id else {}
        update = False

        if context.get('update_last_sync'):
            vals.update({
                'odoo_last_sync_at': str_now,
            })
            update = True

        if context.get('update_odoo_created_sync'):
            vals.update({
                'odoo_created_at': str_now,
            })
            update = True

        if context.get('update_odoo_updated_sync'):
            vals.update({
                'odoo_updated_at': str_now,
            })
            update = True

        if context.get('odoo_last_update_result'):
            vals['odoo_last_update_result'] = context['odoo_last_update_result']
            update = True

        if context.get('sync_state'):
            vals['sync_state'] = context['sync_state']
            update = True

        if context.get('odoo_last_sync_request'):
            vals.update({
                'odoo_last_sync_request': context['odoo_last_sync_request'],
            })
            update = True

        if context.get('odoo_last_sync_endpoint'):
            vals.update({
                'odoo_last_sync_endpoint': context['odoo_last_sync_endpoint'],
            })
            update = True

        # Case odoo_id change
        sync_record = self.browse(cursor, uid, id)
        if odoo_id and sync_record.odoo_id != odoo_id:
            vals.update({
                'odoo_id': odoo_id,
                'odoo_last_sync_at': str_now,
            })
            update = True

        return vals, update

    def update_erp_id(self, cursor, uid, model, odoo_id, erp_id, context=None):
        if context is None:
            context = {}
        odoo_url_api, odoo_api_key = self._get_conn_params(cursor, uid, context=context)
        url_base = "{}entities/{}/{}/{}".format(
            odoo_url_api, MAPPING_MODELS_ENTITIES.get(model), odoo_id, erp_id
        )
        headers = {
            "X-API-Key": odoo_api_key,
            "Accept": "application/json",
        }
        response = requests.patch(url_base, headers=headers)
        if response.status_code == 200:
            data = response.json()
            if data and 'success' in data and data.get('success', False):
                return True
        print("ERROR UPDATING ERP_ID IN ODOO:", response.status_code, response.text)
        return False

    def get_erp_data(self, cursor, uid, model, erp_id, context=None):
        if context is None:
            context = {}
        rp_obj = self.pool.get(model)
        fields = list(rp_obj.MAPPING_FIELDS_TO_SYNC.keys())
        data = rp_obj.read(cursor, uid, erp_id, fields)
        return data

    def check_update_odoo_data(self, cursor, uid, model, odoo_id, erp_id, context=None):
        if context is None:
            context = {}
        rp_obj = self.pool.get(model)
        # get odoo data
        url_sufix = rp_obj.get_endpoint_suffix(
            cursor, uid, erp_id, context=context
        )
        odoo_data = self.get_odoo_data(cursor, uid, model, url_sufix, context=context)
        odoo_data.pop('odoo_id', None)
        odoo_data.pop('erp_id', None)

        # get erp data
        erp_data = self.get_model_vals_to_sync(
            cursor, uid, model, erp_id, context=context)

        # compare data and if diffent update Odoo
        if odoo_data != erp_data:
            return (model, odoo_id, erp_data)

        return (False, False, False)

    def _get_erp_name(self, cursor, uid, ids, name, args, context=None):
        if context is None:
            context = {}

        result = {}

        special_cases = {
            'account.invoice': 'number',
            'account.invoice.fraccionament': 'codi',
        }
        for sync in self.browse(cursor, uid, ids, context=context):
            erp_name = False
            field_name = 'name'

            if sync.model and sync.res_id:
                try:
                    model_name = sync.model.model
                    if model_name in special_cases:
                        field_name = special_cases[model_name]
                    rp_obj = self.pool.get(model_name)
                    if rp_obj:
                        rec = rp_obj.read(
                            cursor, uid, sync.res_id, [field_name], context=context
                        )
                        erp_name = rec and rec.get(field_name) or False
                except Exception:
                    erp_name = False

            result[sync.id] = erp_name

        return result

    def _compute_url_odoo_record(self, cursor, uid, ids, name, args, context=None):
        """
        Computes the URL to the Odoo record for each sync record.
        - If the model has the method get_endpoint_odoo_record_suffix,
        it will be used to get the suffix of the URL and then concatenated with the base URL.
        - If not, it will return False and the URL cannot be computed.

        url_api: http://odoo_url/api/v1
        given model: account.invoice
        url_result: http://odoo_url/odoo/customer-invoices/160440 for customer invoices

        """
        if context is None:
            context = {}

        result = {}
        odoo_url_api, _ = self._get_conn_params(cursor, uid)
        # get url base
        odoo_url_base = odoo_url_api.split('/api')[0] if '/api' in odoo_url_api else odoo_url_api
        odoo_url_base = '{}/odoo'.format(odoo_url_base)
        for sync in self.browse(cursor, uid, ids, context=context):
            odoo_url_record_suffix = False
            odoo_url_record = False
            if sync.model and sync.res_id and sync.odoo_id:
                try:
                    model_name = sync.model.model
                    model_obj = self.pool.get(model_name)

                    if model_obj and hasattr(model_obj, 'get_endpoint_odoo_record_suffix') \
                            and callable(getattr(model_obj, 'get_endpoint_odoo_record_suffix')):
                        odoo_url_record_suffix = model_obj.get_endpoint_odoo_record_suffix(
                            cursor, uid, sync.res_id, sync.odoo_id)
                    odoo_url_record = '{}{}'.format(odoo_url_base, odoo_url_record_suffix) \
                        if odoo_url_record_suffix else False
                except Exception:
                    odoo_url_record = False
            result[sync.id] = odoo_url_record

        return result

    def get_odoo_id_by_erp_id_from_odoo(
            self, cursor, uid, model, erp_id, return_status=False, context=None):
        # This method is used when we want to get the odoo_id from Odoo using the ERP id,
        # in cases where we don't have the sync record created yet in OpenERP
        odoo_url_api, odoo_api_key = self._get_conn_params(cursor, uid, context=context)
        url_base = '{}entities/{}/{}'.format(
            odoo_url_api, MAPPING_MODELS_GET_ENTITIES.get(model), erp_id)
        headers = {
            "X-API-Key": odoo_api_key,
            "Accept": "application/json",
        }
        request_params = {'headers': headers}
        if model == 'account.move':
            request_params['timeout'] = 30
        try:
            response = requests.get(url_base, **request_params)
        except requests.RequestException:
            if return_status:
                return False, False
            raise
        if response.status_code == 200:
            try:
                data = response.json()
            except ValueError:
                if return_status:
                    return False, False
                raise
            if isinstance(data, dict) and data.get('success'):
                record = data.get('data')
                if not isinstance(record, dict):
                    record = {}
                odoo_id = record.get('odoo_id', False)
                if model == 'account.move':
                    # Older receivers looked up entries without a company filter.
                    company_id = record.get('company_id')
                    valid_identity = (
                        record.get('model') == model and record.get('erp_id') == erp_id
                        and type(company_id) in INTEGER_TYPES and company_id > 0
                        and type(odoo_id) in INTEGER_TYPES and odoo_id > 0
                    )
                    if not valid_identity:
                        odoo_id = False
                if return_status:
                    return odoo_id, bool(odoo_id)
                return odoo_id
        if return_status:
            return False, response.status_code == 404
        return False

    def get_odoo_id_by_erp_id(self, cursor, uid, model, erp_id, context=None):
        sync_ids = self.search(cursor, uid, self._mapping_domain(
            cursor, uid, model, erp_id, context))
        if sync_ids:
            sync = self.browse(cursor, uid, sync_ids[0])
            return sync.odoo_id
        else:
            return False

    def get_erp_id_by_odoo_id(self, cursor, uid, model, odoo_id, context=None):
        profile = self._get_profile(context)
        profiles = [profile, 'shared'] if model == 'account.account' else [profile]
        sync_ids = self.search(cursor, uid, [
            ('model.model', '=', model),
            ('odoo_id', '=', odoo_id),
            ('sync_profile', 'in', profiles),
        ])
        for sync in self.browse(cursor, uid, sync_ids):
            if sync.sync_profile == self._mapping_profile(
                    cursor, uid, model, sync.res_id, context):
                return sync.res_id
        return False

    def format_response(self, data, context=None):
        if isinstance(data, dict):
            return json.dumps(data, ensure_ascii=False, indent=2)
        try:
            data = json.dumps(json.loads(data), ensure_ascii=False, indent=2)
        except Exception:
            pass
        return data

    def common_update_pending_state(self, cursor, uid, id, context=None):
        if not context:
            context = {}
        if is_dry_run(context):
            return False
        if isinstance(id, list):
            id = id[0]
        sync_record = self.browse(cursor, uid, id)
        model_obj = self.pool.get(sync_record.model.model)
        if sync_record.sync_state != 'pending':
            return False

        has_update_pending_state = hasattr(
            model_obj, 'update_pending_state') and \
            callable(getattr(model_obj, 'update_pending_state'))
        if has_update_pending_state:
            if context.get('update_pending_state_sync', False) and \
                    context['update_pending_state_sync']:
                return model_obj.update_pending_state_sync(
                    cursor, uid, sync_record.res_id, context=context)
            return model_obj.update_pending_state(
                cursor, uid, sync_record.res_id, context=context)

        return False

    def retry_sync_record(self, cursor, uid, sync_id, context=None):
        """Retry synchronization using the saved profile, not the screen's profile."""
        if is_dry_run(context):
            return False, False
        record = self.browse(cursor, uid, sync_id)
        if record.sync_profile not in dict(SYNC_PROFILES):
            raise osv.except_osv('Configuration error',
                                 'The synchronization record has no valid saved profile.')
        model = record.model.model
        retry_context = self._clean_context_update_data(cursor, uid, context)
        for key in ('from_fk_sync', 'only_moves', 'only_moves_retry', 'only_moves_cron',
                    'only_moves_manual_load'):
            retry_context.pop(key, None)
        retry_context['sync_profile'] = record.sync_profile
        if record.sync_profile == 'only_moves':
            retry_context.update(only_moves=True, only_moves_retry=True)
        if not self._validate_profile_attempt(
                cursor, uid, model, record.res_id, retry_context):
            return False, False

        if (context or {}).get('is_static'):
            retry_context['odoo_id'] = context.get('odoo_id')
            return self.syncronize_sync(
                cursor, uid, model, 'sync', record.res_id, context=retry_context)
        return self.common_sync_model_create_update(
            cursor, uid, model, 'sync', record.res_id, context=retry_context)

    def poll_payment_order_status_sync(self, cursor, uid, model_name, erp_id, context=None):
        if context is None:
            context = {}
        if is_dry_run(context):
            return False

        odoo_url_api, odoo_api_key = self._get_conn_params(cursor, uid)
        sync_vals = {}

        url_base = '{}payment_orders/{}/status'.format(odoo_url_api, erp_id)
        headers = {
            'X-API-Key': odoo_api_key,
            'Accept': 'application/json',
        }
        response = requests.get(url_base, headers=headers)
        if response.status_code != 200:
            return False

        data = response.json()
        if data and 'success' in data and data.get('success', False) and \
                data.get('data', False) and data['data'].get('status', False):
            if data['data']['status'] == 'done':
                sync_vals.update({'sync_state': 'synced', 'update_last_sync': True})
            elif data['data']['status'] == 'error':
                sync_vals.update({
                    'sync_state': 'error',
                    'update_last_sync': True,
                    'odoo_last_update_result': response.text
                })

        if not sync_vals:
            return False

        odoo_id = data['data']['odoo_id'] if data['data'].get('odoo_id', False) else False
        final_context = context.copy()
        final_context.update(sync_vals)
        self.update_odoo_id(cursor, uid, model_name, erp_id, odoo_id, context=final_context)
        return True

    def _cron_update_pending_state(self, cursor, uid, context=None):
        if context is None:
            context = {}
        if is_dry_run(context):
            return False
        pending_sync_ids = self.search(cursor, uid, [
            ('sync_state', '=', 'pending'),
        ])
        for sync_id in pending_sync_ids:
            self.common_update_pending_state(cursor, uid, sync_id, context=context)

    _columns = {
        'model': fields.many2one('ir.model', 'Model'),
        'res_id': fields.integer('ERP id'),
        'odoo_id': fields.integer('Odoo id'),
        'sync_profile': fields.selection(SYNC_PROFILES, 'Sync profile', required=True),
        # Aquest camp indica la última vegada que hem fet sync amb Odoo (s'hagin modificat o no les dades)  # noqa: E501
        'odoo_last_sync_at': fields.datetime('Odoo last sync at'),
        # Aquests camps indiquen la data de creacio i ultima modificacio al Odoo, no la data d'actualitzció de l'odoo_id a OpenERP  # noqa: E501
        'odoo_created_at': fields.datetime('Odoo created at'),
        'odoo_updated_at': fields.datetime('Odoo updated at'),
        # Resultat de l'error de la última actualització
        'odoo_last_update_result': fields.text('Odoo last update result'),
        'odoo_last_sync_request': fields.text('Odoo last sync request'),
        'odoo_last_sync_endpoint': fields.char('Odoo last sync endpoint', size=512),
        'sync_state': fields.selection([
            ('draft', 'Draft'),
            ('error', 'Error'),
            ('pending', 'Pending'),
            ('pending_manual_act', 'Pending manual action'),
            ('static', 'Static'),
            ('synced', 'Synced'),
            ('synced_with_warning', 'Synced with warning'),
        ], 'Syncronization state', required=True),
        'erp_name': fields.function(
            _get_erp_name,
            type='char',
            size=256,
            string='ERP Name',
            method=True,
            store=False,
        ),
        'odoo_url_record': fields.function(
            _compute_url_odoo_record,
            type='char',
            size=512,
            string='Odoo URL record',
            method=True,
            store=False,
        ),
    }

    _sql_constraints = [
        ('model_res_id_uniq', 'unique (model,res_id,sync_profile)',
         'Model, ERP id and sync profile must be unique.')
    ]

    _defaults = {
        'sync_state': lambda obj, cr, uid, context: 'draft',
        'sync_profile': lambda *a: 'all_in',
    }


OdooSync()
