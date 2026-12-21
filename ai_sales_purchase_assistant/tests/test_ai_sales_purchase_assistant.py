import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from odoo import fields
from odoo.tests import TransactionCase, tagged

from ..models import aisp_markdown
from ..models.aisp_forecast import holt_forecast


class FakeBlock(SimpleNamespace):
    def to_dict(self):
        return dict(self.__dict__)


class FakeResponse:
    def __init__(self, blocks, stop_reason):
        self.content = [FakeBlock(**b) for b in blocks]
        self.stop_reason = stop_reason
        self.model = 'claude-opus-5-5'

    def to_dict(self):
        return {'content': [b.to_dict() for b in self.content]}


@tagged('post_install', '-at_install')
class TestAiSalesPurchaseAssistant(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.stock = cls.env['stock.warehouse'].search([('company_id', '=', cls.company.id)], limit=1).lot_stock_id
        cls.vendor_a = cls.env['res.partner'].create({'name': 'AISP Vendor A', 'is_company': True})
        cls.vendor_b = cls.env['res.partner'].create({'name': 'AISP Vendor B', 'is_company': True})
        cls.customer = cls.env['res.partner'].create({'name': 'AISP Customer 1', 'email': 'c1@example.com'})
        cls.customer2 = cls.env['res.partner'].create({'name': 'AISP Customer 2'})
        cls.widget = cls.env['product.product'].create({
            'name': 'AISP Widget', 'is_storable': True, 'list_price': 50.0, 'standard_price': 20.0,
            'seller_ids': [
                fields.Command.create({'partner_id': cls.vendor_a.id, 'price': 20.0, 'delay': 5}),
                fields.Command.create({'partner_id': cls.vendor_b.id, 'price': 22.0, 'delay': 3}),
            ],
        })
        cls.bolt = cls.env['product.product'].create({
            'name': 'AISP Bolt', 'is_storable': True, 'list_price': 2.0, 'standard_price': 0.5,
            'seller_ids': [fields.Command.create({'partner_id': cls.vendor_a.id, 'price': 0.5})],
        })
        cls.env['stock.quant']._update_available_quantity(cls.widget, cls.stock, 15)
        cls.env['stock.quant']._update_available_quantity(cls.bolt, cls.stock, 1000)
        today = fields.Datetime.now()
        # 10 weekly orders with growing demand, widget + bolt together
        for week in range(10):
            for partner in (cls.customer, cls.customer2):
                order = cls.env['sale.order'].create({
                    'partner_id': partner.id,
                    'order_line': [
                        fields.Command.create({'product_id': cls.widget.id, 'product_uom_qty': 5 + week}),
                        fields.Command.create({'product_id': cls.bolt.id, 'product_uom_qty': 10}),
                    ],
                })
                order.action_confirm()
                order.date_order = today - timedelta(days=7 * (10 - week))
        # purchase history for price alerts and vendor scores
        for price in (20.0, 21.0, 19.0):
            po = cls.env['purchase.order'].create({
                'partner_id': cls.vendor_a.id,
                'order_line': [fields.Command.create({'product_id': cls.widget.id, 'product_qty': 10,
                                                      'price_unit': price})],
            })
            po.button_confirm()
            po.order_line.price_unit = price

    def _refresh(self):
        self.env['aisp.dashboard']._refresh_company(self.company)

    def test_holt(self):
        level, trend = holt_forecast([10, 12, 14, 16, 18])
        self.assertGreater(trend, 0)
        self.assertGreater(level, 14)
        self.assertEqual(holt_forecast([]), (0.0, 0.0))

    def test_markdown_is_escaped(self):
        html = aisp_markdown.to_html('**hi** <script>alert(1)</script>\n\n| a | b |\n|---|---|\n| 1 | [x](/odoo/sale.order/1) |'
                                     '\n\n[bad](javascript:alert(1))')
        self.assertIn('<strong>hi</strong>', html)
        self.assertNotIn('<script>', html)
        self.assertIn('<table', html)
        self.assertIn('href="/odoo/sale.order/1"', html)
        self.assertNotIn('href="javascript', html)

    def test_forecast_and_rfq(self):
        self._refresh()
        fc = self.env['aisp.demand.forecast'].search([('product_id', '=', self.widget.id)])
        self.assertEqual(len(fc), 1)
        self.assertGreater(fc.daily_demand, 0)
        self.assertGreater(fc.trend_pct, 0, 'demand grows every week')
        self.assertIn(fc.state, ('out', 'critical', 'reorder'))
        self.assertGreater(fc.suggested_qty, 0)
        self.assertTrue(fc.vendor_id)
        action = fc.action_create_rfq()
        self.assertTrue(fc.purchase_line_id)
        self.assertEqual(fc.purchase_line_id.product_qty, fc.suggested_qty)
        self.assertEqual(action['res_model'], 'purchase.order')

    def test_vendor_score(self):
        self._refresh()
        score = self.env['aisp.vendor.score'].search([('partner_id', '=', self.vendor_a.id)])
        self.assertEqual(score.order_count, 3)
        self.assertTrue(0 <= score.score <= 100)
        self.assertEqual(self.vendor_a.aisp_vendor_grade, score.grade)

    def test_customers_and_affinity(self):
        self._refresh()
        self.assertTrue(self.customer.aisp_segment)
        self.assertEqual(self.customer.aisp_frequency, 10)
        self.assertGreater(self.customer.aisp_monetary, 0)
        rule = self.env['aisp.product.affinity'].search([('product_id', '=', self.widget.id),
                                                         ('related_product_id', '=', self.bolt.id)])
        # both products are in every order: lift is exactly 1, so no rule is kept
        self.assertFalse(rule)
        lonely = self.env['product.product'].create({'name': 'AISP Lonely', 'list_price': 3})
        cable = self.env['product.product'].create({'name': 'AISP Cable', 'list_price': 4})
        for _i in range(3):
            so = self.env['sale.order'].create({'partner_id': self.customer.id, 'order_line': [
                fields.Command.create({'product_id': lonely.id}), fields.Command.create({'product_id': cable.id})]})
            so.action_confirm()
        self.env['aisp.product.affinity']._refresh(self.company)
        rule = self.env['aisp.product.affinity'].search([('product_id', '=', lonely.id),
                                                         ('related_product_id', '=', cable.id)])
        self.assertTrue(rule)
        self.assertGreater(rule.lift, 1)
        quote = self.env['sale.order'].create({'partner_id': self.customer2.id, 'order_line': [
            fields.Command.create({'product_id': lonely.id})]})
        self.assertEqual(quote.aisp_suggestion_count, 1)
        action = quote.action_aisp_upsell()
        wizard = self.env['aisp.upsell.wizard'].browse(action['res_id'])
        self.assertEqual(wizard.line_ids.product_id, cable)
        wizard.line_ids.selected = True
        wizard.action_add()
        self.assertIn(cable, quote.order_line.product_id)

    def test_price_alert(self):
        po = self.env['purchase.order'].create({
            'partner_id': self.vendor_b.id,
            'order_line': [fields.Command.create({'product_id': self.widget.id, 'product_qty': 5,
                                                  'price_unit': 30.0})],
        })
        line = po.order_line
        self.assertAlmostEqual(line.aisp_hist_price, 20.0, places=2)
        self.assertTrue(line.aisp_price_alert)
        self.assertEqual(po.aisp_price_alert_count, 1)
        line.price_unit = 20.5
        self.assertFalse(line.aisp_price_alert)

    def test_tools(self):
        self._refresh()
        tools = self.env['aisp.tools']
        today = fields.Date.today()
        out, err, _rec = tools.execute('sales_summary', {
            'date_from': str(today - timedelta(days=120)), 'date_to': str(today), 'group_by': 'product'})
        self.assertFalse(err, out)
        data = json.loads(out)
        self.assertGreater(data['total_untaxed'], 0)
        self.assertIn('AISP Widget', [r['product'] for r in data['rows']])
        for name, args in [('purchase_summary', {'date_from': str(today - timedelta(days=30)),
                                                 'date_to': str(today), 'group_by': 'vendor'}),
                           ('reorder_suggestions', {}), ('search_products', {'query': 'AISP'}),
                           ('search_partners', {'query': 'AISP Customer'}),
                           ('customer_insights', {'partner_id': self.customer.id}),
                           ('customer_segments', {'filter': 'high_churn'}), ('vendor_ranking', {}),
                           ('vendor_ranking', {'product_id': self.widget.id}), ('price_alerts', {}),
                           ('cross_sell', {'product_ids': [self.widget.id]}),
                           ('open_documents', {'kind': 'rfqs'}), ('open_documents', {'kind': 'late_receipts'}),
                           ('open_documents', {'kind': 'overdue_invoices'})]:
            out, err, _rec = tools.execute(name, args)
            self.assertFalse(err, '%s: %s' % (name, out))
            json.loads(out)
        out, err, rec = tools.execute('create_draft_rfq', {'partner_id': self.vendor_b.id, 'lines': [
            {'product_id': self.widget.id, 'quantity': 7, 'price_unit': 21.5}]})
        self.assertFalse(err, out)
        self.assertEqual(rec.state, 'draft')
        self.assertEqual(rec.order_line.price_unit, 21.5)
        out, err, rec = tools.execute('create_draft_quotation', {'partner_id': self.customer.id, 'lines': [
            {'product_id': self.widget.id, 'quantity': 2}]})
        self.assertFalse(err, out)
        self.assertEqual(rec.state, 'draft')
        out, err, _rec = tools.execute('customer_insights', {'partner_id': 999999999})
        self.assertTrue(err)
        out, err, _rec = tools.execute('not_a_tool', {})
        self.assertTrue(err)

    def test_tools_respect_access_rights(self):
        salesman = self.env['res.users'].create({
            'name': 'AISP Salesman', 'login': 'aisp_salesman',
            'group_ids': [fields.Command.set([self.env.ref('sales_team.group_sale_salesman').id])],
        })
        self.assertTrue(salesman.has_group('ai_sales_purchase_assistant.group_aisp_user'))
        out, err, _rec = self.env['aisp.tools'].with_user(salesman).execute('purchase_summary', {
            'date_from': '2020-01-01', 'date_to': '2030-01-01', 'group_by': 'vendor'})
        self.assertTrue(err)
        self.assertIn('not allowed', out)
        data = self.env['aisp.dashboard'].with_user(salesman).get_dashboard_data()
        self.assertTrue(data['can_sale'])
        self.assertFalse(data['can_purchase'])

    def test_offline_chat(self):
        self._refresh()
        self.env['ir.config_parameter'].sudo().set_param('ai_sales_purchase_assistant.api_key', '')
        result = self.env['aisp.conversation'].ask('ما المنتجات التي يجب شراؤها؟')
        self.assertEqual(len(result['messages']), 2)
        answer = result['messages'][1]
        self.assertTrue(answer['is_offline'])
        self.assertIn('AISP Widget', answer['html'])
        data = self.env['aisp.conversation'].get_assistant_data(result['conversation_id'])
        self.assertEqual(len(data['messages']), 2)
        self.assertFalse(data['status']['available'])

    def test_claude_tool_loop(self):
        """The agent loop runs tools, replays the history unchanged and stores the answer."""
        responses = [
            FakeResponse([
                {'type': 'text', 'text': 'Checking.'},
                {'type': 'tool_use', 'id': 'toolu_1', 'name': 'search_products', 'input': {'query': 'AISP Widget'}},
            ], 'tool_use'),
            FakeResponse([{'type': 'text', 'text': '**AISP Widget** costs 50.'}], 'end_turn'),
        ]
        calls = []

        def fake_create(self_service, feature, messages, **kwargs):
            calls.append(json.loads(json.dumps(messages, default=str)))
            return responses[len(calls) - 1]

        Service = self.registry['aisp.ai.service']
        with patch.object(Service, 'is_available', lambda self: True), \
                patch.object(Service, 'create_message', fake_create):
            result = self.env['aisp.conversation'].ask('How much is the widget?')
        roles = [m['role'] for m in result['messages']]
        self.assertEqual(roles, ['user', 'tool', 'assistant'])
        self.assertIn('<strong>AISP Widget</strong>', result['messages'][-1]['html'])
        second = calls[1]
        self.assertEqual([m['role'] for m in second], ['user', 'assistant', 'user'])
        self.assertEqual(second[2]['content'][0]['tool_use_id'], 'toolu_1')
        self.assertIn('AISP Widget', second[2]['content'][0]['content'])
        conv = self.env['aisp.conversation'].browse(result['conversation_id'])
        history = json.loads(conv.sudo().api_messages)
        self.assertEqual(len(history), 4)

    def test_dashboard_and_brief(self):
        self._refresh()
        data = self.env['aisp.dashboard'].get_dashboard_data()
        self.assertEqual(len(data['charts']['months']), 12)
        self.assertIn('reorder', data['kpis'])
        self.assertTrue(data['lists']['reorder'])
        brief = self.env['aisp.dashboard'].generate_brief()
        self.assertEqual(brief['source'], 'local')
        self.assertEqual(self.env['aisp.dashboard'].get_dashboard_data()['brief']['html'], brief['html'])

    def test_text_wizard_template(self):
        so = self.env['sale.order'].search([('partner_id', '=', self.customer.id)], limit=1)
        action = so.action_aisp_followup_email()
        wizard = self.env['aisp.text.wizard'].browse(action['res_id'])
        self.assertEqual(wizard.source, 'template')
        self.assertIn(so.name, wizard.subject)
        wizard.action_insert_note()
        self.assertIn(so.name, so.message_ids[0].subject or '')
        action = self.widget.product_tmpl_id.action_aisp_generate_description()
        wizard = self.env['aisp.text.wizard'].browse(action['res_id'])
        wizard.body = '<p>Strong widget</p>'
        wizard.action_apply()
        self.assertEqual(self.widget.description_sale, 'Strong widget')
