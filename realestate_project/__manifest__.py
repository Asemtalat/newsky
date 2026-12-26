# -*- coding: utf-8 -*-
{
    'name': "RealEstate Project",
    'sequence': 1,

    'summary': """  This module manage coding of units in realestate.
          """,
    'description': """
            This module manage coding of units in realestate
        """,
    'author': "octa tech",
    'website': 'www.yourcompnay',
    'category': 'sale',
    'version': '19.0.1.1.1',
    'license': 'LGPL-3',

    'depends': [
        'base',
        'sale',
        'product',
        'account',
        'account_payment',
        'account_accountant',
        'project',
        'crm',
        'account',
        'analytic',
        'sale_management',
        'sale_crm',
        'real_estate_security',
    ],
    'data': [
        'security/ir.model.access.csv',
        'security/security.xml',
        'views/product_project.xml',
        'views/project.xml',
        'views/image_preview.xml',
    ],

}
