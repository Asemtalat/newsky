# -*- coding: utf-8 -*-
"""نقل تغطية تخصيص إلى التزام بديل (action_move): صريح، موثّق قبل/بعد، ولا يمسّ ورقة متداولة."""
from odoo.exceptions import UserError, AccessError
from odoo.tests import tagged

from .common import ChequeCase


@tagged('post_install', '-at_install', 'octa_cheque')
class TestAllocationMove(ChequeCase):

    def _setup(self, amount=100000, targets=(100000,)):
        old_ob = self.mk_ob(amount=amount, desc='قسط قديم')
        news = [self.mk_ob(amount=a, desc='قسط جديد %s' % i, days=60 + i) for i, a in enumerate(targets)]
        ch = self.mk_open(amount=amount, allocs=[(old_ob, amount)])
        return old_ob, news, ch

    def test_01_move_whole_allocation_logs_before_and_after(self):
        old_ob, (new_ob,), ch = self._setup()
        al = ch.allocation_ids
        news = al.action_move([(new_ob, 100000)], 'إعادة جدولة العقد')
        self.flush()
        self.assertEqual(al.state, 'released')
        self.assertEqual(al.superseded_by_id, news)
        self.assertEqual((old_ob.coverage_active, new_ob.coverage_active), (0, 100000))
        self.assertEqual(news.state, 'active')
        ev = ch.event_ids.filtered(lambda e: e.event_type == 'allocation_moved')
        self.assertTrue(ev, 'حدث النقل مسجّل')
        self.assertIn(old_ob.name, ev[0].note)
        self.assertIn(new_ob.name, ev[0].note)
        self.assertEqual(ev[0].reason, 'إعادة جدولة العقد')
        self.assertEqual(ch.state, 'open', 'الورقة نفسها لم تتغير')

    def test_02_split_one_allocation_over_two_obligations(self):
        old_ob, (n1, n2), ch = self._setup(targets=(75000, 25000))
        news = ch.allocation_ids.action_move([(n1, 75000), (n2, 25000)], 'تقسيم على قسطين')
        self.flush()
        self.assertEqual(len(news), 2)
        self.assertEqual((n1.coverage_active, n2.coverage_active), (75000, 25000))
        self.assertEqual(sum(ch.allocation_ids.filtered(lambda a: a.state == 'active').mapped('amount')), 100000)

    def test_03_cannot_move_more_than_the_allocation(self):
        old_ob, (new_ob,), ch = self._setup(targets=(150000,))
        with self.fails(UserError, 'يتجاوز'):
            ch.allocation_ids.action_move([(new_ob, 120000)], 'x')
        self.assertEqual(ch.allocation_ids.state, 'active', 'فشل النقل لا يترك نصف عملية')
        self.assertEqual(old_ob.coverage_active, 100000)

    def test_04_reason_required_and_same_obligation_refused(self):
        old_ob, (new_ob,), ch = self._setup()
        with self.fails(UserError, 'سبب'):
            ch.allocation_ids.action_move([(new_ob, 100000)], '  ')
        with self.fails(UserError, 'نفس الالتزام'):
            ch.allocation_ids.action_move([(old_ob, 100000)], 'x')

    def test_05_other_customer_obligation_refused(self):
        old_ob, _news, ch = self._setup()
        other = self.mk_ob(partner=self.cust2, amount=100000, desc='قسط عميل آخر')
        with self.fails(Exception, 'مدين الشيك|يخص'):
            ch.allocation_ids.action_move([(other, 100000)], 'x')
        self.assertEqual(ch.allocation_ids.state, 'active')

    def test_06_circulating_papers_are_not_moved(self):
        old_ob, (new_ob,), ch = self._setup()
        self.present(ch)
        with self.fails(UserError, 'ليس في عهدة الشركة'):
            ch.allocation_ids.action_move([(new_ob, 100000)], 'x')
        self.assertEqual(ch.allocation_ids.state, 'active')
        # الإبقاء لدى البنك للحفظ ليس أفضل حالًا
        self.back_from_bank_after_request(ch)
        ch._do_bank_keep(bank=self.bank_mine, journal=self.journal, date=self.d(0))
        self.flush()
        with self.fails(UserError, 'ليس في عهدة الشركة'):
            ch.allocation_ids.action_move([(new_ob, 100000)], 'x')

    def back_from_bank_after_request(self, ch):
        ch._do_withdraw_request(reason='سحب', date=self.d(0))
        self.flush()
        self.back_from_bank(ch)

    def test_07_rejected_paper_keeps_its_rejection_under_the_old_obligation(self):
        old_ob, (new_ob,), ch = self._setup()
        self.present(ch)
        self.reject(ch)
        self.back_from_bank(ch)
        self.assertEqual(ch.state, 'rejected')
        with self.fails(UserError, 'ليس في عهدة الشركة'):
            ch.allocation_ids.action_move([(new_ob, 100000)], 'x')
        self.assertEqual(old_ob.rejected_unsettled, 100000, 'النقل لا يُخفي الرفض')

    def test_08_endorsed_paper_is_not_moved(self):
        old_ob, (new_ob,), ch = self._setup()
        sup_ob = self.mk_ob(partner=self.supplier, amount=100000, direction='payable', desc='مستحق مورد')
        self.endorse(ch, self.supplier, [(sup_ob, 100000)])
        self.assertEqual(ch.endorsement_state, 'active')
        recv = ch.allocation_ids.filtered(lambda a: a.direction == 'receivable')
        with self.fails(UserError, 'ليس في عهدة الشركة'):
            recv.action_move([(new_ob, 100000)], 'x')

    def test_09_released_allocation_can_be_moved_once_and_only_once(self):
        old_ob, (n1, n2), ch = self._setup(targets=(100000, 100000))
        al = ch.allocation_ids
        al.action_release(reason='تهيئة إعادة جدولة')
        self.flush()
        self.assertFalse(al.superseded_by_id)
        al.action_move([(n1, 100000)], 'نقل بعد إعادة الجدولة')
        self.flush()
        self.assertTrue(al.superseded_by_id)
        with self.fails(UserError, 'نُقلت سابقًا'):
            al.action_move([(n2, 100000)], 'مرة ثانية')

    def test_10_collected_paper_is_not_moved(self):
        old_ob, (new_ob,), ch = self._setup()
        self.present(ch)
        self.collect(ch)
        with self.fails(UserError):
            ch.allocation_ids.action_move([(new_ob, 100000)], 'x')

    def test_11_needs_accountant_group(self):
        old_ob, (new_ob,), ch = self._setup()
        reader = self.users['reader']
        with self.fails(AccessError):
            ch.allocation_ids.with_user(reader).action_move([(new_ob, 100000)], 'x')
