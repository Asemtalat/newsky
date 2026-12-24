from odoo import _, api, fields, models, Command
from odoo.exceptions import ValidationError
from dateutil.relativedelta import relativedelta


class AccountMove(models.Model):
    _inherit = 'account.move'

    is_penalty = fields.Boolean(string='Is Penalty?', copy=False)
    origin_move_id = fields.Many2one('account.move', string='Origin Move', copy=False, index='btree_not_null')
    penalty_move_id = fields.Many2one('account.move', string='Penalty Move', copy=False)
    penalty_move_ids = fields.One2many('account.move', 'origin_move_id', string='Penalties')
    date_due_apply = fields.Boolean(compute="comp_date_due_apply")

    @api.depends('invoice_date_due')
    def comp_date_due_apply(self):
        for rec in self:
            rec.date_due_apply = bool(rec.invoice_date_due) and fields.Date.context_today(rec) > rec.invoice_date_due

    def _get_penalty_quantities(self, config):
        """Number of late days and months, once the grace period is over.

        "Installment Date" counts from the end of the grace period: every day, every complete month.
        "1st Of Month" starts on the 1st of the following month: that day is the first late day, and the month
        that begins is the first late month.
        """
        self.ensure_one()
        today = fields.Date.context_today(self)
        end = self.invoice_date_due + relativedelta(days=config.grace_period)
        if today <= end:
            return 0, 0
        if config.penalty_start == 'month':
            start = end + relativedelta(months=1, day=1)
            if today < start:
                return 0, 0
            return (today - start).days + 1, (today.year - end.year) * 12 + today.month - end.month
        late = relativedelta(today, end)
        return (today - end).days, late.years * 12 + late.months

    def action_apply_penalty(self):
        """Invoice (draft) the penalty of the late installments.

        The penalty is computed on the unpaid amount up to today; what was already invoiced on a posted penalty is
        deducted, so it can be applied again every month. A draft penalty is refreshed.
        """
        for rec in self:
            if rec.state != 'posted' or rec.move_type != 'out_invoice' or rec.is_penalty:
                raise ValidationError(_('Only posted installments can be penalized!'))
            config = self.env['installment.penalty']._get_for_unit(rec.unit_id)
            if not config:
                raise ValidationError(_('No penalty configuration found for this project and phase!'))
            days, months = rec._get_penalty_quantities(config)
            quantity = days if config.penalty_type == 'daily' else months
            penalties = rec.penalty_move_ids.filtered(lambda m: m.move_type == 'out_invoice')
            posted = penalties.filtered(lambda m: m.state == 'posted' and m.payment_state != 'reversed')
            already = sum(posted.mapped('amount_untaxed'))
            total = rec.currency_id.round(quantity * rec.amount_residual * config._get_rate())
            draft = penalties.filtered(lambda m: m.state == 'draft')[:1]
            if rec.currency_id.compare_amounts(total, already) <= 0:
                if draft:
                    draft.invoice_line_ids = [Command.clear()]
                if len(self) == 1:
                    raise ValidationError(_('There is no penalty to charge on this installment today.'))
                continue
            analytic = rec.unit_id.analytic_account_id
            common = {
                'product_id': config.product_id.id,
                'account_id': config.account_id.id,
                'quantity': 1,
                'tax_ids': [Command.clear()],
                'analytic_distribution': {str(analytic.id): 100} if analytic else False,
            }
            unit_label = _('day(s)') if config.penalty_type == 'daily' else _('month(s)')
            lines = [Command.create({
                **common,
                'name': _('Late penalty of %(invoice)s: %(quantity)s %(period)s on %(amount)s',
                          invoice=rec.name, quantity=quantity, period=unit_label,
                          amount=rec.currency_id.format(rec.amount_residual)),
                'price_unit': total,
            })]
            if already:
                lines.append(Command.create({
                    **common, 'name': _('Penalty already invoiced'), 'price_unit': -already}))
            if draft:
                draft.invoice_line_ids = [Command.clear(), *lines]
                rec.penalty_move_id = draft
                continue
            rec.penalty_move_id = self.create({
                'is_penalty': True,
                'move_type': 'out_invoice',
                'partner_id': rec.partner_id.id,
                'journal_id': rec.journal_id.id,
                'currency_id': rec.currency_id.id,
                'unit_id': rec.unit_id.id,
                'sale_order': rec.sale_order.id,
                'invoice_user_id': rec.invoice_user_id.id,
                'team_id': rec.team_id.id,
                'invoice_payment_term_id': False,
                # due when it is charged, not on the date of the late installment
                'invoice_date_due': fields.Date.context_today(rec),
                'pay_type': 'penalties',
                'origin_move_id': rec.id,
                'invoice_line_ids': lines,
            })
