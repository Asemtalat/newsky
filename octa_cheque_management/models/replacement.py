# -*- coding: utf-8 -*-
"""استبدال شيك بآخر/بعدة شيكات (1→N أو N→1) مع حفظ التخصيصات ومنع الدوران.

القاعدة: يُستبدل «المتبقي اقتصاديًا» فقط؛ أي ما سُدد بديلًا يبقى مسجلًا على الشيك القديم. الشيك القديم يصبح
«مستبدلًا» (حالة نهائية) وتُنقل تخصيصاته غير المسددة إلى الجديد حرفيًا بنفس الالتزامات والمبالغ.
"""
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare

from .common import engine, in_engine, sod_done, join_list


class OctaChequeReplacement(models.Model):
    _name = 'octa.cheque.replacement'
    _description = 'Cheque Replacement'
    _inherit = ['mail.thread']
    _order = 'date desc, id desc'
    _check_company_auto = True

    name = fields.Char(string='Replacement No.', default='/', readonly=True, copy=False, index=True)
    company_id = fields.Many2one('res.company', string='Company', required=True, index=True,
                                 default=lambda s: s.env.company)
    direction = fields.Selection([('in', 'Incoming cheques (customer)'), ('out', 'Outgoing cheques (vendor)')],
                                 string='Direction', required=True, default='in')
    partner_id = fields.Many2one('res.partner', string='Customer / Vendor', required=True, check_company=True,
                                 tracking=True)
    date = fields.Date(string='Replacement Date', required=True, default=fields.Date.context_today, tracking=True)
    reason = fields.Text(string='Replacement Reason', required=True)
    state = fields.Selection([('draft', 'Draft'), ('done', 'Carried Out'), ('cancelled', 'Cancelled')], string='Status',
                             default='draft', required=True, tracking=True, index=True)
    old_cheque_ids = fields.Many2many(
        'octa.cheque', 'octa_cheque_replacement_old_rel', 'replacement_id', 'cheque_id',
        string='Old Cheques', check_company=True,
        domain="[('partner_id', '=', partner_id), ('direction', '=', direction), ('state', 'in', ('open', 'rejected'))]")
    new_line_ids = fields.One2many('octa.cheque.replacement.new', 'replacement_id', string='New Cheques')
    result_new_ids = fields.Many2many('octa.cheque', 'octa_cheque_replacement_result_rel', 'replacement_id',
                                      'cheque_id', string='Resulting Cheques', readonly=True, copy=False)
    currency_id = fields.Many2one('res.currency', string='Currency', compute='_compute_currency', store=True)
    old_amount_total = fields.Monetary(string='Old Amount', currency_field='currency_id',
                                       compute='_compute_totals', store=True)
    old_alt_total = fields.Monetary(string='Settled by Substitute', currency_field='currency_id',
                                    compute='_compute_totals', store=True)
    old_moved_total = fields.Monetary(string='Moved to the New', currency_field='currency_id',
                                      compute='_compute_totals', store=True)
    new_total = fields.Monetary(string='New Amount', currency_field='currency_id', compute='_compute_totals',
                                store=True)
    difference = fields.Monetary(string='Difference (new − moved)', currency_field='currency_id',
                                 compute='_compute_totals', store=True)
    difference_note = fields.Char(string='Difference Decision')

    @api.depends('old_cheque_ids.currency_id')
    def _compute_currency(self):
        for rec in self:
            rec.currency_id = rec.old_cheque_ids[:1].currency_id or rec.company_id.currency_id

    @api.depends('state', 'old_cheque_ids.amount', 'old_cheque_ids.allocation_ids.amount',
                 'old_cheque_ids.allocation_ids.alt_settled_amount', 'old_cheque_ids.allocation_ids.state',
                 'old_cheque_ids.payment_kind', 'old_cheque_ids.unallocated_amount',
                 'new_line_ids.amount', 'new_line_ids.cheque_id')
    def _compute_totals(self):
        for rec in self:
            if rec.state == 'done':
                # الأرقام تُثبَّت لحظة التنفيذ: بعد الاستبدال تتحرر تخصيصات القديم فلو أُعيد الحساب لظهر «المنقول» صفرًا.
                continue
            rec.old_amount_total = sum(rec.old_cheque_ids.mapped('amount'))
            moved, alt = rec._moved_by_obligation()
            rec.old_alt_total = alt
            # الدفعة المقدمة: غير المخصص منها قيمة قائمة تنتقل للشيك الجديد كما هي (ليست «فرقًا» يحتاج قرارًا)
            advance_open = sum(rec.old_cheque_ids.filtered(
                lambda c: c.payment_kind in ('advance', 'direct')).mapped('unallocated_amount'))
            rec.old_moved_total = sum(moved.values()) + advance_open
            rec.new_total = sum(l._effective_amount() for l in rec.new_line_ids)
            rec.difference = rec.new_total - rec.old_moved_total

    def _side(self):
        self.ensure_one()
        return 'receivable' if self.direction == 'in' else 'payable'

    def _moved_by_obligation(self):
        """{obligation: المبلغ المنقول} والمسدد بديلًا الإجمالي، من التخصيصات النشطة للشيكات القديمة."""
        self.ensure_one()
        moved, alt = {}, 0.0
        for al in self.old_cheque_ids.allocation_ids:
            if al.state != 'active' or al.direction != self._side():
                continue
            part = al.amount - al.alt_settled_amount
            alt += al.alt_settled_amount
            if part > 0:
                moved[al.obligation_id] = moved.get(al.obligation_id, 0.0) + part
        return moved, alt

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('name') or vals.get('name') == '/':
                company = self.env['res.company'].browse(vals.get('company_id') or self.env.company.id)
                vals['name'] = self.env['octa.cheque.settings']._sequence_for(
                    'octa.cheque.replacement', company).next_by_id()
        return super().create(vals_list)

    def write(self, vals):
        if not in_engine():
            for rec in self:
                if rec.state != 'draft':
                    raise UserError(_('A replacement that was carried out cannot be changed.'))
        return super().write(vals)

    def unlink(self):
        for rec in self:
            if rec.state == 'done':
                raise UserError(_('A replacement that was carried out cannot be deleted.'))
        return super().unlink()

    # ── اقتراح التوزيع ──────────────────────────────────────────────
    def action_auto_allocate(self):
        """يوزّع المبالغ المنقولة على الشيكات الجديدة بترتيب الاستحقاق ثم تاريخ الشيك (يمكن تعديله يدويًا)."""
        self.env['octa.cheque']._require_group('accountant')
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('The replacement is not a draft.'))
            moved, _alt = rec._moved_by_obligation()
            queue = sorted(moved.items(), key=lambda kv: (kv[0].due_date or fields.Date.today(), kv[0].id))
            rec.new_line_ids.alloc_ids.unlink()
            lines = rec.new_line_ids.sorted(lambda l: (l.cheque_date or fields.Date.today(), l.sequence, l.id))
            qi = [[ob, amt] for ob, amt in queue]
            cmds = []
            for line in lines:
                room = line._effective_amount()
                for item in qi:
                    if room <= 0:
                        break
                    if item[1] <= 0:
                        continue
                    take = min(room, item[1])
                    cmds.append((0, 0, {'new_id': line.id, 'obligation_id': item[0].id, 'amount': take}))
                    item[1] -= take
                    room -= take
            if cmds:
                self.env['octa.cheque.replacement.new.alloc'].create([c[2] for c in cmds])
        return True

    # ── التحقق ───────────────────────────────────────────────────────
    def _ancestors(self, cheques):
        seen, frontier = set(), cheques
        while frontier:
            parents = frontier.replaces_ids - self.env['octa.cheque'].browse(list(seen))
            seen |= set(parents.ids)
            frontier = parents
        return self.env['octa.cheque'].browse(list(seen))

    def _validate_confirm(self):
        self.ensure_one()
        olds = self.old_cheque_ids
        if not olds:
            raise UserError(_('Choose the old cheques.'))
        if not self.new_line_ids:
            raise UserError(_('Add the new cheques.'))
        if len(set(olds.mapped('partner_id.commercial_partner_id'))) != 1 or \
                olds[0].partner_id.commercial_partner_id != self.partner_id.commercial_partner_id:
            raise UserError(_('The old cheques must belong to the same party.'))
        if len(set(olds.mapped('currency_id'))) != 1:
            raise UserError(_('Cheques in different currencies cannot be combined in one replacement.'))
        for ch in olds:
            if ch.direction != self.direction or ch.company_id != self.company_id:
                raise UserError(_('Cheque %s does not match the direction/company of the replacement.', ch.name))
            if ch.state not in ('open', 'rejected'):
                raise UserError(_('Cheque %s cannot be replaced in its current status.', ch.name))
            if ch.purpose != 'payment':
                raise UserError(_('A guarantee cheque cannot be replaced; it is returned with the guarantee return action.'))
            if ch.payment_kind == 'cash_withdrawal':
                raise UserError(_('A cash withdrawal cheque cannot be replaced; cancel it and issue a new one.'))
            if ch.open_attempt_id:
                raise UserError(_('Cheque %s is under collection; withdraw it or record its result first.', ch.name))
            if ch.endorsement_state == 'active':
                raise UserError(_('Cheque %s is currently endorsed to the vendor.', ch.name))
            if ch.direction == 'in' and ch.custody_type != 'company':
                raise UserError(_('The original of cheque %(n)s is not in the custody of the company (%(p)s). Receive it first, then replace it.',
                                  n=ch.name, p=ch._place_text()))
            if ch.direction == 'out' and ch.custody_type not in ('company', 'supplier'):
                raise UserError(_('The location of outgoing cheque %s is not suitable for a replacement.', ch.name))
            other = self.search([('id', '!=', self.id), ('state', '=', 'draft'), ('old_cheque_ids', 'in', ch.id)])
            if other:
                raise UserError(_('Cheque %(n)s is included in another draft replacement (%(o)s).', n=ch.name, o=other[:1].name))
        kinds = set(olds.mapped('payment_kind'))
        if len(kinds) != 1:
            raise UserError(_('Cheques of different types (obligation settlement / advance payment / direct) cannot be combined in one replacement.'))
        if olds[0].payment_kind == 'direct' and (
                len(set(olds.mapped('direct_account_id').ids)) > 1 or len(set(olds.mapped('direct_label'))) > 1):
            raise UserError(_('Direct cheques with a different description or counterpart account cannot be combined in one replacement.'))
        existing = self.new_line_ids.cheque_id
        if existing.filtered(lambda c: c.payment_kind != olds[0].payment_kind):
            raise UserError(_('The new cheque must be of the same type as the old cheques (%s).',
                              dict(olds._fields['payment_kind']._description_selection(self.env)).get(olds[0].payment_kind)))
        if existing:
            bad = existing & (self._ancestors(olds) | olds)
            if bad:
                raise UserError(_('Circular replacement: cheque %s was already the origin of the old cheques.', bad[:1].name))
            for ch in existing:
                if ch.state != 'draft' and not (ch.state == 'open' and ch.direction == self.direction):
                    raise UserError(_('The new cheque %s is not in a valid status for a replacement.', ch.name))
                if ch.partner_id.commercial_partner_id != self.partner_id.commercial_partner_id:
                    raise UserError(_('The new cheque %s belongs to another party.', ch.name))
        moved, alt = self._moved_by_obligation()
        rounding = olds[0].currency_id.rounding
        new_alloc = {}
        for line in self.new_line_ids:
            if not line.cheque_id and (not line.cheque_number or not line.cheque_date or line.amount <= 0):
                raise UserError(_('Complete the data of the new cheque (number, date, amount).'))
            amt = line._effective_amount()
            tot = sum(line.alloc_ids.mapped('amount'))
            if float_compare(tot, amt, precision_rounding=rounding) > 0:
                raise UserError(_('The allocations of the new cheque %s exceed its amount.', line.cheque_number or line.cheque_id.name))
            for al in line.alloc_ids:
                new_alloc[al.obligation_id] = new_alloc.get(al.obligation_id, 0.0) + al.amount
        for ob in set(moved) | set(new_alloc):
            if float_compare(moved.get(ob, 0.0), new_alloc.get(ob, 0.0), precision_rounding=rounding) != 0:
                raise UserError(_('Mismatch on obligation "%(o)s": %(m)s moved while %(n)s is allocated to the new.',
                                  o=ob.name, m=olds[0].currency_id.format(moved.get(ob, 0.0)),
                                  n=olds[0].currency_id.format(new_alloc.get(ob, 0.0))))
        diff = self.difference
        if float_compare(diff, 0.0, precision_rounding=rounding) != 0:
            if not self.difference_note:
                raise UserError(_('The new amount differs from the moved amount by %s; record the decision on the difference.',
                                  olds[0].currency_id.format(diff)))
            olds[0]._require_group('approver')
        st = olds[0]._settings()
        if st.effective_mode != 'register' and olds[0].currency_id != self.company_id.currency_id:
            raise UserError(_('Accounting posting supports the company currency only in this version.'))

    # ── التنفيذ ──────────────────────────────────────────────────────
    def action_confirm(self):
        self.env['octa.cheque']._require_group('accountant')
        Cheque = self.env['octa.cheque']
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('The replacement is not a draft.'))
            olds = rec.old_cheque_ids
            olds._lock()
            rec._validate_confirm()
            # لقطة الأرقام قبل أي تغيير في التخصيصات؛ تُكتب مع حالة «منفّذ» فتبقى ثابتة في السجل والمطبوع
            frozen = {f: rec[f] for f in ('old_amount_total', 'old_alt_total', 'old_moved_total', 'new_total',
                                          'difference')}
            st = olds[0]._settings()
            if st.segregation_of_duties and rec.create_uid == self.env.user and not self.env.su:
                raise UserError(_('Separation of duties: you cannot carry out a replacement you created yourself.'))
            if st.approval_threshold:
                converted = rec.currency_id._convert(rec.new_total, rec.company_id.currency_id, rec.company_id, rec.date)
                if converted >= st.approval_threshold:
                    olds[0]._require_group('approver')
            location = olds[:1].location_id or st.default_location_id
            if rec.direction == 'in' and not location:
                raise UserError(_('Set the "Default Custody Location" in the cheque settings, where the new cheque will be kept.'))
            # 1) إيقاف تخصيصات القديم غير المسددة بديلًا (يحافظ على الأثر المحاسبي المتسق)
            released = {}
            for ch in olds:
                for al in ch.allocation_ids.filtered(lambda a: a.state == 'active' and a.direction == rec._side()):
                    released[al.obligation_id] = al
                ch.allocation_ids.filtered(lambda a: a.state == 'active')._release_unsettled(
                    reason=_('Replacement %s', rec.name))
            # 2) إنشاء/ربط الشيكات الجديدة وتخصيصاتها
            news = Cheque
            for line in rec.new_line_ids:
                new = line.cheque_id
                if not new:
                    new = Cheque.create(line._cheque_vals(location))
                for al in line.alloc_ids:
                    new._add_allocation(al.obligation_id, al.amount)
                    # ربط الأثر بالتخصيص الذي حلّ محله
                    old_al = released.get(al.obligation_id)
                    if old_al:
                        newest = new.allocation_ids.filtered(lambda a: a.obligation_id == al.obligation_id)[-1:]
                        with engine():
                            old_al.sudo().write({'superseded_by_id': newest.id})
                news |= new
                with engine():
                    line.sudo().write({'created_cheque_id': new.id})
            # 3) اعتماد الجديد (الوارد يُستلم فعليًا لحظة الاستبدال؛ الصادر يُكمل دورته المعتادة)
            if rec.direction == 'in':
                for new in news.filtered(lambda c: c.state == 'draft'):
                    with sod_done():       # فصل المهام طُبّق على الاستبدال نفسه أعلاه
                        new.action_approve_receipt()
            # 4) القديم → مستبدل (حالة نهائية) والأصل يعود للعميل / يُلغى
            for ch in olds:
                before = ch._snapshot()
                vals = {'state': 'replaced', 'follow_up': 'none', 'follow_up_note': False}
                if ch.direction == 'in':
                    vals.update({'custody_type': 'customer', 'custody_partner_id': ch.partner_id.id,
                                 'location_id': False, 'holder_id': False, 'custody_since': fields.Datetime.now()})
                elif ch.custody_type == 'supplier':
                    vals.update({'follow_up': 'recovery', 'follow_up_note': _('Replacement: the original is with the vendor and must be recovered.')})
                ch._engine_write(vals)
                if ch.direction == 'out' and ch.leaf_id and ch.custody_type == 'company':
                    ch.leaf_id._set_state('cancelled', _('Replacement %s', rec.name))
                ch._engine_write({'replaced_by_ids': [(4, n.id) for n in news]})
                ev = ch._log('replaced', rec.reason, before=before, ref=rec.name,
                             note=_('for %s', join_list(self.env, news.mapped('name'))))
                ch._acc_event('replace', event=ev, date=rec.date)
            with engine():
                rec.sudo().write({'state': 'done', 'result_new_ids': [(6, 0, news.ids)], **frozen})
            rec.message_post(body=_('Replacement carried out: %(o)s → %(n)s', o=join_list(self.env, olds.mapped('name')),
                                    n=join_list(self.env, news.mapped('name'))))
        return True

    def action_cancel(self):
        self.env['octa.cheque']._require_group('accountant')
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('A replacement can be cancelled only while it is a draft.'))
            rec.state = 'cancelled'


class OctaChequeReplacementNew(models.Model):
    _name = 'octa.cheque.replacement.new'
    _description = 'New Cheque of a Replacement'
    _order = 'sequence, id'

    replacement_id = fields.Many2one('octa.cheque.replacement', required=True, ondelete='cascade', index=True, string='Replacement')
    company_id = fields.Many2one(related='replacement_id.company_id', store=True)
    currency_id = fields.Many2one(related='replacement_id.currency_id')
    direction = fields.Selection(related='replacement_id.direction')
    partner_id = fields.Many2one(related='replacement_id.partner_id')
    sequence = fields.Integer(default=10, string='Sequence')
    cheque_id = fields.Many2one('octa.cheque', string='Existing Cheque (optional)', ondelete='restrict',
                                domain="[('partner_id', '=', partner_id), ('direction', '=', direction), "
                                       "('state', 'in', ('draft', 'open'))]")
    cheque_number = fields.Char(string='Cheque Number')
    cheque_date = fields.Date(string='Cheque Date')
    amount = fields.Monetary(string='Amount', currency_field='currency_id')
    drawee_bank_id = fields.Many2one('res.bank', string='Drawee Bank')
    drawee_branch = fields.Char(string='Branch')
    drawer_account_no = fields.Char(string='Drawer Account Number')
    drawer_id = fields.Many2one('res.partner', string='Actual Drawer (third party)')
    journal_id = fields.Many2one('account.journal', string='Company Account (for outgoing)', domain="[('type', '=', 'bank')]")
    alloc_ids = fields.One2many('octa.cheque.replacement.new.alloc', 'new_id', string='Allocations')
    allocated_amount = fields.Monetary(string='Allocated', currency_field='currency_id', compute='_compute_alloc')
    created_cheque_id = fields.Many2one('octa.cheque', string='Resulting Cheque', readonly=True, copy=False)

    @api.depends('alloc_ids.amount')
    def _compute_alloc(self):
        for rec in self:
            rec.allocated_amount = sum(rec.alloc_ids.mapped('amount'))

    def _effective_amount(self):
        self.ensure_one()
        return self.cheque_id.amount if self.cheque_id else self.amount

    @api.onchange('cheque_id')
    def _onchange_cheque(self):
        if self.cheque_id:
            self.cheque_number = self.cheque_id.cheque_number
            self.cheque_date = self.cheque_id.cheque_date
            self.amount = self.cheque_id.amount

    def _cheque_vals(self, location):
        self.ensure_one()
        rep = self.replacement_id
        vals = {
            'direction': rep.direction, 'purpose': 'payment', 'company_id': rep.company_id.id,
            # البديل يرث نوع القديم: بديل «دفعة مقدمة» يُثبَّت غير المخصص منه كدفعة مقدمة عند تحصيله / صرفه
            'payment_kind': rep.old_cheque_ids[:1].payment_kind or 'obligation',
            'direct_label': rep.old_cheque_ids[:1].direct_label,
            'direct_account_id': rep.old_cheque_ids[:1].direct_account_id.id,
            'currency_id': rep.currency_id.id, 'partner_id': rep.partner_id.id, 'amount': self.amount,
            'cheque_number': self.cheque_number, 'cheque_date': self.cheque_date, 'receipt_date': rep.date,
            'drawee_bank_id': self.drawee_bank_id.id, 'drawee_branch': self.drawee_branch,
            'drawer_account_no': self.drawer_account_no, 'drawer_id': self.drawer_id.id,
            'notes': _('Replacement of %s (%s)', join_list(self.env, rep.old_cheque_ids.mapped('name')), rep.name),
        }
        if rep.direction == 'in':
            vals['location_id'] = location.id
        else:
            vals['journal_id'] = self.journal_id.id or rep.old_cheque_ids[:1].journal_id.id
        return vals

    @api.constrains('amount', 'cheque_id')
    def _check_amount(self):
        for rec in self:
            if not rec.cheque_id and rec.amount <= 0:
                raise ValidationError(_('The amount of the new cheque must be greater than zero.'))


class OctaChequeReplacementNewAlloc(models.Model):
    _name = 'octa.cheque.replacement.new.alloc'
    _description = 'New cheque allocation within a replacement'

    new_id = fields.Many2one('octa.cheque.replacement.new', required=True, ondelete='cascade', index=True, string='New Leaf')
    currency_id = fields.Many2one(related='new_id.currency_id')
    obligation_id = fields.Many2one('octa.cheque.obligation', string='Obligation', required=True)
    amount = fields.Monetary(string='Amount', currency_field='currency_id', required=True)

    _amount_positive = models.Constraint('CHECK(amount > 0)', 'The amount must be greater than zero.')
