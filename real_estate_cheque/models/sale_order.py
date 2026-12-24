from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.addons.octa_cheque_management.models.common import join_list

# the payment plan is agreed: its installments can be covered with cheques
CONTRACT_STATES = ('down_payment', 'sale', 'cancel_request', 'sales_director_cancel', 'accounting_approve', 'cfo_cancel')
# papers whose story is over: they do not hold the contract back
CLOSED_CHEQUE_STATES = ('collected', 'cashed', 'returned', 'replaced', 'cancelled')


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    re_cheque_ready = fields.Boolean(compute='_compute_re_cheque_ready')
    re_cheque_count = fields.Integer(string='Contract Cheques', compute='_compute_re_cheque_counts')
    re_cheque_rejected_count = fields.Integer(string='Rejected Cheques', compute='_compute_re_cheque_counts')

    @api.depends('unit_id', 'state', 'inv_calc_payment')
    def _compute_re_cheque_ready(self):
        for order in self:
            order.re_cheque_ready = bool(order.unit_id) and order.inv_calc_payment and order.state in CONTRACT_STATES

    def _get_contract_cheques(self):
        """Cheques of the contracts the current user may read."""
        Allocation = self.env['octa.cheque.allocation']
        if not Allocation.has_access('read'):
            return self.env['octa.cheque']
        return Allocation.search([('obligation_id.re_order_id', 'in', self.ids)]).cheque_id

    @api.depends_context('uid')
    def _compute_re_cheque_counts(self):
        for order in self:
            cheques = order._get_contract_cheques() if order.ids else self.env['octa.cheque']
            order.re_cheque_count = len(cheques)
            order.re_cheque_rejected_count = len(cheques.filtered(lambda c: c.state == 'rejected'))

    # ---- obligations
    def _re_cheque_sync(self):
        return self.env['octa.cheque.obligation']._re_sync_lines(self.order_line)

    @api.model
    def _cron_re_cheque_sync(self):
        self.sudo().search([
            ('unit_id', '!=', False), ('inv_calc_payment', '=', True), ('state', 'in', CONTRACT_STATES),
        ])._re_cheque_sync()

    def write(self, vals):
        repoint = self.env['octa.cheque.obligation'].sudo()
        if 'partner_id' in vals:
            changed = self.filtered(lambda o: o.unit_id and o.partner_id.id != vals['partner_id'])
            repoint = repoint.search([('re_order_id', 'in', changed.ids)])
            if repoint.allocation_ids.filtered(lambda a: a.state == 'active'):
                raise UserError(_('The customer of the contract cannot change while cheques are allocated to its installments.'))
        res = super().write(vals)
        if repoint:
            repoint.write({'partner_id': vals['partner_id']})
        if {'state', 'inv_calc_payment'} & set(vals):
            self._re_cheque_sync()
        return res

    # ---- a contract is not closed while the company still holds its cheques
    def _get_open_cheque_allocations(self):
        return self.env['octa.cheque.allocation'].sudo().search([
            ('obligation_id.re_order_id', 'in', self.ids),
            ('state', '=', 'active'),
            ('cheque_id.state', 'not in', CLOSED_CHEQUE_STATES),
        ])

    def _check_no_open_cheques(self):
        for order in self.filtered('unit_id'):
            allocations = order._get_open_cheque_allocations()
            if allocations:
                raise UserError(_(
                    'Contract %(order)s has %(count)s cheques that are not closed yet. Open "Handle Contract '
                    'Cheques" to stop the coverage of the cheques in the safe; those at the bank or rejected are '
                    'handled from the cheque itself first.',
                    order=order.name, count=len(allocations.cheque_id)))
            order.order_line._check_no_pending_receipt()

    def _action_cancel(self):
        self._check_no_open_cheques()
        return super()._action_cancel()

    def confirm_reschedule(self):
        self.filtered('request_reschedule').original_contract_id._check_no_open_cheques()
        return super().confirm_reschedule()

    # ---- buttons
    def action_receive_cheques(self):
        self.ensure_one()
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        if not self.re_cheque_ready:
            raise UserError(_('The contract cheques are received after the down payment and the installment schedule (Calculate Payment).'))
        self._re_cheque_sync()
        Batch = self.env['octa.cheque.receipt.batch']
        # an empty report opened earlier by the same user is used again
        batch = Batch.search([
            ('re_order_id', '=', self.id), ('state', '=', 'draft'), ('line_ids', '=', False),
            ('create_uid', '=', self.env.uid)], limit=1) or Batch.create({
                'partner_id': self.partner_id.id,
                'company_id': self.company_id.id,
                'currency_id': self.currency_id.id,
                're_order_id': self.id,
            })
        return {
            'type': 'ir.actions.act_window',
            'name': _('Receive the cheques of contract %s', self.name),
            'res_model': 'octa.cheque.receipt.batch',
            'res_id': batch.id,
            'view_mode': 'form',
        }

    def action_view_contract_cheques(self):
        self.ensure_one()
        cheques = self._get_contract_cheques()
        if self.env.context.get('rejected_cheques'):
            cheques = cheques.filtered(lambda c: c.state == 'rejected')
        return {
            'type': 'ir.actions.act_window',
            'name': _('Cheques of contract %s', self.name),
            'res_model': 'octa.cheque',
            'view_mode': 'list,form',
            'domain': [('id', 'in', cheques.ids)],
        }

    def action_view_contract_obligations(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Installments coverage of contract %s', self.name),
            'res_model': 'octa.cheque.obligation',
            'view_mode': 'list,form,pivot',
            'domain': [('re_order_id', '=', self.id)],
        }

    def action_process_contract_cheques(self):
        self.ensure_one()
        # created here so that its lines are saved
        wizard = self.env['re.contract.cheque.wizard'].create({'order_id': self.id})
        return {
            'type': 'ir.actions.act_window',
            'name': _('Handle the cheques of contract %s', self.name),
            'res_model': 're.contract.cheque.wizard',
            'res_id': wizard.id,
            'view_mode': 'form',
            'target': 'new',
        }


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    cheque_status = fields.Selection([
        ('none', 'Without a Cheque'), ('partial', 'Partial Coverage'), ('covered', 'Covered by Cheque'),
        ('rejected', 'Rejected Cheque'), ('paid', 'Settled'),
    ], string='Cheques', compute='_compute_cheque_status', groups='octa_cheque_management.group_cheque_reader')

    def _is_cheque_installment(self):
        """Installment of a running contract, after the plan was split to one line per payment."""
        return bool(self) and self._is_unit_line() and not self.recerv_unit and self.order_id.re_cheque_ready

    def _compute_cheque_status(self):
        obligations = self.env['octa.cheque.obligation'].search([('re_line_id', 'in', self.ids)])
        by_line = {obligation.re_line_id.id: obligation for obligation in obligations}
        for line in self:
            obligation = by_line.get(line._origin.id)
            if not obligation or obligation.state == 'cancelled':
                line.cheque_status = False
            elif obligation.state == 'closed':
                line.cheque_status = 'paid'
            elif obligation.rejected_unsettled:
                line.cheque_status = 'rejected'
            elif not obligation.amount_uncovered:
                line.cheque_status = 'covered'
            else:
                line.cheque_status = 'partial' if obligation.coverage_active else 'none'

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        self.env['octa.cheque.obligation']._re_sync_lines(lines)
        return lines

    def _check_no_pending_receipt(self):
        pending = self.env['octa.cheque.receipt.batch.alloc'].sudo().search([
            ('obligation_id.re_line_id', 'in', self.ids), ('line_id.state', 'in', ('suggested', 'entered'))])
        if pending:
            raise UserError(_(
                'Installments of the contract are in a cheque receipt that is not complete (%s): complete the receipt or cancel it first.',
                join_list(self.env, pending.batch_id.mapped('name'))))

    def unlink(self):
        """Recalculating the plan replaces the installments: allowed until one of them has a cheque."""
        obligations = self.env['octa.cheque.obligation'].sudo().search([('re_line_id', 'in', self.ids)])
        if obligations:
            if obligations.allocation_ids:
                raise UserError(_('The installments cannot be recalculated and an installment cannot be deleted after cheques are recorded on it.'))
            self._check_no_pending_receipt()
            self.env['octa.cheque.receipt.batch.alloc'].sudo().search([
                ('obligation_id', 'in', obligations.ids)]).unlink()
            obligations.unlink()
        return super().unlink()
