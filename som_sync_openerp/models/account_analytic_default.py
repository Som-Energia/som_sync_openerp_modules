from osv import fields, osv


class AccountAnalyticDefault(osv.osv):
    _inherit = 'account.analytic.default'

    _columns = {
        'access_tariff_id': fields.many2one(
            'giscedata.polissa.tarifa', 'Access Tariff',
            ondelete='restrict',
            help='Applies only when exporting electricity invoice entries with only_moves.',
        ),
    }

    @classmethod
    def domain_get(cls, **kwargs):
        domain = super(AccountAnalyticDefault, cls).domain_get(**kwargs)
        tariff_id = kwargs.get('access_tariff_id')
        if tariff_id:
            domain += ['|', ('access_tariff_id', '=', tariff_id)]
        domain.append(('access_tariff_id', '=', False))
        return domain

    @classmethod
    def best_index_get(cls, rule):
        index = super(AccountAnalyticDefault, cls).best_index_get(rule)
        return index + int(bool(rule.access_tariff_id))


AccountAnalyticDefault()
