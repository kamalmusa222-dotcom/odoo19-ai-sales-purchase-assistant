{
    'name': 'AI Sales & Purchase Assistant',
    'summary': 'Claude-powered assistant for sales and purchasing: chat with your data, demand forecast, '
               'smart reordering, vendor scoring, customer RFM & churn risk, cross-sell, price anomaly '
               'detection, AI e-mails and vendor document reading',
    'description': """
AI Sales & Purchase Assistant for Odoo 19
=========================================

* Chat assistant (Claude API with tool use) that answers questions on sales, purchase and stock data in Arabic or English, respects access rights and only creates draft quotations and RFQs.
* Demand forecast (trend-aware exponential smoothing), safety stock from demand variability and service level, reorder point and suggested quantity; one click creates RFQs grouped by the best vendor.
* Vendor scorecard: on-time rate, delay, fill rate, returns, price index, score and grade.
* Customer intelligence: RFM segments, churn risk, payment risk, expected next order.
* Cross-sell suggestions from market-basket analysis on quotations.
* Purchase price anomaly alerts.
* AI follow-up e-mails, product descriptions and vendor document reading.
* OWL dashboard with KPIs, charts and an AI daily brief.

All analytics work without an API key; the Claude features switch on when a key is set in Settings.
""",

    'version': '19.0.1.0.0',
    'category': 'Sales/Sales',
    'author': 'Kamal',
    'license': 'LGPL-3',
    'depends': ['sale_management', 'purchase_stock', 'mail'],
    'data': [
        'security/aisp_security.xml',
        'security/ir.model.access.csv',
        'data/ir_cron_data.xml',
        'views/aisp_conversation_views.xml',
        'views/aisp_forecast_views.xml',
        'views/aisp_vendor_score_views.xml',
        'views/aisp_affinity_views.xml',
        'views/aisp_ai_log_views.xml',
        'views/res_partner_views.xml',
        'views/sale_order_views.xml',
        'views/purchase_order_views.xml',
        'views/product_views.xml',
        'views/res_config_settings_views.xml',
        'wizard/aisp_upsell_wizard_views.xml',
        'wizard/aisp_text_wizard_views.xml',
        'wizard/aisp_document_import_views.xml',
        'views/aisp_client_actions.xml',
        'views/menus.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'ai_sales_purchase_assistant/static/src/**/*',
        ],
    },
    'installable': True,
    'application': True,
}
