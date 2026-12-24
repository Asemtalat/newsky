# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError

from .common import engine, in_engine, norm_number, field_labels

MAX_LEAVES = 1000

LEAF_STATES = [
    ('available', 'Available'), ('reserved', 'Reserved'), ('written', 'Written'), ('signed', 'Signed'),
    ('delivered', 'Delivered'), ('cashed', 'Cashed'), ('damaged', 'Damaged'), ('cancelled', 'Cancelled'),
]
# الانتقالات المسموحة للورقة (الفاصل: لا عودة من تالفة / ملغاة / مصروفة)
LEAF_FLOW = {
    'available': {'reserved', 'damaged', 'cancelled'},
    'reserved': {'available', 'written', 'signed', 'delivered', 'damaged', 'cancelled'},
    'written': {'signed', 'delivered', 'damaged', 'cancelled'},
    'signed': {'delivered', 'damaged', 'cancelled'},
    'delivered': {'cashed', 'cancelled', 'damaged'},     # بعد التسليم: صرف، أو رد المورد للأصل فتُلغى / تُتلف
    'cashed': set(),
    'damaged': set(),
    'cancelled': set(),
}


class OctaChequeBook(models.Model):
    _name = 'octa.cheque.book'
    _description = 'Company Cheque Book'
    _inherit = ['mail.thread']
    _order = 'id desc'
    _check_company_auto = True

    name = fields.Char(string='Name', compute='_compute_name', store=True)
    company_id = fields.Many2one('res.company', string='Company', required=True, default=lambda s: s.env.company)
    journal_id = fields.Many2one('account.journal', string='Bank Account (journal)', required=True,
                                 check_company=True, domain="[('type', '=', 'bank')]", tracking=True)
    bank_id = fields.Many2one('res.bank', string='Bank', required=True, tracking=True)
    account_no = fields.Char(string='Account Number', groups='octa_cheque_management.group_cheque_accountant,'
                                                        'octa_cheque_management.group_cheque_manager')
    currency_id = fields.Many2one('res.currency', string='Currency', required=True,
                                  default=lambda s: s.env.company.currency_id)
    number_from = fields.Char(string='From Number', required=True, tracking=True)
    number_to = fields.Char(string='To Number', required=True, tracking=True)
    responsible_id = fields.Many2one('res.users', string='Custody Officer', tracking=True)
    state = fields.Selection([('draft', 'Draft'), ('active', 'Active'), ('closed', 'Closed')], default='draft',
                             string='Status', tracking=True)
    leaf_ids = fields.One2many('octa.cheque.leaf', 'book_id', string='Cheques')
    leaf_count = fields.Integer(compute='_compute_leaf_counts', string='Number of Cheques')
    available_count = fields.Integer(string='Available', compute='_compute_leaf_counts')
    used_count = fields.Integer(string='Used', compute='_compute_leaf_counts')
    note = fields.Text(string='Notes')

    @api.depends('bank_id', 'number_from', 'number_to')
    def _compute_name(self):
        for rec in self:
            rec.name = '%s [%s - %s]' % (rec.bank_id.name or '', rec.number_from or '', rec.number_to or '')

    @api.depends('leaf_ids.state')
    def _compute_leaf_counts(self):
        for rec in self:
            rec.leaf_count = len(rec.leaf_ids)
            rec.available_count = len(rec.leaf_ids.filtered(lambda l: l.state == 'available'))
            rec.used_count = len(rec.leaf_ids.filtered(lambda l: l.state in ('reserved', 'written', 'signed',
                                                                              'delivered', 'cashed')))

    @api.constrains('number_from', 'number_to', 'journal_id', 'company_id')
    def _check_range(self):
        for rec in self:
            f, t = (rec.number_from or '').strip(), (rec.number_to or '').strip()
            if not (f.isdigit() and t.isdigit()):
                raise ValidationError(_('Cheque book numbers must contain digits only (leading zeros are kept).'))
            if int(t) < int(f):
                raise ValidationError(_('"To number" must be greater than or equal to "From number".'))
            if int(t) - int(f) + 1 > MAX_LEAVES:
                raise ValidationError(_('A cheque book cannot have more than %s leaves.', MAX_LEAVES))
            if len(f) != len(t):
                raise ValidationError(_('"From" and "To" must have the same number of digits (to keep the leading zeros).'))
            clash = self.search([('id', '!=', rec.id), ('company_id', '=', rec.company_id.id),
                                 ('journal_id', '=', rec.journal_id.id), ('state', '!=', 'closed')])
            for other in clash:
                if len(other.number_from) == len(f) and not (int(t) < int(other.number_from)
                                                             or int(f) > int(other.number_to)):
                    raise ValidationError(_('The number range overlaps with cheque book %s on the same account.', other.name))

    def action_activate(self):
        self._require_manager()
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('The cheque book is already active.'))
            width = len(rec.number_from)
            leaves = [{'book_id': rec.id, 'number': str(n).zfill(width)}
                      for n in range(int(rec.number_from), int(rec.number_to) + 1)]
            with engine():
                self.env['octa.cheque.leaf'].sudo().create(leaves)
            rec.state = 'active'

    def action_close(self):
        self._require_manager()
        for rec in self:
            if rec.leaf_ids.filtered(lambda l: l.state in ('reserved', 'written', 'signed', 'delivered')):
                raise UserError(_('Some leaves are in use; finish their cheques before closing the cheque book.'))
            rec.state = 'closed'

    def _require_manager(self):
        self.env['octa.cheque']._require_group('manager')

    def unlink(self):
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('An active cheque book cannot be deleted.'))
        return super().unlink()


class OctaChequeLeaf(models.Model):
    _name = 'octa.cheque.leaf'
    _description = 'Leaf of the Company Cheque Book'
    _order = 'book_id, number'
    _rec_name = 'number'

    book_id = fields.Many2one('octa.cheque.book', string='Cheque Book', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='book_id.company_id', store=True, index=True)
    number = fields.Char(string='Leaf Number', required=True, index=True)
    state = fields.Selection(LEAF_STATES, string='Status', default='available', required=True, index=True)
    cheque_ids = fields.One2many('octa.cheque', 'leaf_id', string='Cheques')
    cheque_id = fields.Many2one('octa.cheque', string='Cheque', compute='_compute_cheque')
    state_reason = fields.Char(string='Damage / Cancellation Reason')

    _number_unique = models.Constraint('UNIQUE(book_id, number)', 'The leaf number is repeated in the cheque book.')

    @api.depends('cheque_ids')
    def _compute_cheque(self):
        for rec in self:
            rec.cheque_id = rec.cheque_ids[:1]

    @api.depends('number', 'book_id')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = '%s / %s' % (rec.book_id.bank_id.name or '', rec.number)

    def write(self, vals):
        if not in_engine() and ('state' in vals or 'number' in vals or 'book_id' in vals):
            raise UserError(_('The status of the leaf changes from the cheque actions or the leaf buttons only.'))
        return super().write(vals)

    def unlink(self):
        if not in_engine():
            raise UserError(_('The leaves of a cheque book cannot be deleted.'))
        return super().unlink()

    # ── حجز ذري: UPDATE شرطي يمنع الحجز المزدوج عند التزامن ─────────────
    def _reserve(self):
        self.ensure_one()
        self.env.cr.execute(
            "UPDATE octa_cheque_leaf SET state = 'reserved' WHERE id = %s AND state = 'available' RETURNING id",
            (self.id,))
        if not self.env.cr.fetchone():
            self.invalidate_recordset(['state'])
            raise UserError(_('Leaf %s is not available (status: %s).', self.number,
                              field_labels(self.env, self._name, 'state').get(self.state, self.state)))
        self.invalidate_recordset(['state'])

    def _set_state(self, new_state, reason=None):
        for rec in self:
            if new_state == rec.state:
                continue
            if new_state not in LEAF_FLOW.get(rec.state, set()):
                raise UserError(_('Transition not allowed for cheque %(n)s: from "%(a)s" to "%(b)s".',
                                  n=rec.number, a=field_labels(self.env, self._name, 'state')[rec.state], b=field_labels(self.env, self._name, 'state')[new_state]))
            with engine():
                rec.sudo().write({'state': new_state, 'state_reason': reason or rec.state_reason})

    def _undo_cashed(self, reason=None):
        """تصحيح تأكيد صرف سُجّل بالخطأ: الورقة ما زالت لدى المستفيد ولم تُصرف. المسار الوحيد للخروج من «مصروفة»."""
        for rec in self:
            if rec.state != 'cashed':
                continue
            with engine():
                rec.sudo().write({'state': 'delivered', 'state_reason': reason or rec.state_reason})

    def _release_if_unused(self):
        for rec in self.exists():
            if rec.state == 'reserved' and not rec.cheque_ids:
                rec._set_state('available')

    def action_mark_damaged(self):
        self.ensure_one()
        self.env['octa.cheque']._require_group('accountant')
        return {
            'type': 'ir.actions.act_window', 'name': _('Destroy a Leaf'), 'res_model': 'octa.cheque.leaf.wizard',
            'view_mode': 'form', 'target': 'new', 'context': {'default_leaf_id': self.id},
        }


class OctaChequeLeafWizard(models.TransientModel):
    _name = 'octa.cheque.leaf.wizard'
    _description = 'Destroy / cancel a leaf'

    leaf_id = fields.Many2one('octa.cheque.leaf', required=True, string='Cheque Leaf')
    kind = fields.Selection([('damaged', 'Damaged'), ('cancelled', 'Cancelled')], default='damaged', required=True,
                            string='Type')
    reason = fields.Char(string='Reason', required=True)

    def action_confirm(self):
        self.ensure_one()
        self.env['octa.cheque']._require_group('accountant')
        leaf = self.leaf_id
        if leaf.state in ('delivered', 'cashed'):
            raise UserError(_('A leaf that was already delivered cannot be destroyed/cancelled. Use the Returned by Vendor action of the cheque.'))
        if leaf.cheque_ids and leaf.cheque_ids[:1].state not in ('cancelled',):
            raise UserError(_('The leaf is linked to cheque %s; cancel the cheque from its form.', leaf.cheque_ids[:1].name))
        leaf._set_state(self.kind, self.reason)
        return {'type': 'ir.actions.act_window_close'}
