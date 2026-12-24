# -*- coding: utf-8 -*-
{
    'name': "Real Estate Security",
    'sequence': 1,
    'summary': """ This module manage realestate access...
          """,
    'description': """ This module manage realestate access.
       """,
    'author': "OCTA TECH",
    'website': 'www.yourcompany.com',
    'category': 'Uncategorized',
    'version': '19.0.1.0.0',
    'license': 'LGPL-3',
    'depends': [
        'base',
        'sale',
        'sales_team',
    ],
    'data': [
        'security/realestate_security.xml',
        'security/ir.model.access.csv',
    ],
    'images': [
        'static/description/icon.png'
    ],

}
