{
    'name': 'NewSky Theme and Documents',
    'summary': 'Unified documents (reservation form, contract and payment plan, installment invoice, receipt voucher, cheque '
               'documents) and coloured 3D buttons',
    'version': '19.0.1.1.0',
    'category': 'Hidden',
    'author': 'OCTA TECH',
    'license': 'LGPL-3',
    'depends': ['real_estate_crm', 'customers_care', 'real_estate_cheque', 'archer_installment_penalty'],
    'data': [
        'views/sections.xml',
        'views/forms.xml',
        'report/layout.xml',
        'report/reservation.xml',
        'report/contract.xml',
        'report/invoice.xml',
        'report/payment.xml',
        'report/cheque_layout.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'newsky_theme/static/src/scss/buttons.scss',
            'newsky_theme/static/src/scss/sections.scss',
        ],
    },
    'post_init_hook': 'post_init_hook',
    'installable': True,
}
