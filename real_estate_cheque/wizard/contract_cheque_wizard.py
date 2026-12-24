from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError
from odoo.addons.octa_cheque_management.models.common import join_list


class ReContractChequeWizard(models.TransientModel):
    """Papers still covering a contract, and their release before it is cancelled or replaced."""
    _name = 're.contract.cheque.wizard'
    _description = 'Contract Cheques'

    order_id = fields.Many2one('sale.order', string='Contract', required=True, readonly=True, ondelete='cascade')
    partner_id = fields.Many2one(related='order_id.partner_id', string='Customer')
    reason = fields.Text(string='Reason')
    line_ids = fields.One2many('re.contract.cheque.wizard.line', 'wizard_id', string='Cheques', readonly=True)
    blocked_count = fields.Integer(compute='_compute_counts')
    release_count = fields.Integer(compute='_compute_counts')

    @api.depends('line_ids.releasable')
    def _compute_counts(self):
        for wizard in self:
            wizard.release_count = len(wizard.line_ids.filtered('releasable'))
            wizard.blocked_count = len(wizard.line_ids) - wizard.release_count

    @api.model_create_multi
    def create(self, vals_list):
        wizards = super().create(vals_list)
        for wizard in wizards:
            allocations = wizard.order_id._get_open_cheque_allocations()
            wizard.line_ids = [
                Command.create({'allocation_id': allocation.id}) for allocation in allocations.sorted('due_date')]
        return wizards

    def action_release(self):
        """Release every paper in the safe, or nothing when one of them is still outside."""
        self.ensure_one()
        self.env['octa.cheque']._require_group('approver')
        reason = (self.reason or '').strip()
        if not reason:
            raise UserError(_('Write the reason for stopping the coverage.'))
        # the papers may have moved since the screen was opened
        allocations = self.env['octa.cheque.allocation'].browse(self.order_id._get_open_cheque_allocations().ids)
        if not allocations:
            raise UserError(_('There are no open cheques on the contract.'))
        blocked = []
        for allocation in allocations:
            label, releasable, todo = allocation._re_paper_status()
            if not releasable:
                blocked.append('• %s (%s): %s' % (allocation.cheque_id.name, label, todo))
        if blocked:
            raise UserError(_('The coverage cannot be stopped before these cheques are handled:\n%s', '\n'.join(blocked)))
        cheques = allocations.cheque_id
        allocations.action_release(reason=_('Handling of contract %(order)s: %(reason)s', order=self.order_id.name, reason=reason))
        self.order_id.sudo().message_post(
            author_id=self.env.user.partner_id.id,
            body=_('The coverage of %(count)s cheques was stopped (%(cheques)s). Reason: %(reason)s',
                   count=len(cheques), cheques=join_list(self.env, cheques.mapped('name')), reason=reason))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Cheques to Return or Reallocate'),
            'res_model': 'octa.cheque',
            'view_mode': 'list,form',
            'domain': [('id', 'in', cheques.ids)],
        }


class ReContractChequeWizardLine(models.TransientModel):
    _name = 're.contract.cheque.wizard.line'
    _description = 'Contract Cheque Line'

    wizard_id = fields.Many2one('re.contract.cheque.wizard', required=True, ondelete='cascade')
    allocation_id = fields.Many2one('octa.cheque.allocation', required=True, ondelete='cascade')
    currency_id = fields.Many2one(related='allocation_id.currency_id')
    cheque_id = fields.Many2one(related='allocation_id.cheque_id', string='Cheque')
    cheque_number = fields.Char(related='cheque_id.cheque_number', string='Cheque Number')
    cheque_date = fields.Date(related='cheque_id.cheque_date', string='Cheque Date')
    obligation_id = fields.Many2one(related='allocation_id.obligation_id', string='Installment')
    amount = fields.Monetary(related='allocation_id.amount', string='Amount')
    status = fields.Char(string='Position', compute='_compute_status')
    releasable = fields.Boolean(string='Can Be Stopped', compute='_compute_status')
    todo = fields.Text(string='Required', compute='_compute_status')

    @api.depends('allocation_id')
    def _compute_status(self):
        for line in self:
            line.status, line.releasable, line.todo = line.allocation_id._re_paper_status()
