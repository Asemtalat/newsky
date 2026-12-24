# -*- coding: utf-8 -*-
{
    'name': "Customer Care",
    'summary': """Customer Care""",
    'description': """
       Customer Care
    """,
    'author': "OCTA-TECH",
    'website': "http://www.yourcompany.com",
    'category': 'crm',
    'version': '19.0.1.0.0',
    'license': 'LGPL-3',
    'depends': [
        'base','real_estate', 'sale'
    ],
    # always loaded
    'data': [
        'security/ir.model.access.csv',
        'security/groups.xml',
        'views/sale_order.xml',
        'wizard/cancel_reason.xml',
        'wizard/contract_give_away.xml',
        'wizard/contract_reschedul.xml',
    ],

}
