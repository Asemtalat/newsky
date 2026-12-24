# -*- coding: utf-8 -*-
"""Shared helpers for the cheque engine.

* ``engine()``  : in-process guard. State/identity fields of a cheque can only be
  written by engine methods that run inside ``with engine():``. A ContextVar is
  used (not the ORM context) so an RPC client can never switch the guard on.
* ``add_business_days`` : date arithmetic honouring weekend days / holidays.
* ``EVENT_TYPES`` and the transition matrix constants (used by the code and by
  the generated documentation).
"""
import contextlib
import contextvars
from datetime import timedelta

from odoo.fields import Domain

_ENGINE = contextvars.ContextVar('octa_cheque_engine', default=0)


@contextlib.contextmanager
def engine():
    token = _ENGINE.set(_ENGINE.get() + 1)
    try:
        yield
    finally:
        _ENGINE.reset(token)


def in_engine():
    return _ENGINE.get() > 0


_SOD = contextvars.ContextVar('octa_cheque_sod_done', default=0)


@contextlib.contextmanager
def sod_done():
    """يُستخدم عندما يكون فصل المهام قد طُبّق فعلًا على مستند أعلى (محضر / استبدال)، فلا يُعاد على سجلاته الفرعية.
    ContextVar داخلي لا يمكن لعميل RPC تفعيله."""
    token = _SOD.set(_SOD.get() + 1)
    try:
        yield
    finally:
        _SOD.reset(token)


def is_sod_done():
    return _SOD.get() > 0


def add_business_days(start, days, weekend=(4, 5), holidays=()):
    """Return ``start`` + ``days`` working days (weekday(): Monday == 0)."""
    if not start:
        return start
    current = start
    remaining = max(int(days or 0), 0)
    holidays = set(holidays or ())
    while remaining > 0:
        current += timedelta(days=1)
        if current.weekday() in weekend or current in holidays:
            continue
        remaining -= 1
    # if the result itself falls on a non working day, move to the next working day
    while days and (current.weekday() in weekend or current in holidays):
        current += timedelta(days=1)
    return current


def bool_search(operator, value, positive):
    """نطاق بحث لحقل Boolean محسوب. Odoo 19 يمرّر (in / not in) مع مجموعة قيم، وتبقى (= / !=) مدعومة.
    ``positive`` هو النطاق الذي يعبّر عن «القيمة True»."""
    if operator in ('=', '!='):
        value = [bool(value)]
        operator = 'in' if operator == '=' else 'not in'
    if operator not in ('in', 'not in'):
        return NotImplemented
    wanted = {bool(v) for v in value}
    if operator == 'not in':
        wanted = {True, False} - wanted
    if wanted == {True, False}:
        return Domain.TRUE
    if wanted == {True}:
        return Domain(positive)
    if wanted == {False}:
        return ~Domain(positive)
    return Domain.FALSE


def norm_number(value):
    """Normalise a cheque / account number for comparison: strip blanks,
    keep leading zeros (they are significant)."""
    return (value or '').replace(' ', '').replace('-', '').strip().upper()


DIRECTIONS = [('in', 'Incoming'), ('out', 'Outgoing')]
PURPOSES = [('payment', 'Settlement'), ('guarantee', 'Guarantee')]

# نوع الشيك من حيث علاقته بالالتزامات (يُحدَّد صراحة عند الإنشاء ويُقفل بعد الاعتماد؛ لا يُستنتج من غياب التخصيص):
#   obligation       : سداد التزامات (السلوك المعتاد: تخصيص ثم أثر محاسبي عند التحصيل / الصرف)
#   advance          : دفعة مقدمة بلا التزام قائم (عميل أو مورد) تُخصَّص لاحقًا على الفاتورة عند ظهورها
#   cash_withdrawal  : سحب نقدي بشيك باسم حامل (موظف) لتغذية الخزنة؛ لا يُخصَّص لالتزامات
#   direct           : قبض / صرف مباشر على حساب: لا التزام يقابله ولا يُنتظر له التزام (مصروف، ضريبة، قسط قرض، رد مبلغ،
#                      رأس مال، إيراد آخر ...)؛ لا يُخصَّص ولا يبقى له رصيد يُتابَع
def join_list(env, items, sep=','):
    """Join names with the separator of the user's language."""
    if (env.lang or '').startswith('ar'):
        sep = {',': '،', ';': '؛'}[sep]
    return (sep + ' ').join(items)


def field_labels(env, model, fname):
    """{value: label} of a selection field in the user's language."""
    return dict(env[model]._fields[fname]._description_selection(env))


PAYMENT_KINDS = [
    ('obligation', 'Obligation Settlement'),
    ('advance', 'Advance payment (no obligation)'),
    ('cash_withdrawal', 'Cash Withdrawal to Fund the Safe'),
    ('direct', 'Direct receipt / payment on an account'),
]
# أنواع لا تُخصَّص لالتزامات إطلاقًا
NO_ALLOCATION_KINDS = ('cash_withdrawal', 'direct')

STATES = [
    ('draft', 'Draft'),
    ('open', 'Open'),
    ('collected', 'Collected'),
    ('cashed', 'Cashed'),
    ('rejected', 'Rejected'),
    ('returned', 'Returned'),
    ('replaced', 'Replaced'),
    ('cancelled', 'Cancelled'),
    ('lost', 'Lost / Damaged'),
]
FINAL_STATES = ('collected', 'cashed', 'returned', 'replaced', 'cancelled')
# states in which the paper still represents live coverage of an obligation
COVERING_STATES = ('open',)

CUSTODY_TYPES = [
    ('company', 'With the Company'),
    ('bank', 'With the Bank'),
    ('supplier', 'With the Vendor'),
    ('customer', 'With the Customer'),
    ('transit', 'In Transit'),
]

BANK_POSITIONS = [
    ('none', 'Outside the Bank'),
    ('safekeeping', 'Kept at the Bank'),
    ('presented', 'Presented for Collection'),
]

FOLLOW_UP = [
    ('none', 'None'),
    ('recovery', 'Urgent Recovery'),
    ('legal', 'Legal follow-up (recorded)'),
    ('dispute', 'Dispute'),
]

OUT_STAGES = [
    ('approved', 'Approved'),
    ('written', 'Written'),
    ('signed', 'Signed'),
    ('delivered', 'Delivered to Vendor'),
]

EVENT_TYPES = [
    ('created', 'Create'),
    ('receipt_approved', 'Approve Receipt'),
    ('issue_approved', 'Approve Issue'),
    ('issue_written', 'Write the Cheque'),
    ('issue_signed', 'Sign the Cheque'),
    ('issue_delivered', 'Deliver to Vendor'),
    ('issue_cashed', 'Confirmed Payment'),
    ('issue_returned', 'Returned by Vendor'),
    ('issue_bank_rejected', 'Bank rejection of a company cheque'),
    ('stop_requested', 'Request Stop Payment'),
    ('stop_confirmed', 'Bank reply: stopped'),
    ('stop_denied', 'Bank reply: could not stop'),
    ('custody_sent', 'Custody Sent'),
    ('custody_received', 'Receive custody'),
    ('custody_cancelled', 'Cancel a custody transfer'),
    ('bank_keep', 'Deliver to Bank for Safekeeping'),
    ('presented', 'Present for Collection'),
    ('re_presented', 'Present Again'),
    ('withdraw_requested', 'Request Withdrawal from Bank'),
    ('withdraw_confirmed', 'Confirm the recovery of the original'),
    ('withdraw_cancelled', 'Cancel Withdrawal Request'),
    ('collected', 'Confirmed Collection'),
    ('rejected', 'Rejected by the Bank'),
    ('endorsed', 'Endorse to Vendor'),
    ('endorsement_collected', 'Vendor Confirmed Collection'),
    ('endorsement_returned', 'Original returned by the vendor before presentation'),
    ('endorsement_bounced', 'Rejected after Endorsement, Original Returned'),
    ('returned_customer', 'Return to Customer'),
    ('replaced', 'Replace'),
    ('alt_settled', 'Substitute Settlement'),
    ('alt_cancelled', 'Cancel a substitute settlement'),
    ('lost', 'Loss / Damage'),
    ('found', 'Original Found'),
    ('dispute', 'Dispute / Follow-up'),
    ('legal_followup', 'Recorded Legal Follow-up'),
    ('guarantee_converted', 'Convert Guarantee to Settlement'),
    ('guarantee_released', 'Return the guarantee cheque'),
    ('cancelled', 'Cancel'),
    ('allocation_added', 'Add Allocation'),
    ('allocation_released', 'Stop an Allocation'),
    ('allocation_moved', 'Move an Allocation'),
    ('accounting_posted', 'Accounting Posting'),
    ('accounting_reversed', 'Accounting Reversal'),
    ('accounting_pending', 'Posting Pending'),
    ('advance_posted', 'Advance payment booking'),
    ('advance_applied', 'Allocate an advance payment to an obligation'),
    ('advance_closed', 'Close an advance balance (refund / settlement outside the cheques)'),
    ('advance_reopened', 'Reopen an advance balance'),
    ('cash_received', 'Withdrawn cash received in the safe'),
    ('cash_shortage', 'Withdrawn cash received with a shortage'),
    ('cash_receive_reversed', 'Undo cash handover (correction)'),
    ('confirmation_reversed', 'Undo collection / payment (correction)'),
    ('inventory_diff', 'Count Difference'),
    ('opening_approved', 'Approve Opening Balance'),
    ('correction', 'Correction Recorded'),
    ('note', 'Follow-up Note'),
]

# ---------------------------------------------------------------------------
# Transition matrix: action -> (directions, allowed source states)
# It is enforced server-side by ``octa.cheque._guard`` and documented in the
# README (generated from this table).
# ---------------------------------------------------------------------------
ACTION_MATRIX = {
    # incoming
    'approve_receipt':   {'dirs': ('in',),  'states': ('draft',)},
    'transfer_out':      {'dirs': ('in', 'out'), 'states': ('open', 'rejected')},
    'bank_keep':         {'dirs': ('in',),  'states': ('open', 'rejected')},
    'present':           {'dirs': ('in',),  'states': ('open', 'rejected')},
    'withdraw_request':  {'dirs': ('in',),  'states': ('open',)},
    'withdraw_confirm':  {'dirs': ('in',),  'states': ('open', 'rejected')},
    'withdraw_cancel':   {'dirs': ('in',),  'states': ('open',)},
    'collect':           {'dirs': ('in',),  'states': ('open',)},
    'reject':            {'dirs': ('in',),  'states': ('open',)},
    'endorse':           {'dirs': ('in',),  'states': ('open',)},
    'endorse_collect':   {'dirs': ('in',),  'states': ('open',)},
    'endorse_return':    {'dirs': ('in',),  'states': ('open',)},
    'endorse_bounce':    {'dirs': ('in',),  'states': ('open',)},
    'endorse_paper_back': {'dirs': ('in',), 'states': ('rejected',)},
    'return_customer':   {'dirs': ('in',),  'states': ('open', 'rejected')},
    # outgoing
    'approve_issue':     {'dirs': ('out',), 'states': ('draft',)},
    'write_out':         {'dirs': ('out',), 'states': ('open',)},
    'sign_out':          {'dirs': ('out',), 'states': ('open',)},
    'deliver_out':       {'dirs': ('out',), 'states': ('open',)},
    'cash_out':          {'dirs': ('out',), 'states': ('open', 'rejected')},
    'cash_receive':      {'dirs': ('out',), 'states': ('cashed',)},
    'cash_receive_undo': {'dirs': ('out',), 'states': ('cashed',)},
    'supplier_return':   {'dirs': ('out',), 'states': ('open', 'rejected')},
    'bank_reject_out':   {'dirs': ('out',), 'states': ('open', 'rejected')},
    'stop_request':      {'dirs': ('out',), 'states': ('open',)},
    'stop_reply':        {'dirs': ('out',), 'states': ('open',)},
    'cancel_before_delivery': {'dirs': ('out',), 'states': ('draft', 'open')},
    'void_stopped':      {'dirs': ('out',), 'states': ('open',)},
    # both
    'approve_opening':   {'dirs': ('in', 'out'), 'states': ('draft',)},
    'cancel_draft':      {'dirs': ('in', 'out'), 'states': ('draft',)},
    'replace':           {'dirs': ('in', 'out'), 'states': ('open', 'rejected')},
    'alt_settle':        {'dirs': ('in', 'out'), 'states': ('open', 'rejected')},
    'mark_lost':         {'dirs': ('in', 'out'), 'states': ('open', 'rejected')},
    'found':             {'dirs': ('in', 'out'), 'states': ('lost',)},
    'follow_up':         {'dirs': ('in', 'out'), 'states': ('open', 'rejected', 'lost')},
    'guarantee_convert': {'dirs': ('in',),  'states': ('open',)},
    'guarantee_release': {'dirs': ('in',),  'states': ('open',)},
    'set_kind':          {'dirs': ('in', 'out'), 'states': ('open', 'rejected', 'collected', 'cashed')},
    'direct_account':    {'dirs': ('in', 'out'), 'states': ('open', 'rejected', 'collected', 'cashed')},
    'adv_close':         {'dirs': ('in', 'out'), 'states': ('collected', 'cashed')},
    'adv_reopen':        {'dirs': ('in', 'out'), 'states': ('collected', 'cashed')},
    'confirm_undo':      {'dirs': ('in', 'out'), 'states': ('collected', 'cashed')},
    'alloc_release':     {'dirs': ('in', 'out'), 'states': ('open',)},
    'correct_amount':    {'dirs': ('in', 'out'), 'states': ('open', 'rejected')},
}
