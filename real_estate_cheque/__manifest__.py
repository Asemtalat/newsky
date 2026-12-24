{
    'name': 'Cheques on Unit Contracts',
    'summary': 'Installments of the unit contract as obligations covered by cheques, receipt of all the cheques of a contract '
               'at once, and no cancellation of a contract that still holds cheques',
    'version': '19.0.1.0.0',
    'category': 'Accounting/Accounting',
    'author': 'OCTA TECH',
    'license': 'LGPL-3',
    'depends': ['octa_cheque_management', 'customers_care'],
    'data': [
        'security/ir.model.access.csv',
        'security/security.xml',
        'data/cron.xml',
        'wizard/contract_cheque_wizard.xml',
        'views/obligation_views.xml',
        'views/cheque_views.xml',
        'views/sale_order_views.xml',
    ],
    'post_init_hook': 'post_init_hook',
    'installable': True,
}
