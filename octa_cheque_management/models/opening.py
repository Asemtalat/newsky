# -*- coding: utf-8 -*-
"""الأرصدة الافتتاحية: شيكات كانت قائمة قبل تشغيل النظام.

* لا يُنشئ النظام فواتير ولا مدفوعات ولا قيودًا للأرصدة الافتتاحية افتراضيًا: الخيار «الأثر المحاسبي مسجّل سابقًا»
  مفعّل افتراضيًا ويمنع أي قيد لهذا الشيك طوال حياته (يمنع ازدواج القيد مع ما أُثبت في الدفاتر سابقًا).
* الاعتماد للمعتمد المالي فقط، مع مستند الرصيد الافتتاحي، ويُسجَّل حدث ``opening_approved`` غير قابل للتعديل.
* مكان الأصل وقت الافتتاح يُحدَّد صراحة: عهدة الشركة / محفوظ بالبنك / مقدَّم للتحصيل (وارد)،
  أو في درج الشركة / مسلَّم للمورد (صادر). تظهير شيك قائم لمورد قبل الافتتاح يتم بعد الافتتاح بتاريخه الحقيقي.
* لا مراجع خيالية لشيكات قديمة: الرقم والبنك وحساب الساحب والمستند بيانات مطلوبة من المستخدم.
"""
from odoo import fields, models, _
from odoo.exceptions import UserError

from .common import add_business_days, engine, NO_ALLOCATION_KINDS


class OctaChequeOpening(models.Model):
    _inherit = 'octa.cheque'

    def _opening_validate(self, custody, open_date, bank, journal, location, acc_previous, prior_move, note,
                          presented_date=None):
        self.ensure_one()
        today = fields.Date.context_today(self)
        if open_date > today:
            raise UserError(_('The opening date cannot be in the future.'))
        if not (note or '').strip():
            raise UserError(_('Write the document of the opening balance (statement / count report / entry number).'))
        if prior_move:
            if prior_move.company_id != self.company_id:
                raise UserError(_('The earlier entry belongs to another company.'))
            if prior_move.state != 'posted':
                raise UserError(_('The earlier entry must be posted.'))
            if not acc_previous:
                raise UserError(_('Choose "Accounting entry already recorded" when you refer to an earlier entry.'))
        if self.currency_id != self.company_id.currency_id and not acc_previous \
                and self._settings().effective_mode != 'register':
            raise UserError(_('Accounting posting supports the company currency only in this version.'))
        if self.payment_kind != 'obligation' and not acc_previous and self._settings().effective_mode == 'notes':
            raise UserError(_(
                'A "%s" cheque is not supported by the "Notes receivable and notes payable" policy in this version; open it as "Accounting entry already recorded".',
                dict(self._fields['payment_kind']._description_selection(self.env)).get(self.payment_kind)))
        if self.payment_kind in NO_ALLOCATION_KINDS and self.allocation_ids.filtered(lambda a: a.state == 'active'):
            raise UserError(_('A "%s" cheque is not allocated to obligations.',
                              dict(self._fields['payment_kind']._description_selection(self.env)).get(self.payment_kind)))
        if self.payment_kind == 'direct' and not (self.direct_label or '').strip():
            raise UserError(_('Fill in "Direct receipt / payment description" before approving the opening balance.'))
        if self.direction == 'in':
            if custody not in ('company', 'bank_keep', 'bank_presented'):
                raise UserError(_(
                    'An incoming cheque is opened in the custody of the company, kept at the bank or presented for '
                    'collection. For a cheque endorsed to a vendor: open it in the custody of the company, then '
                    'record the endorsement on its real date.'))
            if self.purpose == 'guarantee' and custody == 'bank_presented':
                raise UserError(_('A guarantee cheque cannot be opened as presented for collection.'))
            if custody in ('bank_keep', 'bank_presented') and not (bank and journal):
                raise UserError(_('Set the bank and the company account of the kept / presented cheque.'))
            if custody == 'bank_presented':
                presented = presented_date
                if not presented:
                    raise UserError(_('Set the actual presentation date of the presented cheque.'))
                if presented < self.cheque_date:
                    raise UserError(_('The presentation date is before the cheque date.'))
                if presented > open_date:
                    raise UserError(_('The presentation date is after the opening date.'))
            self._check_receipt_ready()
        else:
            if custody not in ('company', 'supplier'):
                raise UserError(_('An outgoing cheque is opened in the drawer of the company or as delivered to the vendor.'))
            if not (self.cheque_number or '').strip():
                raise UserError(_('Enter the number of the outgoing cheque.'))
            if not (self.journal_id or journal):
                raise UserError(_('Set the company bank account of the outgoing cheque.'))
            if self.purpose == 'guarantee':
                raise UserError(_('Opening balances of outgoing cheques are for "Settlement" cheques only.'))

    def _do_approve_opening(self, *, custody, open_date, bank=None, journal=None, location=None, acc_previous=True,
                            prior_move=None, note='', attachments=None, presented_date=None):
        """اعتماد شيك مسودة كرصيد افتتاحي بمكانه الفعلي في تاريخ الافتتاح."""
        self._require_group('approver')
        self._guard('approve_opening')
        Attempt = self.env['octa.cheque.attempt']
        for rec in self:
            rec._opening_validate(custody, open_date, bank, journal, location, acc_previous, prior_move, note,
                                  presented_date=presented_date)
            rec._check_approval(_('Approve'))
            before = rec._snapshot()
            now = fields.Datetime.now()
            vals = {
                'state': 'open', 'is_opening': True, 'opening_note': (note or '').strip(),
                'acc_recorded_previously': bool(acc_previous),
                'prior_move_id': prior_move.id if prior_move else False,
                'approved_by_id': self.env.user.id, 'approved_date': now, 'custody_since': now,
                'withdrawal_state': 'none', 'bank_position': 'none',
            }
            if not rec.receipt_date:
                vals['receipt_date'] = open_date
            att = Attempt
            if rec.direction == 'in':
                if custody == 'company':
                    loc = location or rec.location_id
                    if not loc:
                        raise UserError(_('Set the custody location.'))
                    vals.update({'custody_type': 'company', 'location_id': loc.id,
                                 'holder_id': (rec.holder_id or loc.responsible_id or self.env.user).id})
                else:
                    vals.update({
                        'custody_type': 'bank', 'custody_bank_id': bank.id, 'collecting_bank_id': bank.id,
                        'journal_id': journal.id, 'location_id': False, 'holder_id': False,
                        'bank_position': 'safekeeping' if custody == 'bank_keep' else 'presented',
                    })
            else:
                if journal and not rec.journal_id:
                    vals['journal_id'] = journal.id
                if custody == 'supplier':
                    vals.update({'out_stage': 'delivered', 'custody_type': 'supplier',
                                 'custody_partner_id': rec.partner_id.id, 'location_id': False, 'holder_id': False})
                else:
                    vals.update({'out_stage': 'signed', 'custody_type': 'company', 'holder_id': self.env.user.id})
            rec._engine_write(vals)
            if rec.direction == 'in' and custody == 'bank_presented':
                st = rec._settings()
                policy = self.env['octa.cheque.bank.policy'].sudo().lookup(rec.company_id, bank, journal)
                days = policy.clearing_days if policy else st.default_clearing_days
                expected = add_business_days(presented_date, days, st.weekend_days(), st.holiday_dates())
                with engine():
                    att = Attempt.sudo().create({
                        'cheque_id': rec.id, 'attempt_no': 1, 'collecting_bank_id': bank.id,
                        'journal_id': journal.id, 'presented_date': presented_date, 'expected_date': expected,
                    })
            ev = rec._log('opening_approved', note, before=before, ref=(prior_move.name if prior_move else ''),
                          note=_('Opening balance on %(d)s — %(a)s', d=open_date,
                                 a=_('Accounting entry already recorded') if acc_previous else _('Posted according to the company policy')),
                          attachments=attachments, date=None)
            rec._acc_event('opening', event=ev, attempt=att or None, date=open_date)
        return True
