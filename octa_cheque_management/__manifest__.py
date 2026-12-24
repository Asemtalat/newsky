# -*- coding: utf-8 -*-
{
    'name': 'Cheque Management',
    'summary': 'Full cycle of incoming and outgoing cheques: receipt, custody, bank, collection, rejection, endorsement, '
               'substitute settlement and replacement.',
    'description': """
Cheque Management
=================
* Customer and vendor cheques in all their states: company custody, bank safekeeping, collection, rejection,
  return, replacement and loss.
* Endorsement of a customer cheque to a vendor who collects it on its due date (same cheque, no new one).
* Partial or full substitute settlement that neither erases the rejection nor closes the custody of the cheque.
* Receipts for batches of cheques, bank slips, custody transfer and count, company cheque books.
* Import of the collection results from the bank file, with a preview and strict matching before approval
  (no automatic connection to any bank).
* Optional accounting posting with settings reviewed first; by default record and follow-up only, no entries.
* Advance payment without an existing obligation (from a customer or to a vendor), allocated later to the invoice.
* Cash withdrawal by a cheque in the name of a bearer: cash in transit until it is handed to the safe.
* Direct receipt / payment on an account (loan, tax, advance ...), and refunds by cheque against a credit note.
* Documented corrections: undo a wrong collection / cashing confirmation, allocation or cash handover.
""",
    'version': '19.0.1.1.0',
    'category': 'Accounting/Accounting',
    'author': 'Octa',
    'license': 'LGPL-3',
    'depends': ['base', 'mail', 'account'],
    'data': [
        'security/security.xml',
        'security/ir.model.access.csv',
        'security/rules.xml',
        'views/obligation_views.xml',
        'views/event_views.xml',
        'views/cheque_views.xml',
        'views/receipt_batch_views.xml',
        'views/portfolio_views.xml',
        'views/custody_views.xml',
        'views/flows_views.xml',
        'views/config_views.xml',
        'views/wizard_views.xml',
        'views/partner_views.xml',
        'views/report_wizard_views.xml',
        'views/menus.xml',
        'report/report_layout.xml',
        'report/report_actions.xml',
        'report/report_docs.xml',
        'report/report_statement.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'octa_cheque_management/static/src/scss/octa_cheque.scss',
            'octa_cheque_management/static/src/js/dashboard.js',
            'octa_cheque_management/static/src/xml/dashboard.xml',
        ],
    },
    'application': True,
    'installable': True,
}
