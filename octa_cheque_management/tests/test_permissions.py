# -*- coding: utf-8 -*-
"""مصفوفة الصلاحيات: كل زر وكل إجراء × الأدوار الخمسة.

القاعدة: ما لا يحق للدور تنفيذه لا يراه في الواجهة، وإن استدعاه مباشرة (RPC) رفضه السيرفر برسالة عربية تذكر الصلاحية
المطلوبة. الجدول هنا هو «المرجع» المكتوب للصلاحيات؛ أي زر جديد في واجهات المديول بلا سطر فيه يُفشل الاختبار.
"""
import contextlib
import re

from lxml import etree

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import tagged

from odoo.addons.octa_cheque_management.wizard.action_wizard import KEYS, KEY_GROUPS
from .common import ChequeCase

ROLES = ('reader', 'custodian', 'accountant', 'approver', 'manager')
# ما يملكه كل دور فعليًا بعد احتساب المجموعات المتضمَّنة (الأعلى يشمل الأدنى؛ الأمين منفصل عن المحاسب)
HOLDS = {
    'reader': {'reader'},
    'custodian': {'reader', 'custodian'},
    'accountant': {'reader', 'accountant'},
    'approver': {'reader', 'accountant', 'approver'},
    'manager': {'reader', 'accountant', 'approver', 'custodian', 'manager'},
}
AC = ('accountant', 'custodian')
A = ('accountant',)
AP = ('approver',)
M = ('manager',)


def allowed(role, groups):
    return bool(HOLDS[role] & set(groups))


# أزرار الشيك التي تفتح معالج «إجراء على شيك» من نموذجه، والباقي يُفتح بزر خاص أو بإجراء من قائمة «إجراء»
FORM_KEYS = {
    'approve_opening', 'present', 'bank_keep', 'collect', 'reject', 'withdraw_request', 'withdraw_cancel',
    'withdraw_confirm', 'endorse_collect', 'endorse_return', 'endorse_bounce', 'endorse_paper_back', 'write_out',
    'sign_out', 'deliver_out', 'cash_out', 'bank_reject_out', 'supplier_return', 'stop_request', 'stop_reply',
    'void_stopped', 'cancel_before_delivery', 'acc_retry', 'cash_receive',
}
# إجراءات قائمة «إجراء» على الشيك (ir.actions.server) → المجموعات
SERVER_ACTIONS = {
    'server_action_cheque_return_customer': KEY_GROUPS['return_customer'],
    'server_action_cheque_replace': A,
    'server_action_cheque_follow_up': KEY_GROUPS['follow_up'],
    'server_action_cheque_lost': KEY_GROUPS['lost'],
    'server_action_cheque_found': KEY_GROUPS['found'],
    'server_action_cheque_correct': KEY_GROUPS['correct'],
    'server_action_cheque_correct_amount': KEY_GROUPS['correct_amount'],
    'server_action_cheque_guarantee_convert': KEY_GROUPS['guarantee_convert'],
    'server_action_cheque_guarantee_release': KEY_GROUPS['guarantee_release'],
    'server_action_cheque_cancel_draft': KEY_GROUPS['cancel_draft'],
    'server_action_cheque_cash_receive_undo': KEY_GROUPS['cash_receive_undo'],
    'server_action_cheque_confirm_undo': KEY_GROUPS['confirm_undo'],
    'server_action_cheque_alloc_release': KEY_GROUPS['alloc_release'],
    'server_action_cheque_direct_account': KEY_GROUPS['direct_account'],
    'server_action_cheque_set_kind': KEY_GROUPS['set_kind'],
    'server_action_cheque_adv_unapply': KEY_GROUPS['adv_unapply'],
    'server_action_cheque_adv_close': KEY_GROUPS['adv_close'],
    'server_action_cheque_adv_reopen': KEY_GROUPS['adv_reopen'],
}
# (نموذج الواجهة، اسم الزر، مفتاح المعالج إن وُجد) → المجموعات المطلوبة (أي واحدة تكفي)
BUTTONS = {
    ('octa.cheque', 'action_approve_receipt', ''): AC,
    ('octa.cheque', 'action_approve_issue', ''): A,
    ('octa.cheque', 'action_review_duplicate', ''): A,
    ('octa.cheque', 'action_new_endorsement', ''): A,
    ('octa.cheque', 'action_add_allocation', ''): A,
    ('octa.cheque', 'action_new_alt_settlement', ''): A,
    ('octa.cheque.transfer', 'action_send', ''): AC,
    ('octa.cheque.transfer', 'action_open_receive_wizard', ''): AC,
    ('octa.cheque.transfer', 'action_cancel_transfer', ''): AC,
    ('octa.cheque.transfer', 'action_found', ''): AC,
    ('octa.cheque.transfer', 'action_not_found', ''): A,
    ('octa.cheque.inventory', 'action_start', ''): AC,
    ('octa.cheque.inventory', 'action_open_scan_wizard', ''): AC,
    ('octa.cheque.inventory', 'action_close', ''): A,
    ('octa.cheque.inventory', 'action_cancel', ''): AC,
    ('octa.cheque.inventory', 'action_set_found', ''): AC,
    ('octa.cheque.inventory', 'action_set_missing', ''): AC,
    ('octa.cheque.portfolio', 'action_submit', ''): AC,
    ('octa.cheque.portfolio', 'action_open_results_wizard', ''): A,
    ('octa.cheque.portfolio', 'action_cancel', ''): AC,
    ('octa.cheque.receipt.batch', 'action_open_suggest', ''): AC,
    ('octa.cheque.receipt.batch', 'action_open_import', ''): AC,
    ('octa.cheque.receipt.batch', 'action_receive', ''): AC,
    ('octa.cheque.receipt.batch', 'action_close_remaining', ''): AC,
    ('octa.cheque.receipt.batch', 'action_cancel', ''): AC,
    ('octa.cheque.receipt.batch', 'action_open_line', ''): AC,
    ('octa.cheque.receipt.batch', 'action_cancel_line', ''): AC,
    ('octa.cheque.endorsement', 'action_deliver', ''): A,
    ('octa.cheque.endorsement', 'action_cancel_draft', ''): A,
    ('octa.cheque.endorsement', 'action_wizard', 'endorse_collect'): KEY_GROUPS['endorse_collect'],
    ('octa.cheque.endorsement', 'action_wizard', 'endorse_return'): KEY_GROUPS['endorse_return'],
    ('octa.cheque.endorsement', 'action_wizard', 'endorse_bounce'): KEY_GROUPS['endorse_bounce'],
    ('octa.cheque.endorsement', 'action_wizard', 'endorse_paper_back'): KEY_GROUPS['endorse_paper_back'],
    ('octa.cheque.alt.settlement', 'action_confirm', ''): A,
    ('octa.cheque.alt.settlement', 'action_link_payment', ''): A,
    ('octa.cheque.alt.settlement', 'action_cancel', ''): AP,       # الزر لسداد مُقَرّ؛ إلغاؤه يتطلب معتمدًا
    ('octa.cheque.replacement', 'action_auto_allocate', ''): A,
    ('octa.cheque.replacement', 'action_confirm', ''): A,
    ('octa.cheque.replacement', 'action_cancel', ''): A,
    ('octa.cheque.bank.import', 'action_preview', ''): A,
    ('octa.cheque.bank.import', 'action_apply', ''): A,
    ('octa.cheque.bank.import', 'action_rematch', ''): A,
    ('octa.cheque.bank.import', 'action_download_template', ''): A,
    ('octa.cheque.bank.import', 'action_cancel', ''): A,
    ('octa.cheque.book', 'action_activate', ''): M,
    ('octa.cheque.book', 'action_close', ''): M,
    ('octa.cheque.book', 'action_mark_damaged', ''): A,
    ('octa.cheque.leaf', 'action_mark_damaged', ''): A,
    ('octa.cheque.settings', 'action_mark_live_as_recorded', ''): M,
    ('octa.cheque.obligation', 'action_cancel_manual', ''): M,
}
for _k in FORM_KEYS:
    BUTTONS[('octa.cheque', 'action_open_wizard', _k)] = KEY_GROUPS[_k]
# أزرار تنقل وطباعة فقط (لا تغيّر شيئًا): مفتوحة لكل من يقرأ
OPEN_TO_READERS = {
    'action_open_cheques', 'action_open_allocations', 'action_open_attempts', 'action_open_endorsements',
    'action_open_alt_settlements', 'action_open_entries', 'action_open_events', 'action_open_cheque',
    'action_open_invoice', 'action_open_payment', 'action_print',
    'action_open_partner_advances',     # قائمة دفعات الشريك المفتوحة؛ التخصيص منها يمر بمعالج له صلاحيته
}
# أزرار تكتفي الواجهة بإخفائها لأنها لا تغيّر بيانات (تفتح نموذجًا أو ملفًا ثابتًا): الحماية الفعلية عند التنفيذ
VIEW_ONLY = {
    ('octa.cheque.receipt.batch', 'action_open_line', ''),
    ('octa.cheque.bank.import', 'action_download_template', ''),
}


@tagged('post_install', '-at_install', 'octa_cheque')
class TestRoleMatrix(ChequeCase):

    # ── مساعدات ──────────────────────────────────────────────────────
    def _arch(self, model, view_xmlid, role):
        view = self.env.ref('octa_cheque_management.' + view_xmlid)
        return self.env[model].with_user(self.users[role]).get_view(view.id, view.type)['arch']

    def _scan(self):
        """{الدور: {(نموذج الواجهة، الزر، مفتاح المعالج)}} لكل أزرار type=object في واجهات المديول الأصلية."""
        data = self.env['ir.model.data'].search([('module', '=', 'octa_cheque_management'), ('model', '=', 'ir.ui.view')])
        views = self.env['ir.ui.view'].browse(data.mapped('res_id')).exists().filtered(
            lambda v: v.type in ('form', 'list') and not v.inherit_id and v.model in self.env
            and not self.env[v.model]._transient)
        seen = {r: set() for r in ROLES}
        for role in ROLES:
            for v in views:
                try:
                    arch = self.env[v.model].with_user(self.users[role]).get_view(v.id, v.type)['arch']
                except AccessError:
                    continue
                for b in etree.fromstring(arch.encode()).iter('button'):
                    if b.get('type') != 'object':
                        continue
                    m = re.search(r"wiz_key['\"]?\s*:\s*['\"](\w+)", b.get('context') or '')
                    seen[role].add((v.model, b.get('name'), m.group(1) if m else ''))
        return seen

    def _call(self, rec, method):
        """يستدعي الزر بدور معيّن ويتراجع عن أي أثر. يعيد الاستثناء (أو None)."""
        with contextlib.closing(self.env.cr.savepoint()):
            try:
                getattr(rec, method)()
            except Exception as exc:    # noqa: BLE001 — نريد نوع الاستثناء فقط
                return exc
        return None

    # ── الأزرار في الواجهة ───────────────────────────────────────────
    def test_01_every_button_is_declared_and_visible_only_to_its_roles(self):
        seen = self._scan()
        everything = set().union(*seen.values())
        undeclared = sorted(i for i in everything if i not in BUTTONS and i[1] not in OPEN_TO_READERS)
        self.assertFalse(undeclared, 'أزرار بلا سطر في جدول الصلاحيات: %s' % undeclared)
        # لا يبقى في الجدول زر اختفى من الواجهة
        self.assertFalse(sorted(set(BUTTONS) - everything), 'أسطر بلا زر في الواجهة')
        wrong = []
        for ident in sorted(everything):
            for role in ROLES:
                want = True if ident[1] in OPEN_TO_READERS else allowed(role, BUTTONS[ident])
                if (ident in seen[role]) != want:
                    wrong.append((role, ident, 'يراه' if ident in seen[role] else 'لا يراه'))
        self.assertFalse(wrong, 'واجهة لا تطابق الجدول: %s' % wrong)
        # القارئ لا يرى أي زر يغيّر بيانات
        self.assertTrue(all(i[1] in OPEN_TO_READERS for i in seen['reader']), seen['reader'])

    def test_02_cheque_form_shows_a_wizard_button_only_to_roles_that_may_run_it(self):
        for role in ROLES:
            arch = self._arch('octa.cheque', 'view_octa_cheque_form', role)
            keys = set()
            for b in etree.fromstring(arch.encode()).iter('button'):
                m = re.search(r"wiz_key['\"]?\s*:\s*['\"](\w+)", b.get('context') or '')
                if b.get('name') == 'action_open_wizard' and m:
                    keys.add(m.group(1))
            self.assertEqual(keys, {k for k in FORM_KEYS if allowed(role, KEY_GROUPS[k])}, role)

    def test_03_action_menu_entries_follow_the_table(self):
        ids = {x: self.env.ref('octa_cheque_management.' + x).id for x in SERVER_ACTIONS}
        for role in ROLES:
            binds = self.env['ir.actions.actions'].with_user(self.users[role]).get_bindings('octa.cheque')
            visible = {a['id'] for a in binds.get('action', [])}
            for xid, groups in SERVER_ACTIONS.items():
                self.assertEqual(ids[xid] in visible, allowed(role, groups), (role, xid))

    def test_04_action_menu_entry_is_refused_when_run_directly(self):
        ch = self.mk_open()
        lost = self.env.ref('octa_cheque_management.server_action_cheque_lost')
        for role in ('reader', 'custodian'):
            act = lost.with_user(self.users[role]).with_context(
                active_model='octa.cheque', active_id=ch.id, active_ids=ch.ids)
            with self.fails(AccessError):
                act.run()
        act = lost.with_user(self.users['accountant']).with_context(
            active_model='octa.cheque', active_id=ch.id, active_ids=ch.ids)
        res = act.run()
        self.assertEqual(res['res_model'], 'octa.cheque.action.wizard')

    # ── السيرفر ──────────────────────────────────────────────────────
    def test_05_wizard_opens_for_each_key_only_for_its_roles(self):
        self.assertEqual(set(KEYS), set(KEY_GROUPS))
        ch = self.mk_open()
        for role in ROLES:
            rec = ch.with_user(self.users[role])
            for key, title in KEYS.items():
                if allowed(role, KEY_GROUPS[key]):
                    act = rec.action_open_wizard_key(key, title)
                    self.assertEqual(act['res_model'], 'octa.cheque.action.wizard', (role, key))
                else:
                    with self.fails(AccessError, 'يتطلب صلاحية'):
                        rec.action_open_wizard_key(key, title)

    def _fixtures(self):
        F = {}
        F['cheque'] = ch = self.mk_open()
        F['obligation'] = self.mk_ob(amount=1000)
        F['settings'] = self.settings
        # نقل بمسودة
        F['transfer'] = tr = self.env['octa.cheque.transfer'].create({
            'from_location_id': self.loc.id, 'to_location_id': self.loc2.id,
            'line_ids': [Command.create({'cheque_id': ch.id})]})
        F['transfer_line'] = tr.line_ids[:1]
        # جرد جارٍ (يحوي الشيكات المتاحة بالموقع)
        F['inventory'] = inv = self.env['octa.cheque.inventory'].create({'location_id': self.loc.id})
        inv.action_start()
        F['inventory_line'] = inv.line_ids[:1]
        # حافظة مسودة
        c2 = self.mk_open()
        F['portfolio'] = self.env['octa.cheque.portfolio'].create({
            'kind': 'collection', 'bank_id': self.bank_mine.id, 'journal_id': self.journal.id, 'date': self.d(0),
            'bank_ref': 'إيصال', 'line_ids': [Command.create({'cheque_id': c2.id})]})
        # محضر استلام بسطر مُدخَل
        F['batch'] = b = self.env['octa.cheque.receipt.batch'].create({
            'partner_id': self.cust.id, 'location_id': self.loc.id})
        F['batch_line'] = self.env['octa.cheque.receipt.batch.line'].create({
            'batch_id': b.id, 'cheque_number': '555001', 'cheque_date': self.d(10), 'amount': 1000,
            'drawee_bank_id': self.bank_a.id, 'drawer_account_no': '5550001'})
        # تظهير مسودة
        c3 = self.mk_open()
        sob = self.mk_ob(direction='payable', amount=1000)
        F['endorsement'] = self.env['octa.cheque.endorsement'].create({
            'cheque_id': c3.id, 'supplier_id': self.supplier.id,
            'line_ids': [Command.create({'obligation_id': sob.id, 'amount': 1000})]})
        # سداد بديل مُقَرّ على شيك مرفوض
        c4 = self.mk_open(amount=1000, allocs=[(self.mk_ob(amount=1000), 1000)])
        self.present(c4)
        self.reject(c4)
        F['alt'] = self.alt(c4, [(c4.allocation_ids[:1], 400)])
        # استبدال مسودة
        c5 = self.mk_open(amount=1000)
        F['replacement'] = self.mk_repl(c5, [{'amount': 1000}])
        # استيراد بنك مسودة
        F['bank_import'] = self.env['octa.cheque.bank.import'].create({
            'bank_id': self.bank_mine.id, 'source': 'paste',
            'pasted_text': 'رقم الشيك,القيمة,النتيجة,تاريخ النتيجة,مرجع البنك\n'})
        # دفتر شيكات بمسودة + ورقة
        F['book'] = self.mk_book(frm='000400', to='000402', activate=False)
        book2 = self.mk_book(frm='000500', to='000502')
        F['leaf'] = book2.leaf_ids[:1]
        return F

    # (مفتاح السجل، الطريقة، المجموعات): الطريقة تُستدعى بالدور وتُرفض لمن لا يملك الصلاحية قبل أي فحص حالة
    SERVER_GATES = [
        ('cheque', 'action_approve_receipt', AC),
        ('cheque', 'action_approve_issue', A),
        ('cheque', 'action_review_duplicate', A),
        ('cheque', 'action_add_allocation', A),
        ('cheque', 'action_new_alt_settlement', A),
        ('cheque', 'action_new_endorsement', A),
        ('cheque', 'action_new_replacement', A),
        ('transfer', 'action_send', AC),
        ('transfer', 'action_open_receive_wizard', AC),
        ('transfer', 'action_cancel_transfer', AC),
        ('transfer_line', 'action_found', AC),
        ('transfer_line', 'action_not_found', A),
        ('inventory', 'action_start', AC),
        ('inventory', 'action_open_scan_wizard', AC),
        ('inventory', 'action_close', A),
        ('inventory', 'action_cancel', AC),
        ('inventory_line', 'action_set_found', AC),
        ('inventory_line', 'action_set_missing', AC),
        ('portfolio', 'action_submit', AC),
        ('portfolio', 'action_open_results_wizard', A),
        ('portfolio', 'action_cancel', AC),
        ('batch', 'action_open_suggest', AC),
        ('batch', 'action_open_import', AC),
        ('batch', 'action_receive', AC),
        ('batch', 'action_close_remaining', AC),
        ('batch', 'action_cancel', AC),
        ('batch_line', 'action_cancel_line', AC),
        ('endorsement', 'action_deliver', A),
        ('endorsement', 'action_cancel_draft', A),
        ('alt', 'action_cancel', AP),            # السداد المُقَرّ لا يلغيه إلا معتمد
        ('alt', 'action_link_payment', A),
        ('replacement', 'action_auto_allocate', A),
        ('replacement', 'action_confirm', A),
        ('replacement', 'action_cancel', A),
        ('bank_import', 'action_preview', A),
        ('bank_import', 'action_apply', A),
        ('bank_import', 'action_rematch', A),
        ('bank_import', 'action_cancel', A),
        ('book', 'action_activate', M),
        ('book', 'action_close', M),
        ('leaf', 'action_mark_damaged', A),
        ('settings', 'action_mark_live_as_recorded', M),
        ('obligation', 'action_cancel_manual', M),
    ]

    def test_06_server_refuses_what_the_table_forbids(self):
        F = self._fixtures()
        self.flush()
        problems = []
        for key, method, groups in self.SERVER_GATES:
            rec = F[key]
            for role in ROLES:
                exc = self._call(rec.with_user(self.users[role]), method)
                refused = isinstance(exc, AccessError)
                if allowed(role, groups):
                    # مسموح: قد يفشل لسبب حالة، لكن لا يجوز أن يُرفض بالصلاحية
                    if refused:
                        problems.append((key, method, role, 'رُفض رغم أنه مسموح: %s' % exc))
                else:
                    if not refused:
                        problems.append((key, method, role, 'لم يُرفض: %r' % exc))
                    elif 'يتطلب صلاحية' not in str(exc):
                        problems.append((key, method, role, 'رُفض برسالة غير واضحة: %s' % exc))
        self.assertFalse(problems, problems)

    def test_07_a_reader_cannot_change_custody_documents_by_rpc(self):
        """الثغرة التي كشفها الجدول: إجراءات الجرد والمحضر كانت تكتب بصلاحية مرتفعة بلا فحص دور."""
        F = self._fixtures()
        self.flush()
        reader = self.users['reader']
        inv_line = F['inventory_line']
        with self.fails(AccessError, 'يتطلب صلاحية'):
            inv_line.with_user(reader).action_set_found()
        with self.fails(AccessError, 'يتطلب صلاحية'):
            F['inventory'].with_user(reader).action_cancel()
        with self.fails(AccessError, 'يتطلب صلاحية'):
            F['batch_line'].with_user(reader).action_cancel_line()
        self.assertEqual(inv_line.state, 'pending')
        self.assertEqual(F['inventory'].state, 'counting')
        self.assertFalse(F['batch_line'].cancelled)
        # الأمين يعد ويلغي جرده، ولا يغلقه (الإغلاق للمحاسب)
        cust = self.users['custodian']
        inv_line.with_user(cust).action_set_found()
        self.assertEqual(inv_line.state, 'found')
        with self.fails(AccessError, 'يتطلب صلاحية'):
            F['inventory'].with_user(cust).action_close()

    def test_07b_draft_settlement_cancel_needs_an_accountant_but_a_done_one_an_approver(self):
        F = self._fixtures()
        ch = F['alt'].cheque_id
        draft = self.env['octa.cheque.alt.settlement'].create({
            'cheque_id': ch.id, 'kind': 'cash', 'date': self.d(0), 'payment_pending': True,
            'line_ids': [Command.create({'allocation_id': ch.allocation_ids[:1].id, 'amount': 100})]})
        self.flush()
        for role in ('reader', 'custodian'):
            with self.fails(AccessError, 'يتطلب صلاحية'):
                draft.with_user(self.users[role]).action_cancel()
        self.assertEqual(draft.state, 'draft')
        draft.with_user(self.users['accountant']).action_cancel()
        self.assertEqual(draft.state, 'cancelled')
        with self.fails(AccessError, 'معتمد مالي'):
            F['alt'].with_user(self.users['accountant']).action_cancel()
        self.assertEqual(F['alt'].state, 'done')

    def test_08_engine_methods_keep_their_gate(self):
        """كل دالة _do_* في المحرك تفحص الدور بنفسها (الدوال الخاصة لا تُستدعى بـ RPC، لكنها قد تُستدعى من مسار آخر)."""
        import inspect
        cls = type(self.env['octa.cheque'])
        missing = [n for n in dir(cls) if n.startswith('_do_') and n not in self.INTERNAL_DO
                   and '_require_group' not in inspect.getsource(getattr(cls, n))]
        self.assertFalse(missing, missing)

    # تُستدعى فقط من معالج الاستلام بعد فحصه
    INTERNAL_DO = {'_do_transfer_missing'}
