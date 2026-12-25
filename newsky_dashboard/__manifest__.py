{
    'name': 'NewSky Real Estate Dashboard',
    'summary': 'Live 3D dashboard of the projects, units, contracts, collections, cheques and sales pipeline',
    'version': '19.0.2.0.0',
    'category': 'Hidden',
    'author': 'OCTA TECH',
    'license': 'LGPL-3',
    'depends': ['newsky_theme', 'customers_care', 'real_estate_crm'],
    'data': [
        'views/menus.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'newsky_dashboard/static/src/scss/dashboard.scss',
            'newsky_dashboard/static/src/js/project_scene.js',
            'newsky_dashboard/static/src/js/city_engine.js',
            'newsky_dashboard/static/src/js/city_model.js',
            'newsky_dashboard/static/src/js/city_view.js',
            'newsky_dashboard/static/src/js/dashboard.js',
            'newsky_dashboard/static/src/xml/dashboard.xml',
        ],
    },
    'installable': True,
}
