{
    "name": "Odoo Shopify Connector (GraphQL Powered)",
    "version": "1.0.0",
    "category": "eCommerce",
    "summary": "Shopify Integration for Odoo",

    "depends": ['account', 'delivery', 'sale_management', 'stock'],

    'data': [
        'security/group.xml',
        'security/ir.model.access.csv',

        'report/sale_report_views.xml',

        'wizards/operation_view.xml',
        'wizards/stock_return_views.xml',
        'wizards/marketplace_scope_wizard_views.xml',

        'views/marketplace_listing_item_view.xml',
        'views/marketplace_listing_view.xml',
        'views/product_view.xml',
        'views/marketplace_listing_image_view.xml',
        'views/sale_view.xml',
        'views/pricelist_view.xml',
        'views/account_move_view.xml',
        'views/stock_view.xml',
        'views/log_view.xml',
        'views/res_partner.xml',
        'views/order_workflow_view.xml',

        'views/collection_view.xml',
        'views/location_view.xml',
        'views/shopify_tags_view.xml',
        'views/shopify_image_view.xml',
        'views/delivery_carrier_view.xml',
        'views/shopify_payment_gateway_view.xml',
        'views/sale_order_view.xml',
        'views/shopify_product_category.xml',
        'views/product_category_view.xml',
        'views/shopify_product_type_view.xml',
        'views/shopify_sales_channels_view.xml',
        'views/payout_view.xml',
        'views/shopify_financial_workflow_config.xml',

        'wizards/cancel_order_in_marketplace_view.xml',
        'wizards/account_payment_register_views.xml',
        'wizards/shopify_payment_refund_wiz.xml',
        'wizards/shopify_sales_channels_wizard_view.xml',

        'data/ir_sequence_data.xml',
        'data/ir_cron.xml',
        'data/dashboard_data.xml',
        'data/data.xml',
        'data/fulfillment_status_data.xml',
        'data/shopify_payout_transaction_type.xml',
        'data/collection_condition_data.xml',

        'views/marketplace_queue_job_line_view.xml',
        'views/marketplace_queue_job_view.xml',
        'views/marketplace_instance_view.xml',
        'views/shopify_menuitem.xml',
        'views/marketplace_menuitems.xml',
    ],

    'images': ['static/description/icon.png'],

    'assets': {
        'web._assets_primary_variables': [
            'valutoria_online_sales_integrations/static/src/scss/primary_variables.scss',
        ],
        'web.assets_backend': [
            'valutoria_online_sales_integrations/static/src/js/chart_lib/apexcharts.min.js',
            'valutoria_online_sales_integrations/static/src/js/**/*',
            'valutoria_online_sales_integrations/static/src/css/dashboard.css',
            'valutoria_online_sales_integrations/static/src/scss/instance_dashboard.scss',
            'valutoria_online_sales_integrations/static/src/scss/kanban_image_view.scss',
            'valutoria_online_sales_integrations/static/src/scss/marketplace_scope_wizard.scss',
        ],
    },

    'external_dependencies': {
        'python': ['numpy', 'scipy', 'imagehash', 'PyWavelets'],
    },

    "cloc_exclude": [
        '**/*.css',
        '**/*.xml',
        'static/src/js/chart_lib/**/*',
        'static/description/**/*',
        'shopify/**/*',
        'imagehash/**/*',
    ],

    "author": "Valutoria",
    "website": "http://valutoria.com/",
    'support': 'support@valutoria.com',
    'maintainer': 'Valutoria',

    "description": """""",

    'demo': [],
    'license': 'OPL-1',
    'auto_install': False,
    'installable': True,
    'application': True,
}
