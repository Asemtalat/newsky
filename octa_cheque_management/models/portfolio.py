# -*- coding: utf-8 -*-
"""حافظة شيكات للبنك: تسليم مجموعة شيكات لبنك واحد للتحصيل أو للحفظ فقط، ومتابعة نتيجة كل شيك."""
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError

from .common import engine, in_engine


class OctaChequePortfolio(models.Model):
    _name = 'octa.cheque.portfolio'
    _description = 'Cheque Slip for the Bank'
    _inherit = ['mail.thread']
    _order = 'date desc, id desc'
    _check_company_auto = True

    name = fields.Char(string='Slip No.', default='/', readonly=True, copy=False, index=True)
    company_id = fields.Many2one('res.company', string='Company', required=True, index=True,
                                 default=lambda s: s.env.company)
    kind = fields.Selection([('collection', 'For Collection'), ('safekeeping', 'For Safekeeping Only')], string='Slip Type',
                            default='collection', required=True, tracking=True)
    bank_id = fields.Many2one('res.bank', string='Bank', required=True, tracking=True)
    journal_id = fields.Many2one('account.journal', string='Company Bank Account', required=True,
                                 check_company=True, domain="[('type', '=', 'bank')]", tracking=True)
    date = fields.Date(string='Delivery Date to the Bank', required=True, default=fields.Date.context_today,
                       tracking=True)
    bank_ref = fields.Char(string='Bank Receipt / Document No.', tracking=True)
    state = fields.Selection([
        ('draft', 'Draft'), ('submitted', 'Delivered to Bank'), ('closed', 'Closed'), ('cancelled', 'Cancelled'),
    ], string='Status', default='draft', required=True, tracking=True, index=True)
    line_ids = fields.One2many('octa.cheque.portfolio.line', 'portfolio_id', string='Cheques')
    currency_id = fields.Many2one(related='company_id.currency_id', string='Currency')
    line_count = fields.Integer(string='Number of Cheques', compute='_compute_totals', store=True)
    total_amount = fields.Monetary(string='Total', currency_field='currency_id', compute='_compute_totals',
                                   store=True)
    pending_count = fields.Integer(string='Awaiting Result', compute='_compute_totals', store=True)
    collected_amount = fields.Monetary(string='Collected', currency_field='currency_id', compute='_compute_totals',
                                       store=True)
    rejected_amount = fields.Monetary(string='Rejected', currency_field='currency_id', compute='_compute_totals',
                                      store=True)
    note = fields.Text(string='Notes')
    result_state = fields.Selection([
        ('none', 'No results yet'), ('partial', 'Partial Results'), ('complete', 'Results Complete'),
    ], string='Results Status', compute='_compute_result_state',
        help='Computed from the results of the lines, not a manual status: no result recorded yet, some '
             'cheques have a result and some are still with the bank, or all the cheques are finished. The '
             'main status of the slip stays "Delivered" until all its cheques are finished.')

    @api.depends('state', 'line_ids.state')
    def _compute_result_state(self):
        for rec in self:
            lines = rec.line_ids.filtered(lambda l: l.state != 'removed')
            got = lines.filtered(lambda l: l.state in ('collected', 'rejected', 'withdrawn', 'presented'))
            waiting = lines.filtered(lambda l: l.state in ('pending', 'kept'))
            if rec.state in ('draft', 'cancelled') or not got:
                rec.result_state = 'none'
            elif waiting:
                rec.result_state = 'partial'
            else:
                rec.result_state = 'complete'

    @api.depends('line_ids.state', 'line_ids.amount')
    def _compute_totals(self):
        for rec in self:
            lines = rec.line_ids.filtered(lambda l: l.state != 'removed')
            rec.line_count = len(lines)
            rec.total_amount = sum(lines.mapped('amount'))
            rec.pending_count = len(lines.filtered(lambda l: l.state in ('pending', 'kept')))
            rec.collected_amount = sum(lines.filtered(lambda l: l.state == 'collected').mapped('amount'))
            rec.rejected_amount = sum(lines.filtered(lambda l: l.state == 'rejected').mapped('amount'))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals.get('name') == '/':
                company = self.env['res.company'].browse(vals.get('company_id') or self.env.company.id)
                vals['name'] = self.env['octa.cheque.settings']._sequence_for(
                    'octa.cheque.portfolio', company).next_by_id()
        return super().create(vals_list)

    def unlink(self):
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('A slip that is not a draft cannot be deleted.'))
        return super().unlink()

    # ── الإجراءات ───────────────────────────────────────────────────
    def action_submit(self):
        """تسليم الحافظة للبنك: يُنفَّذ تقديم / حفظ كل شيك داخل معاملة واحدة (كلها أو لا شيء)."""
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('The slip is not a draft.'))
            lines = rec.line_ids.filtered(lambda l: l.state == 'draft')
            if not lines:
                raise UserError(_('Add cheques to the slip first.'))
            cheques = lines.cheque_id
            cheques._lock()
            for line in lines:
                ch = line.cheque_id
                if rec.kind == 'collection':
                    ch._do_present(bank=rec.bank_id, journal=rec.journal_id, date=rec.date,
                                   ref=rec.bank_ref or rec.name, portfolio_line=line)
                    line._mark_submitted('pending', ch.open_attempt_id)
                else:
                    ch._do_bank_keep(bank=rec.bank_id, journal=rec.journal_id, ref=rec.bank_ref or rec.name,
                                     date=rec.date, portfolio_line=line)
                    line._mark_submitted('kept', False)
            with engine():
                rec.sudo().write({'state': 'submitted'})
            rec.message_post(body=_('Slip delivered to bank %(b)s — %(n)s cheques, total %(t)s',
                                    b=rec.bank_id.name, n=len(lines), t=rec.currency_id.format(rec.total_amount)))
        return True

    def action_cancel(self):
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('A slip can be cancelled only while it is a draft; after the delivery the cheques are handled one by one.'))
            rec.state = 'cancelled'
            with engine():
                rec.line_ids.sudo().write({'state': 'removed'})

    def action_open_results_wizard(self):
        self.ensure_one()
        self.env['octa.cheque']._require_group('accountant')
        if self.state != 'submitted':
            raise UserError(_('The results are recorded after the slip is delivered to the bank.'))
        wiz = self.env['octa.cheque.portfolio.result'].create({'portfolio_id': self.id})
        wiz._load_lines()
        return {
            'type': 'ir.actions.act_window', 'name': _('Slip Results'), 'res_model': 'octa.cheque.portfolio.result',
            'res_id': wiz.id, 'view_mode': 'form', 'target': 'new',
        }

    def _refresh_state(self):
        for rec in self:
            if rec.state == 'submitted' and not rec.line_ids.filtered(lambda l: l.state in ('pending', 'kept')):
                with engine():
                    rec.sudo().write({'state': 'closed'})

    def action_open_cheques(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Slip Cheques'), 'res_model': 'octa.cheque',
            'view_mode': 'list,form', 'domain': [('id', 'in', self.line_ids.cheque_id.ids)],
        }


class OctaChequePortfolioLine(models.Model):
    _name = 'octa.cheque.portfolio.line'
    _description = 'Slip Line'
    _order = 'portfolio_id, sequence, id'
    _check_company_auto = True

    portfolio_id = fields.Many2one('octa.cheque.portfolio', required=True, ondelete='cascade', index=True, string='Bank Slip')
    company_id = fields.Many2one(related='portfolio_id.company_id', store=True, index=True)
    sequence = fields.Integer(default=10, string='Sequence')
    cheque_id = fields.Many2one('octa.cheque', string='Cheque', required=True, ondelete='restrict', index=True,
                                check_company=True)
    partner_id = fields.Many2one(related='cheque_id.partner_id', store=True, string='Customer')
    cheque_number = fields.Char(related='cheque_id.cheque_number', string='Cheque Number')
    cheque_date = fields.Date(related='cheque_id.cheque_date', string='Cheque Date')
    amount = fields.Monetary(related='cheque_id.amount', currency_field='currency_id', store=True)
    currency_id = fields.Many2one(related='cheque_id.currency_id', store=True)
    state = fields.Selection([
        ('draft', 'In a Draft'), ('pending', 'Collection Entry'), ('kept', 'Kept at the Bank'), ('presented', 'Presented in another slip'),
        ('collected', 'Collected'), ('rejected', 'Rejected'), ('withdrawn', 'Withdrawn'), ('removed', 'Excluded'),
    ], string='Status', default='draft', required=True, index=True)
    attempt_id = fields.Many2one('octa.cheque.attempt', string='Collection Attempt', copy=False)
    result_date = fields.Date(string='Result Date', copy=False)

    _open_line_unique = models.UniqueIndex(
        "(cheque_id) WHERE state IN ('draft', 'pending')",
        'The cheque is included in another open slip (draft or under collection).')

    @api.constrains('cheque_id', 'portfolio_id')
    def _check_cheque(self):
        for rec in self:
            ch, pf = rec.cheque_id, rec.portfolio_id
            if rec.state != 'draft':
                continue
            if ch.direction != 'in' or ch.purpose != 'payment' or ch.state not in ('open', 'rejected'):
                raise ValidationError(_('Cheque %s cannot be added to a slip (incoming / settlement / open or rejected only).', ch.name))
            at_company = ch.custody_type == 'company'
            in_safekeeping = (ch.custody_type == 'bank' and ch.bank_position == 'safekeeping'
                              and ch.custody_bank_id == pf.bank_id)
            if pf.kind == 'safekeeping' and not at_company:
                raise ValidationError(_('Cheque %s is not in the custody of the company.', ch.name))
            if pf.kind == 'collection' and not (at_company or in_safekeeping):
                raise ValidationError(_('Cheque %(n)s is neither in the custody of the company nor kept at the same bank (%(p)s).',
                                        n=ch.name, p=ch._place_text()))
            if pf.kind == 'collection' and ch.cheque_date and ch.cheque_date > pf.date:
                raise ValidationError(_(
                    'Cheque %(n)s is dated %(d)s, after the date of the slip; a post-dated cheque is kept at the bank and is not presented for collection before its date.',
                    n=ch.name, d=ch.cheque_date))
            if ch.withdrawal_state == 'requested':
                raise ValidationError(_('Cheque %s has a withdrawal request.', ch.name))
            if ch.company_id != pf.company_id:
                raise ValidationError(_('Cheque %s belongs to a different company.', ch.name))

    def write(self, vals):
        if not in_engine():
            if set(vals) - {'sequence'}:
                for rec in self:
                    if rec.portfolio_id.state != 'draft' or rec.state != 'draft':
                        raise UserError(_('After the delivery, the slip lines change from the cheque results only.'))
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.portfolio_id.state != 'draft' and not in_engine():
                raise UserError(_('A line of a slip delivered to the bank cannot be deleted.'))
        return super().unlink()

    # ── تُستدعى من محرك الشيك ────────────────────────────────────────
    def _mark_submitted(self, state, attempt):
        with engine():
            self.sudo().write({'state': state, 'attempt_id': attempt.id if attempt else False})

    def _mark_withdrawn(self):
        with engine():
            self.sudo().write({'state': 'withdrawn', 'result_date': fields.Date.context_today(self)})
        self.portfolio_id._refresh_state()

    def _mark_result(self, result, attempt):
        date = fields.Date.context_today(self)
        if result != 'presented' and attempt and attempt.result_date:
            date = attempt.result_date
        with engine():
            self.sudo().write({'state': result, 'result_date': date})
        self.portfolio_id._refresh_state()


class OctaChequePortfolioResult(models.TransientModel):
    """تسجيل نتائج مجموعة شيكات من حافظة دفعة واحدة. كل سطر ينفَّذ بنفس إجراء الشيك المنفرد."""
    _name = 'octa.cheque.portfolio.result'
    _description = 'Slip Results'

    portfolio_id = fields.Many2one('octa.cheque.portfolio', required=True, ondelete='cascade', string='Bank Slip')
    default_date = fields.Date(string='Result Date', default=fields.Date.context_today, required=True)
    line_ids = fields.One2many('octa.cheque.portfolio.result.line', 'wizard_id', string='Cheques')

    def _load_lines(self):
        self.ensure_one()
        cmds = []
        for line in self.portfolio_id.line_ids.filtered(lambda l: l.state == 'pending'):
            cmds.append((0, 0, {'line_id': line.id}))
        self.write({'line_ids': cmds})

    def action_apply(self):
        self.ensure_one()
        self.env['octa.cheque']._require_group('accountant')
        done = 0
        for wl in self.line_ids:
            if wl.result == 'none':
                continue
            ch = wl.line_id.cheque_id
            date = wl.date or self.default_date
            if wl.result == 'collected':
                ch._do_collect(date=date, ref=wl.bank_ref or '', fees=wl.fees)
            else:
                ch._do_reject(date=date, ref=wl.bank_ref or '', reason_id=wl.reason_id,
                              reason_text=wl.reason_text, fees=wl.fees)
            done += 1
        if not done:
            raise UserError(_('You did not set a result for any cheque.'))
        return {'type': 'ir.actions.act_window_close'}


class OctaChequePortfolioResultLine(models.TransientModel):
    _name = 'octa.cheque.portfolio.result.line'
    _description = 'Slip Result Line'

    wizard_id = fields.Many2one('octa.cheque.portfolio.result', required=True, ondelete='cascade', string='Wizard')
    line_id = fields.Many2one('octa.cheque.portfolio.line', required=True, string='Slip Line')
    cheque_id = fields.Many2one(related='line_id.cheque_id')
    amount = fields.Monetary(related='line_id.amount', currency_field='currency_id')
    currency_id = fields.Many2one(related='line_id.currency_id')
    result = fields.Selection([('none', 'None'), ('collected', 'Collected'), ('rejected', 'Rejected')],
                              string='Result', default='none', required=True)
    date = fields.Date(string='Result Date')
    bank_ref = fields.Char(string='Bank Reference')
    reason_id = fields.Many2one('octa.cheque.reject.reason', string='Rejection Category')
    reason_text = fields.Text(string='Rejection reason (as received from the bank)')
    fees = fields.Monetary(string='Charges', currency_field='currency_id')
