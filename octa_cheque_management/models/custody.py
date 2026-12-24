# -*- coding: utf-8 -*-
"""العهدة: نقل الشيكات بين المواقع/الأمناء (إرسال ← استلام) والجرد الدوري للموقع."""
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError

from .common import engine, in_engine, join_list


class OctaChequeCustody(models.Model):
    _inherit = 'octa.cheque'

    def _do_transfer_send(self, transfer):
        self._require_group('accountant', 'custodian')
        self._guard('transfer_out', require={'custody_type': ('company',), 'withdrawal_state': ('none',)})
        for rec in self:
            if rec.location_id != transfer.from_location_id:
                raise UserError(_('Cheque %(n)s is not at the sending location "%(l)s" (it is at: %(p)s).',
                                  n=rec.name, l=transfer.from_location_id.name, p=rec._place_text()))
            if rec.open_attempt_id:
                raise UserError(_('Cheque %s is under collection.', rec.name))
            before = rec._snapshot()
            rec._engine_write({'custody_type': 'transit', 'location_id': False, 'holder_id': False,
                               'custody_since': fields.Datetime.now()})
            rec._log('custody_sent', '', before=before, ref=transfer.name,
                     note=_('To %s', transfer.to_location_id.name))

    def _do_transfer_receive(self, transfer, location, holder):
        self._require_group('accountant', 'custodian')
        self._lock()
        for rec in self:
            if rec.custody_type != 'transit':
                raise UserError(_('Cheque %s is not in transit.', rec.name))
            before = rec._snapshot()
            rec._engine_write({'custody_type': 'company', 'location_id': location.id,
                               'holder_id': (holder or location.responsible_id or self.env.user).id,
                               'custody_since': fields.Datetime.now()})
            if rec.follow_up == 'dispute' and rec._is_missing_transfer_note(transfer):
                rec._engine_write({'follow_up': 'none', 'follow_up_note': False})
            rec._log('custody_received', '', before=before, ref=transfer.name)

    def _do_transfer_cancel(self, transfer, reason=''):
        self._require_group('accountant', 'custodian')
        self._lock()
        for rec in self:
            if rec.custody_type != 'transit':
                continue
            before = rec._snapshot()
            rec._engine_write({'custody_type': 'company', 'location_id': transfer.from_location_id.id,
                               'holder_id': (transfer.from_holder_id or self.env.user).id,
                               'custody_since': fields.Datetime.now()})
            rec._log('custody_cancelled', reason, before=before, ref=transfer.name)

    @api.model
    def _missing_transfer_note(self, transfer):
        return _('Transfer: not received in %s', transfer.name)[:200]

    def _is_missing_transfer_note(self, transfer):
        """Whether the follow-up is the automatic one of this transfer (it may have been written in another language)."""
        return any(self.follow_up_note == self.with_context(lang=code)._missing_transfer_note(transfer)
                   for code, _name in self.env['res.lang'].get_installed())

    def _do_transfer_missing(self, transfer):
        for rec in self:
            before = rec._snapshot()
            rec._engine_write({'follow_up': 'dispute',
                               'follow_up_note': self._missing_transfer_note(transfer)})
            rec._log('dispute', _('Not received at the receiving location in %s', transfer.name), before=before,
                     ref=transfer.name)


class OctaChequeTransfer(models.Model):
    _name = 'octa.cheque.transfer'
    _description = 'Cheque Custody Transfer'
    _inherit = ['mail.thread']
    _order = 'date desc, id desc'
    _check_company_auto = True

    name = fields.Char(string='Transfer No.', default='/', readonly=True, copy=False, index=True)
    company_id = fields.Many2one('res.company', string='Company', required=True, index=True,
                                 default=lambda s: s.env.company)
    date = fields.Date(string='Date', required=True, default=fields.Date.context_today, tracking=True)
    from_location_id = fields.Many2one('octa.cheque.location', string='From Location', required=True,
                                       check_company=True, tracking=True)
    to_location_id = fields.Many2one('octa.cheque.location', string='To Location', required=True,
                                     check_company=True, tracking=True)
    from_holder_id = fields.Many2one('res.users', string='Sender', default=lambda s: s.env.user)
    to_holder_id = fields.Many2one('res.users', string='Receiver', tracking=True)
    state = fields.Selection([
        ('draft', 'Draft'), ('sent', 'In Transit'), ('partial', 'Partial Receipt'), ('received', 'Received'),
        ('cancelled', 'Cancelled'),
    ], string='Status', default='draft', required=True, tracking=True, index=True)
    line_ids = fields.One2many('octa.cheque.transfer.line', 'transfer_id', string='Cheques')
    line_count = fields.Integer(compute='_compute_totals', store=True, string='Number of Cheques')
    total_amount = fields.Monetary(string='Total', currency_field='currency_id', compute='_compute_totals',
                                   store=True)
    currency_id = fields.Many2one(related='company_id.currency_id', string='Currency')
    sent_date = fields.Datetime(string='Sending Time', readonly=True, copy=False)
    received_date = fields.Datetime(string='Receipt Time', readonly=True, copy=False)
    received_by_id = fields.Many2one('res.users', string='Received by', readonly=True, copy=False)
    note = fields.Text(string='Notes')

    @api.depends('line_ids.amount', 'line_ids.state')
    def _compute_totals(self):
        for rec in self:
            lines = rec.line_ids.filtered(lambda l: l.state != 'cancelled')
            rec.line_count = len(lines)
            rec.total_amount = sum(lines.mapped('amount'))

    @api.onchange('to_location_id')
    def _onchange_to_location(self):
        if self.to_location_id.responsible_id:
            self.to_holder_id = self.to_location_id.responsible_id

    @api.constrains('from_location_id', 'to_location_id')
    def _check_locations(self):
        for rec in self:
            if rec.from_location_id == rec.to_location_id:
                raise ValidationError(_('The sending and receiving locations must be different.'))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals.get('name') == '/':
                company = self.env['res.company'].browse(vals.get('company_id') or self.env.company.id)
                vals['name'] = self.env['octa.cheque.settings']._sequence_for(
                    'octa.cheque.transfer', company).next_by_id()
        return super().create(vals_list)

    def unlink(self):
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('A transfer cannot be deleted after it is sent.'))
        return super().unlink()

    # ── الإجراءات ───────────────────────────────────────────────────
    def action_send(self):
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('The transfer is not a draft.'))
            lines = rec.line_ids
            if not lines:
                raise UserError(_('Add cheques to transfer.'))
            lines.cheque_id._do_transfer_send(rec)
            with engine():
                lines.sudo().write({'state': 'pending'})
                rec.sudo().write({'state': 'sent', 'sent_date': fields.Datetime.now()})
            rec.message_post(body=_('%s cheques sent from %s to %s', len(lines), rec.from_location_id.name,
                                    rec.to_location_id.name))
        return True

    def action_open_receive_wizard(self):
        self.ensure_one()
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        if self.state not in ('sent',):
            raise UserError(_('Only a transfer "In transit" can be received.'))
        wiz = self.env['octa.cheque.transfer.receive'].create({'transfer_id': self.id})
        wiz.write({'line_ids': [(0, 0, {'line_id': l.id}) for l in self.line_ids.filtered(
            lambda x: x.state == 'pending')]})
        return {'type': 'ir.actions.act_window', 'name': _('Custody Receipt'),
                'res_model': 'octa.cheque.transfer.receive', 'res_id': wiz.id, 'view_mode': 'form',
                'target': 'new'}

    def action_cancel_transfer(self):
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        for rec in self:
            if rec.state == 'draft':
                rec.state = 'cancelled'
                continue
            if rec.state != 'sent':
                raise UserError(_('Only a draft or in-transit transfer can be cancelled.'))
            pending = rec.line_ids.filtered(lambda l: l.state == 'pending')
            pending.cheque_id._do_transfer_cancel(rec, reason=_('Cancel Transfer'))
            with engine():
                pending.sudo().write({'state': 'cancelled'})
                rec.sudo().write({'state': 'cancelled'})

    def _refresh_state(self):
        for rec in self:
            states = set(rec.line_ids.mapped('state'))
            if not rec.line_ids or states & {'pending'}:
                continue
            new = 'received' if states <= {'received', 'cancelled'} else 'partial'
            if rec.state in ('sent', 'partial') and new != rec.state:
                with engine():
                    rec.sudo().write({'state': new})


class OctaChequeTransferLine(models.Model):
    _name = 'octa.cheque.transfer.line'
    _description = 'Custody Transfer Line'
    _check_company_auto = True

    transfer_id = fields.Many2one('octa.cheque.transfer', required=True, ondelete='cascade', index=True, string='Transfer')
    company_id = fields.Many2one(related='transfer_id.company_id', store=True)
    cheque_id = fields.Many2one('octa.cheque', string='Cheque', required=True, ondelete='restrict', index=True,
                                check_company=True)
    partner_id = fields.Many2one(related='cheque_id.partner_id', string='Party')
    cheque_number = fields.Char(related='cheque_id.cheque_number', string='Cheque Number')
    cheque_date = fields.Date(related='cheque_id.cheque_date', string='Cheque Date')
    amount = fields.Monetary(related='cheque_id.amount', currency_field='currency_id', store=True)
    currency_id = fields.Many2one(related='cheque_id.currency_id')
    state = fields.Selection([
        ('draft', 'Draft'), ('pending', 'In Transit'), ('received', 'Received'), ('missing', 'Not Received'),
        ('cancelled', 'Cancelled'),
    ], string='Status', default='draft', required=True, index=True)

    _open_unique = models.UniqueIndex(
        "(cheque_id) WHERE state IN ('draft', 'pending', 'missing')",
        'The cheque is included in another custody transfer that is open or not received.')

    @api.constrains('cheque_id')
    def _check_cheque(self):
        for rec in self:
            ch = rec.cheque_id
            if rec.state != 'draft':
                continue
            if ch.custody_type != 'company' or ch.state not in ('open', 'rejected') or \
                    ch.location_id != rec.transfer_id.from_location_id:
                raise ValidationError(_('Cheque %(n)s is not in the custody of the company at location "%(l)s".',
                                        n=ch.name, l=rec.transfer_id.from_location_id.name))

    def write(self, vals):
        if not in_engine() and set(vals) - {'cheque_id'}:
            raise UserError(_('The status of the transfer line changes with the transfer actions only.'))
        if not in_engine():
            for rec in self:
                if rec.transfer_id.state != 'draft':
                    raise UserError(_('A transfer line cannot be changed after it is sent.'))
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.transfer_id.state != 'draft' and not in_engine():
                raise UserError(_('A transfer line cannot be deleted after it is sent.'))
        return super().unlink()

    # ── معالجة الشيك الذي لم يُستلم ───────────────────────────────────
    def action_found(self):
        """تم العثور عليه: يُستلم في موقع الوجهة."""
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        for rec in self:
            if rec.state != 'missing':
                raise UserError(_('The line is not "Not received".'))
            tr = rec.transfer_id
            rec.cheque_id._do_transfer_receive(tr, tr.to_location_id, tr.to_holder_id)
            with engine():
                rec.sudo().write({'state': 'received'})
            tr._refresh_state()

    def action_not_found(self):
        """تعذّر العثور عليه: يعود لموقع الإرسال كآخر موقع معروف ثم يُسجَّل فقده بسبب."""
        self.env['octa.cheque']._require_group('accountant')
        self.ensure_one()
        if self.state != 'missing':
            raise UserError(_('The line is not "Not received".'))
        tr = self.transfer_id
        self.cheque_id._do_transfer_cancel(tr, reason=_('Not found after the transfer'))
        with engine():
            self.sudo().write({'state': 'cancelled'})
        tr._refresh_state()
        return self.cheque_id.action_open_wizard_key('lost', _('Record Loss / Damage'))


class OctaChequeTransferReceive(models.TransientModel):
    _name = 'octa.cheque.transfer.receive'
    _description = 'Receive custody'

    transfer_id = fields.Many2one('octa.cheque.transfer', required=True, ondelete='cascade', string='Transfer')
    line_ids = fields.One2many('octa.cheque.transfer.receive.line', 'wizard_id', string='Cheques')
    note = fields.Char(string='Receipt Note')

    def action_confirm(self):
        self.ensure_one()
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        tr = self.transfer_id
        if tr.state != 'sent':
            raise UserError(_('The transfer is not "In transit".'))
        user = self.env.user
        st = self.env['octa.cheque.settings'].for_company(tr.company_id)
        if st.segregation_of_duties and tr.from_holder_id == user and not self.env.su:
            raise UserError(_('Separation of duties: the sender cannot confirm the receipt of the custody.'))
        if tr.to_holder_id and tr.to_holder_id != user and not user.has_group(
                'octa_cheque_management.group_cheque_approver'):
            raise UserError(_('The receipt is confirmed by the assigned receiver (%s) or a financial approver.', tr.to_holder_id.name))
        received = self.line_ids.filtered('received').line_id
        missing = self.line_ids.filtered(lambda l: not l.received).line_id
        if not received and not missing:
            raise UserError(_('There are no lines.'))
        for line in received:
            line.cheque_id._do_transfer_receive(tr, tr.to_location_id, tr.to_holder_id or user)
        for line in missing:
            line.cheque_id._do_transfer_missing(tr)
        with engine():
            received.sudo().write({'state': 'received'})
            missing.sudo().write({'state': 'missing'})
            tr.sudo().write({'received_by_id': user.id, 'received_date': fields.Datetime.now()})
        tr._refresh_state()
        tr.message_post(body=_('%(r)s cheques received, %(m)s not received.', r=len(received), m=len(missing)))
        return {'type': 'ir.actions.act_window_close'}


class OctaChequeTransferReceiveLine(models.TransientModel):
    _name = 'octa.cheque.transfer.receive.line'
    _description = 'Custody Receipt Line'

    wizard_id = fields.Many2one('octa.cheque.transfer.receive', required=True, ondelete='cascade', string='Wizard')
    line_id = fields.Many2one('octa.cheque.transfer.line', required=True, string='Transfer Line')
    cheque_id = fields.Many2one(related='line_id.cheque_id')
    amount = fields.Monetary(related='line_id.amount', currency_field='currency_id')
    currency_id = fields.Many2one(related='line_id.currency_id')
    received = fields.Boolean(string='Received', default=True)


# ═══════════════════════════ الجرد ═══════════════════════════════════════
class OctaChequeInventory(models.Model):
    _name = 'octa.cheque.inventory'
    _description = 'Cheque Custody Count'
    _inherit = ['mail.thread']
    _order = 'date desc, id desc'
    _check_company_auto = True

    name = fields.Char(string='Count No.', default='/', readonly=True, copy=False, index=True)
    company_id = fields.Many2one('res.company', string='Company', required=True, index=True,
                                 default=lambda s: s.env.company)
    location_id = fields.Many2one('octa.cheque.location', string='Location', required=True, check_company=True,
                                  tracking=True)
    date = fields.Date(string='Count Date', required=True, default=fields.Date.context_today, tracking=True)
    user_id = fields.Many2one('res.users', string='Counted by', default=lambda s: s.env.user)
    state = fields.Selection([
        ('draft', 'Draft'), ('counting', 'In Progress'), ('closed', 'Closed'), ('cancelled', 'Cancelled'),
    ], string='Status', default='draft', required=True, tracking=True, index=True)
    line_ids = fields.One2many('octa.cheque.inventory.line', 'inventory_id', string='Lines')
    expected_count = fields.Integer(compute='_compute_counts', store=True, string='Expected')
    found_count = fields.Integer(compute='_compute_counts', store=True, string='Found')
    missing_count = fields.Integer(compute='_compute_counts', store=True, string='Missing')
    extra_count = fields.Integer(compute='_compute_counts', store=True, string='Extra')
    note = fields.Text(string='Notes')

    @api.depends('line_ids.state')
    def _compute_counts(self):
        for rec in self:
            st = rec.line_ids.mapped('state')
            rec.expected_count = len(rec.line_ids.filtered(lambda l: l.expected))
            rec.found_count = st.count('found')
            rec.missing_count = st.count('missing') + len(rec.line_ids.filtered(
                lambda l: l.expected and l.state == 'pending'))
            rec.extra_count = st.count('extra')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals.get('name') == '/':
                company = self.env['res.company'].browse(vals.get('company_id') or self.env.company.id)
                vals['name'] = self.env['octa.cheque.settings']._sequence_for(
                    'octa.cheque.inventory', company).next_by_id()
        return super().create(vals_list)

    def unlink(self):
        for rec in self:
            if rec.state not in ('draft', 'cancelled'):
                raise UserError(_('A count that was started or closed cannot be deleted.'))
        return super().unlink()

    def action_start(self):
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('The count has already started.'))
            cheques = self.env['octa.cheque'].search([
                ('company_id', '=', rec.company_id.id), ('custody_type', '=', 'company'),
                ('location_id', '=', rec.location_id.id), ('state', 'in', ('open', 'rejected'))])
            with engine():
                self.env['octa.cheque.inventory.line'].sudo().create(
                    [{'inventory_id': rec.id, 'cheque_id': c.id, 'expected': True} for c in cheques])
                rec.sudo().write({'state': 'counting'})

    def action_open_scan_wizard(self):
        self.ensure_one()
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        if self.state != 'counting':
            raise UserError(_('Start the count first.'))
        wiz = self.env['octa.cheque.inventory.scan'].create({'inventory_id': self.id})
        return {'type': 'ir.actions.act_window', 'name': _('Enter the numbers actually found'),
                'res_model': 'octa.cheque.inventory.scan', 'res_id': wiz.id, 'view_mode': 'form', 'target': 'new'}

    def action_close(self):
        self.env['octa.cheque']._require_group('accountant')
        for rec in self:
            if rec.state != 'counting':
                raise UserError(_('The count is not in progress.'))
            pending = rec.line_ids.filtered(lambda l: l.expected and l.state == 'pending')
            with engine():
                pending.sudo().write({'state': 'missing'})
            for line in rec.line_ids.filtered(lambda l: l.state == 'missing'):
                line.cheque_id._log('inventory_diff', _('Not found in count %(n)s at location %(l)s', n=rec.name,
                                                       l=rec.location_id.name), ref=rec.name)
            for line in rec.line_ids.filtered(lambda l: l.state == 'extra'):
                line.cheque_id._log('inventory_diff', _('Actually found in count %(n)s at location %(l)s while the recorded location is: %(p)s',
                                                       n=rec.name, l=rec.location_id.name,
                                                       p=line.cheque_id._place_text()), ref=rec.name)
            with engine():
                rec.sudo().write({'state': 'closed'})
            rec.message_post(body=_('Count closed: %(f)s found, %(m)s missing, %(e)s extra.',
                                    f=rec.found_count, m=rec.missing_count, e=rec.extra_count))
        return True

    def action_cancel(self):
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        for rec in self:
            if rec.state == 'closed':
                raise UserError(_('A closed count cannot be cancelled.'))
            with engine():
                rec.sudo().write({'state': 'cancelled'})


class OctaChequeInventoryLine(models.Model):
    _name = 'octa.cheque.inventory.line'
    _description = 'Count Line'
    _order = 'inventory_id, id'

    inventory_id = fields.Many2one('octa.cheque.inventory', required=True, ondelete='cascade', index=True, string='Count')
    cheque_id = fields.Many2one('octa.cheque', string='Cheque', required=True, ondelete='restrict')
    expected = fields.Boolean(string='Expected in the System', default=True)
    state = fields.Selection([
        ('pending', 'Not Counted'), ('found', 'Found'), ('missing', 'Missing'), ('extra', 'Extra (recorded elsewhere)'),
    ], string='Result', default='pending', required=True)
    cheque_number = fields.Char(related='cheque_id.cheque_number')
    partner_id = fields.Many2one(related='cheque_id.partner_id')
    amount = fields.Monetary(related='cheque_id.amount', currency_field='currency_id')
    currency_id = fields.Many2one(related='cheque_id.currency_id')
    place_text = fields.Char(related='cheque_id.place_text', string='Recorded Location')
    note = fields.Char(string='Note')

    _cheque_unique = models.Constraint('UNIQUE(inventory_id, cheque_id)', 'A cheque can be listed only once in the count.')

    def action_set_found(self):
        self._set_result('found')

    def action_set_missing(self):
        self._set_result('missing')

    def _set_result(self, state):
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        for rec in self:
            if rec.inventory_id.state != 'counting':
                raise UserError(_('The count is not in progress.'))
            with engine():
                rec.sudo().write({'state': state})

    def write(self, vals):
        if not in_engine() and set(vals) - {'note'}:
            raise UserError(_('The count result is recorded with the "Found / Missing" buttons or by entering the numbers.'))
        return super().write(vals)


class OctaChequeInventoryScan(models.TransientModel):
    _name = 'octa.cheque.inventory.scan'
    _description = 'Enter Count Numbers'

    inventory_id = fields.Many2one('octa.cheque.inventory', required=True, ondelete='cascade', string='Count')
    numbers = fields.Text(string='Numbers of the cheques found (one per line)')
    result_text = fields.Text(string='Result', readonly=True)

    def action_apply(self):
        self.ensure_one()
        self.env['octa.cheque']._require_group('accountant', 'custodian')
        inv = self.inventory_id
        if inv.state != 'counting':
            raise UserError(_('The count is not in progress.'))
        raw = [n.strip() for n in (self.numbers or '').replace(',', '\n').splitlines() if n.strip()]
        if not raw:
            raise UserError(_('Enter at least one cheque number.'))
        found, extra, unknown, ambiguous = 0, 0, [], []
        Cheque = self.env['octa.cheque']
        lines = {l.cheque_id.id: l for l in inv.line_ids}
        for num in raw:
            cheques = Cheque.search([('company_id', '=', inv.company_id.id), ('cheque_number', '=', num),
                                     ('state', 'in', ('open', 'rejected', 'lost'))])
            if not cheques:
                unknown.append(num)
                continue
            if len(cheques) > 1:
                ambiguous.append(num)
                continue
            line = lines.get(cheques.id)
            with engine():
                if line:
                    line.sudo().write({'state': 'found'})
                    found += 1
                else:
                    new = self.env['octa.cheque.inventory.line'].sudo().create({
                        'inventory_id': inv.id, 'cheque_id': cheques.id, 'expected': False, 'state': 'extra'})
                    lines[cheques.id] = new
                    extra += 1
        msg = [_('Found: %s', found), _('Extra (recorded elsewhere): %s', extra)]
        if unknown:
            msg.append(_('Unknown numbers: %s', join_list(self.env, unknown)))
        if ambiguous:
            msg.append(_('Numbers found on more than one cheque (select them manually): %s', join_list(self.env, ambiguous)))
        self.result_text = '\n'.join(msg)
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
                'view_mode': 'form', 'target': 'new'}
