from odoo import _, api, fields, models

from odoo.addons.octa_cheque_management.models.common import engine


class OctaCheque(models.Model):
    _inherit = 'octa.cheque'

    re_project_ids = fields.Many2many(
        'real.estate.project', string='Projects', compute='_compute_re_links', search='_search_re_project_ids')
    re_unit_ids = fields.Many2many(
        'product.template', string='Units', compute='_compute_re_links', search='_search_re_unit_ids')

    @api.depends('allocation_ids.obligation_id.re_project_id', 'allocation_ids.obligation_id.re_unit_id')
    def _compute_re_links(self):
        for cheque in self:
            obligations = cheque.allocation_ids.obligation_id
            cheque.re_project_ids = obligations.re_project_id
            cheque.re_unit_ids = obligations.re_unit_id

    def _search_re_project_ids(self, operator, value):
        return [('allocation_ids.obligation_id.re_project_id', operator, value)]

    def _search_re_unit_ids(self, operator, value):
        return [('allocation_ids.obligation_id.re_unit_id', operator, value)]

    def _acc_create_payment(self, *, alloc=None, **kwargs):
        """Collections of an installment show on the contract and carry its unit and analytic account."""
        payment = super()._acc_create_payment(alloc=alloc, **kwargs)
        line = alloc.obligation_id.re_line_id if alloc else False
        if line:
            with engine():
                payment.write({
                    'so_id': line.order_id.id,
                    'offer_id': line.order_id.id,
                    'pay_type': line.pay_type,
                    'install_id': line.install_inv_id.id,
                    'analytic_account_id': line.order_id.unit_id.analytic_account_id.id,
                })
                payment._apply_analytic_account()
        return payment

    # ---- dashboard filter
    @api.model
    def _dashboard_extra_filters(self):
        filters = super()._dashboard_extra_filters()
        groups = self.env['octa.cheque.obligation']._read_group(
            [('re_project_id', '!=', False), ('company_id', 'in', self.env.companies.ids)], ['re_project_id'])
        if groups:
            filters.append({
                'key': 're_project_id',
                'label': _('Project'),
                'options': [{'id': project.id, 'name': project.sudo().display_name} for project, in groups],
                'note': _('A cheque that covers units of more than one project appears with its full amount in each project.'),
            })
        return filters

    @api.model
    def _dashboard_extra_domain(self, filters):
        domain = super()._dashboard_extra_domain(filters)
        if filters.get('re_project_id'):
            domain = domain + [('re_project_ids', 'in', [int(filters['re_project_id'])])]
        return domain


class OctaChequeReportWizard(models.TransientModel):
    _inherit = 'octa.cheque.report.wizard'

    re_project_id = fields.Many2one('real.estate.project', string='Project')

    def _extra_cheque_domain(self):
        domain = super()._extra_cheque_domain()
        return domain + [('re_project_ids', 'in', self.re_project_id.ids)] if self.re_project_id else domain

    def _extra_obligation_domain(self):
        domain = super()._extra_obligation_domain()
        return domain + [('re_project_id', '=', self.re_project_id.id)] if self.re_project_id else domain

    def _filters_text(self):
        text = super()._filters_text()
        return '%s — %s' % (text, _('Project: %s', self.re_project_id.display_name)) if self.re_project_id else text
