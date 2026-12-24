# -*- coding: utf-8 -*-
"""دورة الشيك الوارد: استلام ← عهدة ← بنك (حفظ / تقديم) ← تحصيل / رفض ← ...

كل دالة ``_do_*`` تتحقق من الصلاحية والحراسة (قفل + مصفوفة انتقالات + أبعاد)، تغيّر الحالة داخل
``engine()``، تسجّل حدثًا، ثم تستدعي الأثر المحاسبي (الذي يعتمد على سياسة الشركة).
"""
from odoo import fields, models, _
from odoo.exceptions import UserError, ValidationError

from .common import engine, add_business_days, join_list


class OctaChequeIncoming(models.Model):
    _inherit = 'octa.cheque'

    # ═════════════════════════ الاستلام ═════════════════════════════
    def _check_receipt_ready(self):
        self.ensure_one()
        miss = []
        if not self.partner_id:
            miss.append(_('Customer'))
        if not self.cheque_number:
            miss.append(_('Cheque Number'))
        if not self.cheque_date:
            miss.append(_('Cheque Date'))
        if self.amount <= 0:
            miss.append(_('Amount'))
        if not (self.location_id or self.custody_type != 'company'):
            miss.append(_('Custody Location'))
        if miss:
            raise UserError(_('Missing data for cheque %(n)s: %(m)s', n=self.name, m=join_list(self.env, miss)))
        if self.purpose == 'guarantee' and not self.guarantee_note:
            raise UserError(_('A guarantee cheque needs the reason/document of the guarantee.'))
        if self.duplicate_state == 'blocked':
            raise UserError(_('Cheque %s is a duplicate (same bank, drawer account and number).', self.name))
        if self.duplicate_state == 'possible' and not self.duplicate_reviewed:
            raise UserError(_(
                'Cheque %s may be a duplicate (same number, bank/account details missing). Use "Review Duplicate" first.', self.name))
        st = self._settings()
        if st.require_front_image and not self.sudo().image_front:
            raise UserError(_('The company settings require an image of the front of the cheque before approval.'))

    def action_review_duplicate(self):
        self._require_group('accountant')
        for rec in self:
            if rec.duplicate_state == 'blocked':
                raise UserError(_('The cheque is a confirmed duplicate and cannot be overridden.'))
        return self.action_open_wizard_key('dup_review', _('Review Duplicate'))

    def action_open_wizard_key(self, key, title):
        self.ensure_one()
        # فحص مبكر: لا نفتح نموذجًا لا يستطيع صاحبه تنفيذه (التنفيذ نفسه يعيد الفحص في _do_*).
        from ..wizard.action_wizard import KEY_GROUPS
        groups = KEY_GROUPS.get(key)
        if groups:
            self._require_group(*groups)
        return {
            'type': 'ir.actions.act_window', 'name': title,
            'res_model': 'octa.cheque.action.wizard', 'view_mode': 'form', 'target': 'new',
            'context': {'default_cheque_id': self.id, 'default_action_key': key},
        }

    def action_open_wizard(self):
        """زر عام يفتح نموذج الإجراء؛ التنفيذ الفعلي يعيد التحقق من الصلاحية والحالة على السيرفر."""
        self.ensure_one()
        key = self.env.context.get('wiz_key')
        titles = self.env['octa.cheque.action.wizard']._action_titles()
        if key not in titles:
            raise UserError(_('Unknown action.'))
        title = titles[key]
        if self.payment_kind == 'cash_withdrawal':
            # شيك السحب النقدي يُسلَّم لحامله (موظف)، لا لمورد
            title = {'deliver_out': _('Deliver the cheque to the bearer'),
                     'supplier_return': _('Returned by Bearer')}.get(key, title)
        if key == 'confirm_undo':
            if self.direction == 'in' and self.endorsement_state == 'collected':
                title = _('Undo vendor collection confirmation (correction)')
            else:
                title = _('Undo collection confirmation (correction)') if self.direction == 'in' else _('Undo payment confirmation (correction)')
        return self.action_open_wizard_key(key, title)

    def action_approve_receipt(self):
        self._require_group('accountant', 'custodian')
        self._guard('approve_receipt')
        for rec in self:
            rec._check_receipt_ready()
            rec._check_kind_ready()
            rec._check_approval(_('Approve'))
            before = rec._snapshot()
            vals = {
                'state': 'open', 'custody_type': 'company', 'bank_position': 'none',
                'custody_since': fields.Datetime.now(),
                'approved_by_id': self.env.user.id, 'approved_date': fields.Datetime.now(),
            }
            if not rec.holder_id:
                vals['holder_id'] = (rec.location_id.responsible_id or self.env.user).id
            rec._engine_write(vals)
            ev = rec._log('receipt_approved', '', before=before)
            rec._acc_event('receipt', event=ev, date=rec.receipt_date or fields.Date.context_today(rec))
        return True

    # ═════════════════════════ البنك ═════════════════════════════════
    def _check_at_company(self, rec):
        if rec.custody_type != 'company':
            raise UserError(_('Cheque %(n)s is not in the custody of the company (location: %(p)s).', n=rec.name, p=rec._place_text()))
        if rec.withdrawal_state == 'requested':
            raise UserError(_('Cheque %s has an open withdrawal request.', rec.name))

    def _do_bank_keep(self, *, bank, journal=None, ref='', date=None, portfolio_line=None, attachments=None):
        """تسليم الشيك للبنك للحفظ فقط (لا يعني التقديم للمقاصة)."""
        self._require_group('accountant', 'custodian')
        self._guard('bank_keep')
        for rec in self:
            if rec.purpose != 'payment':
                raise UserError(_('A guarantee cheque cannot be handed to the bank for collection before it is converted to settlement.'))
            if rec.state == 'rejected' and rec.custody_type != 'company':
                raise UserError(_('The original of a rejected cheque must be received before it is handed to the bank again.'))
            rec._check_at_company(rec)
            if not bank:
                raise UserError(_('Set the bank.'))
            before = rec._snapshot()
            rec._engine_write({
                'custody_type': 'bank', 'custody_bank_id': bank.id, 'collecting_bank_id': bank.id,
                'journal_id': journal.id if journal else rec.journal_id.id,
                'bank_position': 'safekeeping', 'location_id': False, 'holder_id': False,
                'custody_since': fields.Datetime.now(),
            })
            rec._log('bank_keep', '', before=before, ref=ref, attachments=attachments)

    def _do_present(self, *, bank, journal, date, ref='', portfolio_line=None, attachments=None):
        """تقديم فعلي للتحصيل/المقاصة. من عهدة الشركة أو من حفظ البنك (تأكيد التقديم)."""
        self._require_group('accountant', 'custodian')
        self._guard('present')
        Attempt = self.env['octa.cheque.attempt']
        for rec in self:
            if rec.purpose != 'payment':
                raise UserError(_('A guarantee cheque cannot be presented for collection before it is converted to settlement with an approved action.'))
            if rec.withdrawal_state == 'requested':
                raise UserError(_('Cheque %s has an open withdrawal request.', rec.name))
            in_safekeeping = rec.custody_type == 'bank' and rec.bank_position == 'safekeeping'
            if not (rec.custody_type == 'company' or in_safekeeping):
                raise UserError(_('Cheque %(n)s cannot be presented from its current location: %(p)s.', n=rec.name, p=rec._place_text()))
            if rec.state == 'rejected' and rec.custody_type != 'company':
                raise UserError(_('Receive the original of the rejected cheque from the bank first, then present it again.'))
            if rec.endorsement_state == 'active':
                raise UserError(_('The cheque is currently endorsed to the vendor.'))
            if not bank or not journal:
                raise UserError(_('Set the collecting bank and the company account.'))
            if date < rec.cheque_date:
                raise UserError(_(
                    'The presentation date (%(d)s) is before the cheque date (%(c)s). Keeping a post-dated cheque at the bank is not a presentation to clearing.',
                    d=date, c=rec.cheque_date))
            was_rejected = rec.state == 'rejected'
            no = max(rec.attempt_ids.mapped('attempt_no') or [0]) + 1
            st = rec._settings()
            policy = self.env['octa.cheque.bank.policy'].sudo().lookup(rec.company_id, bank, journal)
            days = policy.clearing_days if policy else st.default_clearing_days
            expected = add_business_days(date, days, st.weekend_days(), st.holiday_dates())
            before = rec._snapshot()
            with engine():
                attempt = Attempt.sudo().create({
                    'cheque_id': rec.id, 'attempt_no': no, 'collecting_bank_id': bank.id,
                    'journal_id': journal.id, 'presented_date': date, 'expected_date': expected,
                    'portfolio_line_id': portfolio_line.id if portfolio_line else False,
                })
            rec._engine_write({
                'state': 'open', 'custody_type': 'bank', 'custody_bank_id': bank.id,
                'collecting_bank_id': bank.id, 'journal_id': journal.id, 'bank_position': 'presented',
                'location_id': False, 'holder_id': False, 'custody_since': fields.Datetime.now(),
            })
            rec.portfolio_line_ids.filtered(
                lambda l: l.state == 'kept' and l != portfolio_line)._mark_result('presented', attempt)
            ev = rec._log('re_presented' if was_rejected else 'presented', '', before=before, ref=ref,
                          attempt=attempt, attachments=attachments)
            rec._acc_event('deposit', event=ev, attempt=attempt, date=date)

    def _do_withdraw_request(self, *, reason, date=None):
        self._require_group('accountant', 'custodian')
        self._guard('withdraw_request', require={'custody_type': ('bank',), 'withdrawal_state': ('none',)})
        for rec in self:
            before = rec._snapshot()
            rec._engine_write({'withdrawal_state': 'requested'})
            rec._log('withdraw_requested', reason, before=before)

    def _do_withdraw_cancel(self, *, reason=''):
        self._require_group('accountant', 'custodian')
        self._guard('withdraw_cancel', require={'withdrawal_state': ('requested',)})
        for rec in self:
            before = rec._snapshot()
            rec._engine_write({'withdrawal_state': 'none'})
            rec._log('withdraw_cancelled', reason, before=before)

    def _do_withdraw_confirm(self, *, location, holder=None, ref='', reason='', attachments=None):
        """تأكيد استرداد الأصل فعليًا من البنك (يختلف عن طلب السحب)."""
        self._require_group('accountant', 'custodian')
        self._guard('withdraw_confirm', require={'custody_type': ('bank',)})
        for rec in self:
            if rec.state == 'open' and rec.withdrawal_state != 'requested':
                raise UserError(_('Record the withdrawal request first, before confirming the recovery of the original.'))
            if not location:
                raise UserError(_('Set the custody location where the original will be kept.'))
            before = rec._snapshot()
            open_att = rec.attempt_ids.filtered(lambda a: a.state == 'presented')
            was_presented = bool(open_att)
            with engine():
                if open_att:
                    open_att.sudo().write({'state': 'withdrawn', 'result_date': fields.Date.context_today(rec)})
                    rec.portfolio_line_ids.filtered(lambda l: l.state in ('pending', 'kept'))._mark_withdrawn()
                else:
                    rec.portfolio_line_ids.filtered(lambda l: l.state in ('pending', 'kept'))._mark_withdrawn()
            rec._engine_write({
                'custody_type': 'company', 'custody_bank_id': False, 'bank_position': 'none',
                'withdrawal_state': 'none', 'location_id': location.id,
                'holder_id': (holder or location.responsible_id or self.env.user).id,
                'custody_since': fields.Datetime.now(),
            })
            ev = rec._log('withdraw_confirmed', reason, before=before, ref=ref, attachments=attachments)
            if was_presented:
                rec._acc_event('deposit_reverse', event=ev)
            rec._refresh_follow_up()

    # ═════════════════════════ النتيجة ═══════════════════════════════
    def _open_attempt(self):
        self.ensure_one()
        att = self.attempt_ids.filtered(lambda a: a.state == 'presented')[:1]
        if not att:
            raise UserError(_('There is no open presentation of cheque %s; record the presentation for collection first.', self.name))
        return att

    def _do_collect(self, *, date, ref='', fees=0.0, fee_note='', payment=None, acc_date=None, attachments=None):
        """تأكيد التحصيل (دخول الأموال للبنك فعليًا)."""
        self._require_group('accountant')
        self._guard('collect', require={'custody_type': ('bank',), 'bank_position': ('presented',)})
        for rec in self:
            if rec.purpose != 'payment':
                raise UserError(_('A guarantee cheque cannot be collected before it is converted to settlement.'))
            att = rec._open_attempt()
            if date < att.presented_date:
                raise UserError(_('The collection date cannot be before the presentation date.'))
            rec._check_payment_link(payment)
            before = rec._snapshot()
            alt_total = sum(rec.allocation_ids.filtered(
                lambda a: a.state == 'active' and a.direction == 'receivable').mapped(
                lambda a: min(a.alt_settled_amount, a.amount)))
            with engine():
                att.sudo().write({'state': 'collected', 'result_date': date, 'bank_ref': ref,
                                  'fees': fees, 'fee_note': fee_note,
                                  'payment_id': payment.id if payment else False})
                rec.portfolio_line_ids.filtered(lambda l: l.attempt_id == att)._mark_result('collected', att)
            auto_note = rec._adv_auto_kind()
            rec._engine_write({
                'state': 'collected', 'bank_position': 'none', 'withdrawal_state': 'none',
                'collected_date': date, 'excess_collected': alt_total,
            })
            note = ''
            if alt_total:
                note = _('Exception: collected after a substitute settlement of %s — the extra customer balance needs handling.',
                         rec.currency_id.format(alt_total))
            if auto_note:
                note = (note + ' — ' if note else '') + auto_note
            ev = rec._log('collected', note, before=before, ref=ref, attempt=att, attachments=attachments)
            rec._acc_event('collect', event=ev, attempt=att, date=date, payment=payment, acc_date=acc_date)

    def _check_payment_link(self, payment):
        self.ensure_one()
        if not payment:
            return
        self._acc_check_link_allowed(payment)
        if payment.partner_id.commercial_partner_id != self.partner_id.commercial_partner_id:
            raise UserError(_('The linked payment belongs to another partner.'))
        if payment.payment_type != 'inbound' or payment.state in ('canceled', 'draft'):
            raise UserError(_('The linked payment must be a posted incoming payment.'))
        if payment.octa_cheque_id and payment.octa_cheque_id != self:
            raise UserError(_('The payment is linked to another cheque.'))
        if payment.currency_id != self.currency_id:
            raise UserError(_('The currency of the payment does not match the currency of the cheque.'))

    def _do_reject(self, *, date, ref='', reason_id=None, reason_text='', fees=0.0, fee_note='', attachments=None):
        """رفض البنك لمحاولة محددة. يبقى الأصل لدى البنك حتى تأكيد استرداده."""
        self._require_group('accountant')
        self._guard('reject', require={'custody_type': ('bank',), 'bank_position': ('presented',)})
        for rec in self:
            att = rec._open_attempt()
            if not reason_text:
                raise UserError(_('Enter the original rejection reason as received from the bank.'))
            before = rec._snapshot()
            with engine():
                att.sudo().write({'state': 'rejected', 'result_date': date, 'bank_ref': ref,
                                  'reject_reason_id': reason_id.id if reason_id else False,
                                  'reject_text': reason_text, 'fees': fees, 'fee_note': fee_note})
                rec.portfolio_line_ids.filtered(lambda l: l.attempt_id == att)._mark_result('rejected', att)
            rec._engine_write({'state': 'rejected', 'bank_position': 'none', 'withdrawal_state': 'none'})
            ev = rec._log('rejected', reason_text, before=before, ref=ref, attempt=att, attachments=attachments)
            rec._acc_event('reject', event=ev, attempt=att, date=date)
            rec._refresh_follow_up()

    def _refresh_follow_up(self):
        """متابعة الاسترداد العاجل: سداد بديل كامل/جزئي والأصل ما زال لدى البنك أو المورد."""
        for rec in self:
            if rec.state in ('open', 'rejected') and rec.alt_settled_total > 0 \
                    and rec.custody_type in ('bank', 'supplier') and rec.follow_up == 'none':
                rec._engine_write({'follow_up': 'recovery',
                                   'follow_up_note': _('A substitute settlement is recorded while the original is with %s — it must be recovered.',
                                                      rec._place_text())})
                rec._log('dispute', _('Urgent recovery follow-up after a substitute settlement'))
            elif rec.follow_up == 'recovery' and rec.custody_type in ('company', 'customer'):
                rec._engine_write({'follow_up': 'none', 'follow_up_note': False})

    # ═════════════════════════ رد / فقد / ضمان ═══════════════════════
    def _do_return_customer(self, *, date, receiver='', reason='', ref='', attachments=None):
        """رد الشيك للعميل (يختلف عن الرفض وعن السحب)."""
        self._require_group('accountant', 'custodian')
        self._guard('return_customer', require={'custody_type': ('company',)})
        for rec in self:
            if rec.withdrawal_state == 'requested':
                raise UserError(_('The cheque has a withdrawal request.'))
            before = rec._snapshot()
            # ما سُدّد بديلًا (نقدًا / تحويلًا) يبقى أثره على الالتزام ويُختصر التخصيص لقيمته، والباقي يُوقف: هكذا يُرد
            # الشيك المرتد لصاحبه بعد أن سدد قيمته، كما في رد المورد والاستبدال والإبطال.
            rec.allocation_ids.filtered(lambda a: a.state == 'active' and not a.endorsement_id)._release_unsettled(
                reason=_('Return the cheque to the customer'))
            rec._engine_write({
                'state': 'returned', 'custody_type': 'customer', 'custody_partner_id': rec.partner_id.id,
                'location_id': False, 'holder_id': False, 'custody_since': fields.Datetime.now(),
            })
            ev = rec._log('returned_customer', reason, before=before, ref=ref, attachments=attachments,
                          note=receiver)
            rec._acc_event('return_customer', event=ev, date=date)
            rec._refresh_follow_up()

    def _do_guarantee_release(self, *, date, receiver='', reason='', attachments=None):
        self._require_group('accountant', 'custodian')
        self._guard('guarantee_release', require={'custody_type': ('company',)})
        for rec in self:
            if rec.purpose != 'guarantee':
                raise UserError(_('This action is for guarantee cheques only.'))
            before = rec._snapshot()
            rec._engine_write({
                'state': 'returned', 'custody_type': 'customer', 'custody_partner_id': rec.partner_id.id,
                'location_id': False, 'holder_id': False, 'custody_since': fields.Datetime.now(),
            })
            rec._log('guarantee_released', reason, before=before, attachments=attachments, note=receiver)

    def _do_guarantee_convert(self, *, reason, attachments=None):
        """تحويل شيك ضمان لسداد: إجراء معتمد بمستندات وإعادة تحقق من الصلاحية."""
        self._require_group('approver')
        self._guard('guarantee_convert', require={'custody_type': ('company',)})
        for rec in self:
            if rec.purpose != 'guarantee':
                raise UserError(_('The cheque is not a guarantee cheque.'))
            if not reason:
                raise UserError(_('The conversion reason is required.'))
            has_docs = bool(attachments) or self.env['ir.attachment'].sudo().search_count(
                [('res_model', '=', 'octa.cheque'), ('res_id', '=', rec.id)])
            if not has_docs:
                raise UserError(_('Converting a guarantee needs a document/attachment supporting the decision.'))
            if rec.is_stale:
                raise UserError(_('The cheque is past the validity period set in the settings; check it legally before converting it.'))
            rec._check_approval(_('Approve Conversion'))
            before = rec._snapshot()
            rec._engine_write({'purpose': 'payment'})
            ev = rec._log('guarantee_converted', reason, before=before, attachments=attachments)
            rec._acc_event('receipt', event=ev, date=fields.Date.context_today(rec))

    def _do_mark_lost(self, *, reason, date=None, attachments=None):
        self._require_group('accountant')
        self._guard('mark_lost')
        for rec in self:
            if not reason:
                raise UserError(_('The reason of the loss / damage is required (and the report reference, if any).'))
            if rec.custody_type == 'transit':
                raise UserError(_('Complete the custody transfer or cancel it first.'))
            if rec.open_attempt_id:
                raise UserError(_('Record the result of the open presentation or withdraw the cheque before recording the loss.'))
            before = rec._snapshot()
            rec._engine_write({'prev_state': rec.state, 'state': 'lost', 'follow_up': 'dispute',
                               'follow_up_note': reason[:200]})
            rec._log('lost', reason, before=before, attachments=attachments)

    def _do_found(self, *, reason=''):
        self._require_group('accountant')
        self._guard('found')
        for rec in self:
            before = rec._snapshot()
            rec._engine_write({'state': rec.prev_state or 'open', 'prev_state': False, 'follow_up': 'none',
                               'follow_up_note': False})
            rec._log('found', reason, before=before)

    def _do_follow_up(self, *, kind, note, attachments=None):
        """تسجيل متابعة: ملاحظة / نزاع / متابعة قانونية (لمخوَّل فقط، مع مستندات)."""
        self._guard('follow_up')
        for rec in self:
            if kind == 'legal':
                rec._require_group('approver')
                has_docs = bool(attachments) or self.env['ir.attachment'].sudo().search_count(
                    [('res_model', '=', 'octa.cheque'), ('res_id', '=', rec.id)])
                if not has_docs:
                    raise UserError(_('Legal follow-up is recorded with supporting documents.'))
            else:
                rec._require_group('accountant')
            before = rec._snapshot()
            if kind in ('legal', 'dispute', 'recovery', 'none'):
                rec._engine_write({'follow_up': kind, 'follow_up_note': (note or '')[:200]})
            ev_type = {'legal': 'legal_followup', 'dispute': 'dispute'}.get(kind, 'note')
            rec._log(ev_type, note, before=before, attachments=attachments)

    def _do_correct(self, *, vals, reason, attachments=None):
        """تصحيح بيانات هوية مسجّل (معتمد مالي): لا قيمة ولا عملة ولا اتجاه، ولا بعد التحصيل."""
        self._require_group('approver')
        allowed = {'cheque_number', 'cheque_date', 'drawee_bank_id', 'drawee_branch', 'drawer_account_no',
                   'drawer_name', 'payee_name', 'drawer_id'}
        if set(vals) - allowed:
            raise UserError(_('The correction does not cover: %s. Use the replacement.', join_list(self.env, sorted(set(vals) - allowed))))
        if not reason:
            raise UserError(_('The correction reason is required.'))
        self._lock()
        for rec in self:
            if rec.state in ('collected', 'cashed'):
                raise UserError(_('A collected/cashed cheque cannot be corrected.'))
            old = {f: rec[f] for f in vals}
            rec._engine_write(vals)
            desc = '; '.join(
                _('%(field)s: %(old)s → %(new)s', field=rec._fields[f]._description_string(self.env),
                  old=getattr(old[f], 'display_name', old[f]), new=vals[f])
                for f in vals)
            rec._log('correction', reason, note=desc[:240], attachments=attachments)

    def _do_correct_amount(self, *, amount, reason, attachments=None):
        """تصحيح قيمة شيك معتمد أُدخلت خطأ: القيمة المسجَّلة غير المكتوبة على الورقة. قرار معتمد مالي بسبب مكتوب.

        القيمة هوية الورقة المالية، ولذلك لا يشملها «تصحيح بيانات الشيك». لكن خطأ الإدخال فيها يقع، والورقة نفسها لا
        تُسجَّل من جديد (رقمها محجوز بسجلها) ولا تُستبدل بنفسها. فتُصحَّح هنا بشرط ألا يكون على الشيك أثر قائم يعتمد
        على قيمته: لم يُحصَّل / يُصرف، غير مظهَّر، لا سداد بديل ولا قيد حيّ عليه، ومجموع تخصيصاته النشطة لا يتجاوز القيمة
        الصحيحة. غير ذلك يُعالج أولًا بإجرائه (إلغاء التأكيد، رد المورد للشيك المظهَّر، إيقاف التخصيص) ثم تُصحَّح القيمة."""
        self._require_group('approver')
        self._guard('correct_amount')
        if not (reason or '').strip():
            raise UserError(_('The reason of the amount correction is required.'))
        for rec in self:
            cur = rec.currency_id
            if cur.compare_amounts(amount or 0.0, 0.0) <= 0:
                raise UserError(_('The correct amount must be greater than zero.'))
            if cur.compare_amounts(amount, rec.amount) == 0:
                raise UserError(_('The amount entered is the same as the recorded amount.'))
            if rec.endorsement_state != 'none':
                raise UserError(_('Cheque %s is endorsed to a vendor. Handle the endorsement with its action ("Returned by Vendor"), then correct the amount.', rec.name))
            if rec.alt_settled_total:
                raise UserError(_('Cheque %s has a recorded substitute settlement; its amount cannot be corrected while it is '
                                  'open. Cancel the substitute settlement first if it is the mistake.', rec.name))
            # قيد قائم = تخصيص نشط مثبّت بالدفاتر (سياسة الأوراق). قيود العكس السابقة تاريخ لا يعتمد على القيمة
            if rec.allocation_ids.filtered(lambda a: a.state == 'active' and a.acc_status != 'none'):
                raise UserError(_(
                    'Cheque %s has open entries that depend on its amount. Stop its allocations first ("Stop an '
                    'allocation of an open cheque") so that their entries are reversed, then correct the amount and '
                    'allocate again.', rec.name))
            for side in ('receivable', 'payable'):
                total = sum(rec.allocation_ids.filtered(
                    lambda a: a.state == 'active' and a.direction == side).mapped('amount'))
                if cur.compare_amounts(total, amount) > 0:
                    raise UserError(_(
                        'The active allocations of the cheque (%(t)s) exceed the correct amount (%(a)s). Stop the '
                        'excess allocation first ("Stop an allocation of an open cheque"), then correct the amount and '
                        'allocate again.',
                        t=cur.format(total), a=cur.format(amount)))
            old = rec.amount
            rec._engine_write({'amount': amount})
            if rec.payment_kind == 'cash_withdrawal':
                rec._check_cash_withdrawal()        # القيمة الصحيحة تبقى ضمن حدود السحب النقدي
            rec._log('correction', reason, attachments=attachments,
                     note=_('Amount: %(o)s → %(n)s', o=cur.format(old), n=cur.format(amount)))
        return True
