# -*- coding: utf-8 -*-
"""اختبارات العهدة (نقل / جرد) والحوافظ."""
from odoo import Command
from odoo.exceptions import UserError, ValidationError, AccessError
from odoo.tests import tagged
from odoo.tools import mute_logger
import psycopg2

from .common import ChequeCase


@tagged('post_install', '-at_install', 'octa_cheque')
class TestCustody(ChequeCase):

    def mk_transfer(self, cheques, frm=None, to=None, **kw):
        tr = self.env['octa.cheque.transfer'].create({
            'from_location_id': (frm or self.loc).id, 'to_location_id': (to or self.loc2).id,
            'to_holder_id': self.env.user.id,
            'line_ids': [Command.create({'cheque_id': c.id}) for c in cheques], **kw})
        return tr

    def receive(self, tr, missing=()):
        res = tr.action_open_receive_wizard()
        wiz = self.env['octa.cheque.transfer.receive'].browse(res['res_id'])
        for line in wiz.line_ids:
            if line.cheque_id in missing:
                line.received = False
        wiz.action_confirm()
        self.flush()

    # ── نقل كامل ─────────────────────────────────────────────────
    def test_01_transfer_full(self):
        a, b = self.mk_open(), self.mk_open()
        tr = self.mk_transfer(a + b)
        self.assertEqual(tr.state, 'draft')
        self.assertEqual(a.location_id, self.loc, 'المسودة لا تغير العهدة')
        tr.action_send()
        self.flush()
        self.assertEqual(tr.state, 'sent')
        self.assertEqual(set((a + b).mapped('custody_type')), {'transit'})
        self.assertFalse((a + b).location_id)
        self.assertIn('custody_sent', self.events(a))
        # أثناء النقل: لا تقديم ولا تظهير ولا رد ولا استبدال
        with self.fails(UserError):
            self.present(a)
        with self.fails(UserError):
            a._do_return_customer(date=self.today)
        with self.fails(UserError):
            a._do_bank_keep(bank=self.bank_mine)
        with self.fails(UserError):
            a._do_mark_lost(reason='x')
        self.receive(tr)
        self.assertEqual(tr.state, 'received')
        self.assertEqual(set((a + b).mapped('custody_type')), {'company'})
        self.assertEqual(set((a + b).location_id.ids), {self.loc2.id})
        self.assertIn('custody_received', self.events(a))
        self.assertEqual(tr.line_count, 2)

    # ── استلام جزئي، ثم العثور أو الفقد ───────────────────────────
    def test_02_partial_receive_and_found(self):
        a, b = self.mk_open(), self.mk_open()
        tr = self.mk_transfer(a + b)
        tr.action_send()
        self.receive(tr, missing=b)
        self.assertEqual(tr.state, 'partial')
        self.assertEqual(a.custody_type, 'company')
        self.assertEqual(b.custody_type, 'transit', 'غير المستلم يبقى قيد النقل')
        self.assertEqual(b.follow_up, 'dispute')
        line_b = tr.line_ids.filtered(lambda l: l.cheque_id == b)
        self.assertEqual(line_b.state, 'missing')
        # لا يدخل شيك لم يُستلم في نقل جديد
        with mute_logger('odoo.sql_db'), self.fails(Exception):      # يرفضه فهرس فريد على مستوى قاعدة البيانات
            self.mk_transfer(b, frm=self.loc2, to=self.loc)
        line_b.action_found()
        self.flush()
        self.assertEqual((b.custody_type, b.location_id, b.follow_up), ('company', self.loc2, 'none'))
        self.assertEqual(tr.state, 'received')

    def test_03_not_found_goes_to_lost(self):
        a, b = self.mk_open(), self.mk_open()
        tr = self.mk_transfer(a + b)
        tr.action_send()
        self.receive(tr, missing=b)
        line_b = tr.line_ids.filtered(lambda l: l.cheque_id == b)
        res = line_b.action_not_found()
        self.flush()
        self.assertEqual((b.custody_type, b.location_id), ('company', self.loc), 'آخر موقع معروف')
        self.assertEqual(res['context']['default_action_key'], 'lost')
        b._do_mark_lost(reason='لم يُعثر عليه بعد النقل - محضر 12')
        self.flush()
        self.assertEqual(b.state, 'lost')

    def test_04_cancel_transfer(self):
        a = self.mk_open()
        tr = self.mk_transfer(a)
        tr.action_send()
        tr.action_cancel_transfer()
        self.flush()
        self.assertEqual((tr.state, a.custody_type, a.location_id), ('cancelled', 'company', self.loc))
        self.assertIn('custody_cancelled', self.events(a))
        # لا حذف لنقل مرسل
        tr2 = self.mk_transfer(a)
        tr2.action_send()
        with self.fails(UserError):
            tr2.unlink()

    def test_05_transfer_guards(self):
        a = self.mk_open()
        # الموقع نفسه
        with self.fails(ValidationError, 'يختلفا'):
            self.mk_transfer(a, frm=self.loc, to=self.loc)
        # شيك في موقع آخر
        with self.fails(ValidationError, 'ليس في عهدة'):
            self.mk_transfer(a, frm=self.loc2, to=self.loc)
        # شيك لدى البنك
        b = self.mk_open()
        self.present(b)
        with self.fails(ValidationError, 'ليس في عهدة'):
            self.mk_transfer(b)
        # شيك في نقل قائم لا يدخل نقلًا ثانيًا
        t1 = self.mk_transfer(a)
        with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.IntegrityError):
            self.mk_transfer(a)
            self.flush()
        # استلام: المُستلِم المحدد أو معتمد فقط
        t1.to_holder_id = self.users['accountant']
        t1.action_send()
        other = self._mk_user('chq_acc2', 'octa_cheque_management.group_cheque_accountant')
        Wiz = self.env['octa.cheque.transfer.receive']
        # كل مستخدم يفتح معالجه الخاص (المعالجات المؤقتة لا يقرؤها غير منشئها)
        res = t1.with_user(other).action_open_receive_wizard()
        wiz_other = Wiz.with_user(other).browse(res['res_id'])
        with self.fails(UserError, 'المُستلِم المحدد'):
            wiz_other.action_confirm()
        with self.fails(AccessError):
            Wiz.with_user(self.users['accountant']).browse(res['res_id']).read(['transfer_id'])
        res = t1.with_user(self.users['accountant']).action_open_receive_wizard()
        Wiz.with_user(self.users['accountant']).browse(res['res_id']).action_confirm()
        self.assertEqual(t1.state, 'received')

    def test_06_transfer_sod(self):
        a = self.mk_open()
        self.settings.segregation_of_duties = True
        tr = self.mk_transfer(a, from_holder_id=self.env.user.id)
        tr.action_send()
        res = tr.action_open_receive_wizard()
        wiz = self.env['octa.cheque.transfer.receive'].browse(res['res_id'])
        with self.fails(UserError, 'فصل المهام'):
            wiz.action_confirm()

    def test_07_custodian_cannot_collect(self):
        a = self.mk_open()
        self.present(a)
        with self.fails(AccessError):
            a.with_user(self.users['custodian'])._do_collect(date=self.today)
        # أمين العهدة ينقل ويحفظ
        b = self.mk_open()
        tr = self.mk_transfer(b)
        tr.with_user(self.users['custodian']).action_send()
        self.assertEqual(tr.state, 'sent')

    # ── الجرد ──────────────────────────────────────────────────
    def test_08_inventory(self):
        a, b, c = self.mk_open(number='001'), self.mk_open(number='002'), self.mk_open(number='003')
        elsewhere = self.mk_open(number='004')
        tr = self.mk_transfer(elsewhere)
        tr.action_send()
        self.receive(tr)                           # صار في الموقع 2
        inv = self.env['octa.cheque.inventory'].create({'location_id': self.loc.id})
        inv.action_start()
        self.assertEqual(inv.expected_count, 3)
        res = inv.action_open_scan_wizard()
        wiz = self.env['octa.cheque.inventory.scan'].browse(res['res_id'])
        wiz.numbers = '001\n002\n004\n999'
        wiz.action_apply()
        self.assertIn('زائد', wiz.result_text)
        self.assertIn('999', wiz.result_text)
        inv.invalidate_recordset()
        self.assertEqual((inv.found_count, inv.extra_count), (2, 1))
        inv.action_close()
        self.flush()
        self.assertEqual(inv.state, 'closed')
        self.assertEqual(inv.missing_count, 1)
        miss = inv.line_ids.filtered(lambda l: l.state == 'missing').cheque_id
        self.assertEqual(miss, c)
        self.assertIn('inventory_diff', self.events(c))
        self.assertEqual(c.state, 'open', 'فرق الجرد لا يغير حالة الشيك تلقائيًا')
        self.assertIn('inventory_diff', self.events(elsewhere))
        with self.fails(UserError):
            inv.unlink()

    # ── الحوافظ ────────────────────────────────────────────────
    def mk_portfolio(self, cheques, kind='collection', offset=0, **kw):
        return self.env['octa.cheque.portfolio'].create({
            'kind': kind, 'bank_id': self.bank_mine.id, 'journal_id': self.journal.id, 'date': self.d(offset),
            'bank_ref': 'إيصال 123', 'line_ids': [Command.create({'cheque_id': c.id}) for c in cheques], **kw})

    def test_09_portfolio_mixed_results(self):
        obs = [self.mk_ob(amount=1000 * (i + 1)) for i in range(3)]
        chs = [self.mk_open(amount=1000 * (i + 1), allocs=[(obs[i], 1000 * (i + 1))]) for i in range(3)]
        pf = self.mk_portfolio(chs)
        pf.action_submit()
        self.flush()
        self.assertEqual(pf.state, 'submitted')
        self.assertEqual((pf.line_count, pf.total_amount, pf.pending_count), (3, 6000, 3))
        self.assertEqual(pf.result_state, 'none', 'سُلّمت الحافظة ولم تصل أي نتيجة')
        for c in chs:
            self.assertEqual((c.custody_type, c.bank_position), ('bank', 'presented'))
            self.assertEqual(c.attempt_ids.state, 'presented')
        # نتائج مختلطة: محصّل / مرفوض / بلا نتيجة
        res = pf.action_open_results_wizard()
        wiz = self.env['octa.cheque.portfolio.result'].browse(res['res_id'])
        lines = {l.cheque_id: l for l in wiz.line_ids}
        lines[chs[0]].write({'result': 'collected', 'bank_ref': 'مق1'})
        lines[chs[1]].write({'result': 'rejected', 'reason_text': 'توقيع غير مطابق', 'fees': 50})
        wiz.action_apply()
        self.flush()
        self.assertEqual((chs[0].state, chs[1].state, chs[2].state), ('collected', 'rejected', 'open'))
        self.assertEqual(pf.state, 'submitted', 'تبقى مفتوحة ما دام شيك بلا نتيجة')
        self.assertEqual(pf.result_state, 'partial', 'حالة النتائج محسوبة: نتائج جزئية')
        self.assertEqual((pf.collected_amount, pf.rejected_amount, pf.pending_count), (1000, 2000, 1))
        self.assertEqual(chs[1].attempt_ids.fees, 50)
        # الباقي يُحصَّل فرديًا فتُغلق الحافظة
        chs[2]._do_collect(date=self.today)
        self.flush()
        self.assertEqual(pf.state, 'closed')
        self.assertEqual(pf.result_state, 'complete')
        self.assertEqual(obs[0].state, 'closed')
        self.assertEqual(obs[1].rejected_unsettled, 2000)
        # لا تعديل لسطور حافظة مُسلَّمة
        with self.fails(UserError):
            pf.line_ids[:1].unlink()
        with self.fails(UserError):
            pf.unlink()

    def test_10_portfolio_guards(self):
        future = self.mk_open(date_offset=20)
        # الآجل لا يُقدَّم في حافظة تحصيل
        with self.fails(ValidationError, 'الآجل'):
            self.mk_portfolio(future)
        # لكنه يُحفظ في حافظة حفظ
        pf = self.mk_portfolio(future, kind='safekeeping')
        pf.action_submit()
        self.flush()
        self.assertEqual((future.custody_type, future.bank_position), ('bank', 'safekeeping'))
        self.assertFalse(future.attempt_ids, 'حافظة الحفظ لا تنشئ محاولة تحصيل')
        self.assertEqual(pf.line_ids.state, 'kept')
        # حافظة تحصيل لاحقة في تاريخ الاستحقاق تقدّمه من حفظ البنك
        pf2 = self.mk_portfolio(future, offset=20)
        pf2.action_submit()
        self.flush()
        self.assertEqual(future.bank_position, 'presented')
        self.assertEqual(pf.line_ids.state, 'presented')
        # شيك ضمان لا يدخل حافظة
        g = self.mk_cheque(purpose='guarantee', guarantee_note='ض')
        g.action_approve_receipt()
        with self.fails(ValidationError, 'غير صالح'):
            self.mk_portfolio(g)
        # شيك واحد في حافظتين قائمتين
        a = self.mk_open()
        self.mk_portfolio(a)
        with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.IntegrityError):
            self.mk_portfolio(a)
            self.flush()

    def test_10b_an_endorsed_paper_cannot_enter_a_portfolio(self):
        c_ob = self.mk_ob(amount=40000)
        s_ob = self.mk_ob(partner=self.supplier, direction='payable', amount=40000)
        ch = self.mk_open(amount=40000, allocs=[(c_ob, 40000)])
        self.endorse(ch, self.supplier, [(s_ob, 40000)])
        # الورقة عند المورد: لا حافظة تحصيل ولا حافظة حفظ
        for kind in ('collection', 'safekeeping'):
            with self.fails(ValidationError, 'ليس في عهدة'):
                self.mk_portfolio([ch], kind=kind)
        self.flush()
        self.assertEqual((ch.custody_type, ch.endorsement_state), ('supplier', 'active'))
        self.assertFalse(ch.attempt_ids, 'لا محاولة تحصيل من بنك الشركة')

    def test_11_portfolio_all_or_nothing(self):
        a, b = self.mk_open(), self.mk_open()
        pf = self.mk_portfolio(a + b)
        # قبل التسليم تغيّر وضع b (قُدّم منفردًا)
        self.present(b)
        with self.fails(UserError):
            pf.action_submit()
        # لا أثر لتقديم a
        self.assertEqual((a.custody_type, a.bank_position), ('company', 'none'))
        self.assertFalse(a.attempt_ids)
        self.assertEqual(pf.state, 'draft')
        pf.action_cancel()
        self.assertEqual(pf.state, 'cancelled')

    def test_12_portfolio_withdraw(self):
        a = self.mk_open()
        pf = self.mk_portfolio(a)
        pf.action_submit()
        self.flush()
        a._do_withdraw_request(reason='العميل سدد نقدًا')
        a._do_withdraw_confirm(location=self.loc)
        self.flush()
        self.assertEqual(pf.line_ids.state, 'withdrawn')
        self.assertEqual(pf.state, 'closed')
        self.assertEqual(a.state, 'open')
