"""Tools the chat assistant can call.

Every tool runs with the *current user's* environment, so Odoo access rights
and record rules apply: a salesperson cannot read purchase data through the
assistant. Write tools only create drafts that a person must confirm.
"""
import json
import logging
from datetime import date, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

_logger = logging.getLogger(__name__)

DATE = {'type': 'string', 'description': 'ISO date YYYY-MM-DD'}

TOOLS = [
    {
        'name': 'sales_summary',
        'description': 'Confirmed sales (untaxed, company currency) between two dates, grouped by product, '
                       'customer, salesperson, category or month. Use for any question about revenue, '
                       'best sellers, top customers or sales trends.',
        'input_schema': {
            'type': 'object',
            'properties': {
                'date_from': DATE, 'date_to': DATE,
                'group_by': {'type': 'string', 'enum': ['product', 'customer', 'salesperson', 'category', 'month']},
                'limit': {'type': 'integer', 'description': 'Max rows, default 10'},
            },
            'required': ['date_from', 'date_to', 'group_by'],
        },
    },
    {
        'name': 'purchase_summary',
        'description': 'Confirmed purchases (untaxed) between two dates grouped by product, vendor, category '
                       'or month.',
        'input_schema': {
            'type': 'object',
            'properties': {
                'date_from': DATE, 'date_to': DATE,
                'group_by': {'type': 'string', 'enum': ['product', 'vendor', 'category', 'month']},
                'limit': {'type': 'integer'},
            },
            'required': ['date_from', 'date_to', 'group_by'],
        },
    },
    {
        'name': 'reorder_suggestions',
        'description': 'Products to buy now from the demand forecast: stock, daily demand, trend, days of '
                       'cover, expected stock-out date, suggested quantity and best vendor.',
        'input_schema': {
            'type': 'object',
            'properties': {
                'only_urgent': {'type': 'boolean', 'description': 'Only out of stock / critical / reorder'},
                'limit': {'type': 'integer'},
            },
        },
    },
    {
        'name': 'search_products',
        'description': 'Find products by name, internal reference or barcode. Returns ids, prices, cost, '
                       'stock on hand, forecast stock and vendors.',
        'input_schema': {
            'type': 'object',
            'properties': {'query': {'type': 'string'}, 'limit': {'type': 'integer'}},
            'required': ['query'],
        },
    },
    {
        'name': 'search_partners',
        'description': 'Find customers or vendors by name, e-mail, phone or VAT. Returns ids needed by the '
                       'draft tools.',
        'input_schema': {
            'type': 'object',
            'properties': {
                'query': {'type': 'string'},
                'kind': {'type': 'string', 'enum': ['customer', 'vendor', 'any']},
            },
            'required': ['query'],
        },
    },
    {
        'name': 'customer_insights',
        'description': 'Profile of one customer: RFM segment, churn risk, payment risk, overdue amount, '
                       'expected next order, top products and recent orders.',
        'input_schema': {
            'type': 'object',
            'properties': {'partner_id': {'type': 'integer'}},
            'required': ['partner_id'],
        },
    },
    {
        'name': 'customer_segments',
        'description': 'Customers by segment or risk: champions, at-risk customers, high churn risk, high '
                       'payment risk, or customers expected to order soon.',
        'input_schema': {
            'type': 'object',
            'properties': {
                'filter': {'type': 'string',
                           'enum': ['champion', 'loyal', 'at_risk', 'lost', 'new', 'high_churn',
                                    'high_payment_risk', 'due_to_order']},
                'limit': {'type': 'integer'},
            },
            'required': ['filter'],
        },
    },
    {
        'name': 'vendor_ranking',
        'description': 'Vendor scorecard (on-time %, delay, fill rate, returns, price index, score, grade). '
                       'With product_id: the vendors and prices for that product.',
        'input_schema': {
            'type': 'object',
            'properties': {'product_id': {'type': 'integer'}, 'limit': {'type': 'integer'}},
        },
    },
    {
        'name': 'price_alerts',
        'description': 'Purchase order lines priced well above the 12-month average for the product.',
        'input_schema': {'type': 'object', 'properties': {'limit': {'type': 'integer'}}},
    },
    {
        'name': 'cross_sell',
        'description': 'Products often bought together with the given products (market-basket analysis).',
        'input_schema': {
            'type': 'object',
            'properties': {'product_ids': {'type': 'array', 'items': {'type': 'integer'}}},
            'required': ['product_ids'],
        },
    },
    {
        'name': 'open_documents',
        'description': 'Open quotations, unconfirmed RFQs, late deliveries, late receipts and overdue '
                       'customer invoices - the to-do list.',
        'input_schema': {
            'type': 'object',
            'properties': {
                'kind': {'type': 'string', 'enum': ['quotations', 'rfqs', 'late_deliveries', 'late_receipts',
                                                     'overdue_invoices']},
                'limit': {'type': 'integer'},
            },
            'required': ['kind'],
        },
    },
    {
        'name': 'create_draft_quotation',
        'description': 'Create a DRAFT quotation (never confirmed) for a customer. Use ids from '
                       'search_partners / search_products. Tell the user it is a draft to review.',
        'input_schema': {
            'type': 'object',
            'properties': {
                'partner_id': {'type': 'integer'},
                'lines': {'type': 'array', 'items': {
                    'type': 'object',
                    'properties': {'product_id': {'type': 'integer'}, 'quantity': {'type': 'number'}},
                    'required': ['product_id', 'quantity']}},
                'note': {'type': 'string'},
            },
            'required': ['partner_id', 'lines'],
        },
    },
    {
        'name': 'create_draft_rfq',
        'description': 'Create a DRAFT request for quotation (purchase) for a vendor. Price is optional '
                       '(vendor pricelist is used otherwise). Never confirms it.',
        'input_schema': {
            'type': 'object',
            'properties': {
                'partner_id': {'type': 'integer'},
                'lines': {'type': 'array', 'items': {
                    'type': 'object',
                    'properties': {'product_id': {'type': 'integer'}, 'quantity': {'type': 'number'},
                                   'price_unit': {'type': 'number'}},
                    'required': ['product_id', 'quantity']}},
            },
            'required': ['partner_id', 'lines'],
        },
    },
]


class AispTools(models.AbstractModel):
    _name = 'aisp.tools'
    _description = 'AI Assistant Tools'

    @api.model
    def get_tools(self):
        return TOOLS

    @api.model
    def execute(self, name, args):
        """Run a tool; returns (json_text, is_error, created_record_or_None)."""
        method = getattr(self, '_tool_%s' % name, None)
        if not method or name not in {t['name'] for t in TOOLS}:
            return json.dumps({'error': 'Unknown tool %s' % name}), True, None
        try:
            with self.env.cr.savepoint():
                result = method(**(args or {}))
        except AccessError:
            return json.dumps({'error': 'The current user is not allowed to read this data. '
                                        'Tell the user they lack the access right.'}), True, None
        except (UserError, ValidationError, TypeError, ValueError, KeyError) as e:
            return json.dumps({'error': str(e)}), True, None
        created = result.pop('_record', None) if isinstance(result, dict) else None
        return json.dumps(result, default=str, ensure_ascii=False), False, created

    # --------------------------------------------------------------- helpers
    @staticmethod
    def _limit(limit, default=10, maximum=50):
        try:
            return max(1, min(int(limit or default), maximum))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _date(value, default):
        try:
            return fields.Date.to_date(value) if value else default
        except ValueError:
            return default

    @staticmethod
    def _label(key):
        if hasattr(key, 'display_name'):
            return key.display_name
        if hasattr(key, 'strftime'):
            return key.strftime('%Y-%m')
        return str(key)

    def _money(self, amount):
        return round(amount or 0.0, 2)

    @api.model
    def _url(self, record):
        return '/odoo/%s/%s' % (record._name, record.id)

    # ----------------------------------------------------------------- tools
    def _tool_sales_summary(self, date_from, date_to, group_by='product', limit=10):
        d_from = self._date(date_from, date.today().replace(day=1))
        d_to = self._date(date_to, date.today())
        field = {'product': 'product_id', 'customer': 'commercial_partner_id', 'salesperson': 'user_id',
                 'category': 'categ_id', 'month': 'date:month'}[group_by]
        domain = [('state', '=', 'sale'), ('company_id', 'in', self.env.companies.ids),
                  ('date', '>=', fields.Datetime.to_datetime(d_from)),
                  ('date', '<', fields.Datetime.to_datetime(d_to + timedelta(days=1)))]
        Report = self.env['sale.report']
        total = Report._read_group(domain, [], ['price_subtotal:sum', 'name:count_distinct'])[0]
        order = 'date:month asc' if group_by == 'month' else 'price_subtotal:sum desc'
        rows = Report._read_group(domain, [field], ['price_subtotal:sum', 'product_uom_qty:sum',
                                                    'name:count_distinct'],
                                  order=order, limit=None if group_by == 'month' else self._limit(limit))
        return {
            'currency': self.env.company.currency_id.name,
            'period': [str(d_from), str(d_to)],
            'total_untaxed': self._money(total[0]),
            'orders': total[1],
            'rows': [{
                group_by: self._label(key),
                'id': key.id if hasattr(key, 'id') else None,
                'untaxed': self._money(amount),
                'quantity': round(qty, 2),
                'orders': count,
            } for key, amount, qty, count in rows],
        }

    def _tool_purchase_summary(self, date_from, date_to, group_by='product', limit=10):
        d_from = self._date(date_from, date.today().replace(day=1))
        d_to = self._date(date_to, date.today())
        field = {'product': 'product_id', 'vendor': 'commercial_partner_id', 'category': 'category_id',
                 'month': 'date_order:month'}[group_by]
        domain = [('state', '=', 'purchase'), ('company_id', 'in', self.env.companies.ids),
                  ('date_order', '>=', fields.Datetime.to_datetime(d_from)),
                  ('date_order', '<', fields.Datetime.to_datetime(d_to + timedelta(days=1)))]
        Report = self.env['purchase.report']
        total = Report._read_group(domain, [], ['untaxed_total:sum', 'order_id:count_distinct'])[0]
        order = 'date_order:month asc' if group_by == 'month' else 'untaxed_total:sum desc'
        rows = Report._read_group(domain, [field], ['untaxed_total:sum', 'qty_ordered:sum',
                                                    'order_id:count_distinct'],
                                  order=order, limit=None if group_by == 'month' else self._limit(limit))
        return {
            'currency': self.env.company.currency_id.name,
            'period': [str(d_from), str(d_to)],
            'total_untaxed': self._money(total[0]),
            'orders': total[1],
            'rows': [{
                group_by: self._label(key),
                'id': key.id if hasattr(key, 'id') else None,
                'untaxed': self._money(amount),
                'quantity': round(qty, 2),
                'orders': count,
            } for key, amount, qty, count in rows],
        }

    def _tool_reorder_suggestions(self, only_urgent=True, limit=15):
        domain = [('company_id', 'in', self.env.companies.ids)]
        domain.append(('state', 'in', ['out', 'critical', 'reorder']) if only_urgent
                      else ('state', '!=', 'no_demand'))
        recs = self.env['aisp.demand.forecast'].search(domain, limit=self._limit(limit, 15))
        return {'currency': self.env.company.currency_id.name, 'items': [{
            'product_id': r.product_id.id, 'product': r.product_id.display_name,
            'status': dict(r._fields['state'].selection).get(r.state),
            'on_hand': r.qty_available, 'forecast_stock': round(r.qty_forecast, 2),
            'daily_demand': round(r.daily_demand, 2), 'weekly_trend_pct': round(r.trend_pct, 1),
            'days_of_cover': round(r.days_of_cover, 1) if r.days_of_cover < 9999 else None,
            'stockout_date': r.stockout_date, 'lead_days': r.lead_days,
            'suggested_qty': r.suggested_qty, 'suggested_value': self._money(r.suggested_value),
            'vendor_id': r.vendor_id.id or None, 'vendor': r.vendor_id.display_name or None,
            'vendor_grade': r.vendor_grade or None,
        } for r in recs]}

    def _tool_search_products(self, query, limit=10):
        products = self.env['product.product'].search(
            ['|', '|', ('name', 'ilike', query), ('default_code', 'ilike', query), ('barcode', '=', query)],
            limit=self._limit(limit))
        return {'products': [{
            'id': p.id, 'name': p.display_name, 'internal_ref': p.default_code or None,
            'sales_price': p.lst_price, 'cost': p.standard_price,
            'on_hand': p.qty_available if p.is_storable else None,
            'forecast': p.virtual_available if p.is_storable else None,
            'can_be_sold': p.sale_ok, 'can_be_purchased': p.purchase_ok,
            'vendors': [{'vendor_id': s.partner_id.id, 'vendor': s.partner_id.display_name, 'price': s.price,
                         'currency': s.currency_id.name, 'min_qty': s.min_qty, 'lead_days': s.delay}
                        for s in p.seller_ids[:5]],
        } for p in products]}

    def _tool_search_partners(self, query, kind='any'):
        domain = ['|', '|', '|', ('name', 'ilike', query), ('email', 'ilike', query),
                  ('phone', 'ilike', query), ('vat', 'ilike', query)]
        if kind == 'customer':
            domain.append(('customer_rank', '>', 0))
        elif kind == 'vendor':
            domain.append(('supplier_rank', '>', 0))
        partners = self.env['res.partner'].search(domain, limit=10)
        return {'partners': [{
            'id': p.id, 'name': p.display_name, 'email': p.email or None, 'phone': p.phone or None,
            'is_customer': p.customer_rank > 0, 'is_vendor': p.supplier_rank > 0,
        } for p in partners]}

    def _tool_customer_insights(self, partner_id):
        partner = self.env['res.partner'].browse(int(partner_id)).exists()
        if not partner:
            raise UserError(_('Customer %s not found.', partner_id))
        partner = partner.commercial_partner_id
        segment = dict(partner._fields['aisp_segment'].selection).get(partner.aisp_segment)
        lines = self.env['sale.report']._read_group(
            [('commercial_partner_id', '=', partner.id), ('state', '=', 'sale')],
            ['product_id'], ['price_subtotal:sum', 'product_uom_qty:sum'], order='price_subtotal:sum desc', limit=8)
        orders = self.env['sale.order'].search([('partner_id', 'child_of', partner.id)], limit=5,
                                               order='date_order desc')
        return {
            'id': partner.id, 'name': partner.display_name, 'currency': self.env.company.currency_id.name,
            'segment': segment, 'rfm': partner.aisp_rfm,
            'days_since_last_order': partner.aisp_recency, 'orders_12m': partner.aisp_frequency,
            'revenue_12m': self._money(partner.aisp_monetary),
            'churn_risk_pct': round(partner.aisp_churn_risk), 'avg_days_between_orders': partner.aisp_avg_interval,
            'expected_next_order': partner.aisp_next_order_date,
            'payment_risk': partner.aisp_payment_risk, 'overdue_amount': self._money(partner.aisp_overdue_amount),
            'oldest_overdue_days': partner.aisp_overdue_days,
            'top_products': [{'product_id': p.id, 'product': p.display_name, 'revenue': self._money(a),
                              'quantity': q} for p, a, q in lines],
            'recent_orders': [{'name': o.name, 'date': o.date_order.date(), 'state': o.state,
                               'total': self._money(o.amount_total), 'currency': o.currency_id.name,
                               'link': self._url(o)} for o in orders],
        }

    def _tool_customer_segments(self, filter, limit=10):  # noqa: A002 - name from the tool schema
        Partner = self.env['res.partner']
        limit = self._limit(limit)
        today = fields.Date.context_today(self)
        if filter == 'high_churn':
            domain, order = [('aisp_churn_risk', '>=', 60), ('aisp_frequency', '>', 0)], 'aisp_monetary desc'
        elif filter == 'high_payment_risk':
            domain, order = [('aisp_payment_risk', '=', 'high')], 'aisp_overdue_amount desc'
        elif filter == 'due_to_order':
            domain = [('aisp_next_order_date', '>=', today - timedelta(days=7)),
                      ('aisp_next_order_date', '<=', today + timedelta(days=14)), ('aisp_frequency', '>=', 2)]
            order = 'aisp_next_order_date'
        else:
            domain, order = [('aisp_segment', '=', filter)], 'aisp_monetary desc'
        partners = Partner.search(domain, order=order, limit=limit)
        return {'currency': self.env.company.currency_id.name, 'customers': [{
            'id': p.id, 'name': p.display_name, 'segment': p.aisp_segment, 'rfm': p.aisp_rfm,
            'days_since_last_order': p.aisp_recency, 'revenue_12m': self._money(p.aisp_monetary),
            'churn_risk_pct': round(p.aisp_churn_risk), 'payment_risk': p.aisp_payment_risk,
            'overdue_amount': self._money(p.aisp_overdue_amount), 'expected_next_order': p.aisp_next_order_date,
        } for p in partners]}

    def _tool_vendor_ranking(self, product_id=None, limit=10):
        if product_id:
            product = self.env['product.product'].browse(int(product_id)).exists()
            if not product:
                raise UserError(_('Product %s not found.', product_id))
            scores = {s.partner_id.id: s for s in self.env['aisp.vendor.score'].search(
                [('partner_id', 'in', product.seller_ids.partner_id.ids)])}
            return {'product': product.display_name, 'vendors': [{
                'vendor_id': s.partner_id.id, 'vendor': s.partner_id.display_name, 'price': s.price,
                'currency': s.currency_id.name, 'min_qty': s.min_qty, 'lead_days': s.delay,
                'score': round(scores[s.partner_id.id].score, 1) if s.partner_id.id in scores else None,
                'grade': scores[s.partner_id.id].grade if s.partner_id.id in scores else None,
            } for s in product.seller_ids]}
        recs = self.env['aisp.vendor.score'].search([('company_id', 'in', self.env.companies.ids)],
                                                     limit=self._limit(limit))
        return {'currency': self.env.company.currency_id.name, 'vendors': [{
            'vendor_id': r.partner_id.id, 'vendor': r.partner_id.display_name, 'score': round(r.score, 1),
            'grade': r.grade, 'on_time_pct': round(r.on_time_rate, 1), 'avg_delay_days': round(r.avg_delay, 1),
            'fill_rate_pct': round(r.fill_rate, 1), 'return_rate_pct': round(r.return_rate, 1),
            'price_index': round(r.price_index, 2), 'orders': r.order_count, 'spend_12m': self._money(r.spend),
        } for r in recs]}

    def _tool_price_alerts(self, limit=10):
        lines = self.env['purchase.order.line'].search(
            [('aisp_price_alert', '=', True), ('order_id.state', 'in', ['draft', 'sent', 'to approve', 'purchase']),
             ('company_id', 'in', self.env.companies.ids)],
            order='aisp_price_deviation desc', limit=self._limit(limit))
        return {'alerts': [{
            'order': l.order_id.name, 'link': self._url(l.order_id), 'state': l.order_id.state,
            'vendor': l.order_id.partner_id.display_name, 'product': l.product_id.display_name,
            'price_unit': l.price_unit, 'historical_avg': round(l.aisp_hist_price, 2),
            'deviation_pct': round(l.aisp_price_deviation, 1), 'currency': l.currency_id.name,
        } for l in lines]}

    def _tool_cross_sell(self, product_ids):
        products = self.env['product.product'].browse([int(x) for x in product_ids]).exists()
        suggestions = self.env['aisp.product.affinity'].suggest_for_products(products, limit=8)
        return {'suggestions': [{
            'product_id': p.id, 'product': p.display_name, 'price': p.lst_price,
            'confidence_pct': round(conf, 1), 'lift': round(lift, 2), 'because_of': src.display_name,
        } for p, conf, lift, src in suggestions]}

    def _tool_open_documents(self, kind, limit=10):
        limit = self._limit(limit)
        now = fields.Datetime.now()
        if kind == 'quotations':
            recs = self.env['sale.order'].search([('state', 'in', ['draft', 'sent'])], limit=limit,
                                                 order='date_order desc')
            items = [{'name': r.name, 'customer': r.partner_id.display_name, 'date': r.date_order.date(),
                      'total': self._money(r.amount_total), 'currency': r.currency_id.name,
                      'valid_until': r.validity_date, 'link': self._url(r)} for r in recs]
        elif kind == 'rfqs':
            recs = self.env['purchase.order'].search([('state', 'in', ['draft', 'sent', 'to approve'])],
                                                     limit=limit, order='date_order desc')
            items = [{'name': r.name, 'vendor': r.partner_id.display_name, 'date': r.date_order.date(),
                      'total': self._money(r.amount_total), 'currency': r.currency_id.name,
                      'link': self._url(r)} for r in recs]
        elif kind in ('late_deliveries', 'late_receipts'):
            code = 'outgoing' if kind == 'late_deliveries' else 'incoming'
            recs = self.env['stock.picking'].search([
                ('picking_type_code', '=', code), ('state', 'not in', ['done', 'cancel', 'draft']),
                ('scheduled_date', '<', now)], limit=limit, order='scheduled_date')
            items = [{'name': r.name, 'partner': r.partner_id.display_name, 'scheduled': r.scheduled_date,
                      'days_late': (now - r.scheduled_date).days, 'origin': r.origin, 'link': self._url(r)}
                     for r in recs]
        else:
            recs = self.env['account.move'].search([
                ('move_type', '=', 'out_invoice'), ('state', '=', 'posted'),
                ('payment_state', 'in', ['not_paid', 'partial']),
                ('invoice_date_due', '<', fields.Date.context_today(self))], limit=limit, order='invoice_date_due')
            items = [{'name': r.name, 'customer': r.partner_id.display_name, 'due': r.invoice_date_due,
                      'residual': self._money(r.amount_residual), 'currency': r.currency_id.name,
                      'link': self._url(r)} for r in recs]
        return {'kind': kind, 'items': items}

    def _tool_create_draft_quotation(self, partner_id, lines, note=None):
        partner = self.env['res.partner'].browse(int(partner_id)).exists()
        if not partner:
            raise UserError(_('Customer %s not found.', partner_id))
        commands = []
        for line in lines:
            product = self.env['product.product'].browse(int(line['product_id'])).exists()
            if not product or not product.sale_ok:
                raise UserError(_('Product %s cannot be sold.', line['product_id']))
            commands.append(fields.Command.create({'product_id': product.id,
                                                   'product_uom_qty': float(line['quantity'])}))
        order = self.env['sale.order'].create({
            'partner_id': partner.id, 'order_line': commands,
            'note': note or False, 'origin': _('AI Assistant'),
        })
        return {'created': 'draft quotation', 'name': order.name, 'id': order.id, 'link': self._url(order),
                'total': self._money(order.amount_total), 'currency': order.currency_id.name,
                '_record': order}

    def _tool_create_draft_rfq(self, partner_id, lines):
        partner = self.env['res.partner'].browse(int(partner_id)).exists()
        if not partner:
            raise UserError(_('Vendor %s not found.', partner_id))
        commands = []
        for line in lines:
            product = self.env['product.product'].browse(int(line['product_id'])).exists()
            if not product or not product.purchase_ok:
                raise UserError(_('Product %s cannot be purchased.', line['product_id']))
            vals = {'product_id': product.id, 'product_qty': float(line['quantity'])}
            commands.append(fields.Command.create(vals))
        order = self.env['purchase.order'].create({
            'partner_id': partner.id, 'order_line': commands, 'origin': _('AI Assistant'),
        })
        for line, data in zip(order.order_line.sorted('id'), lines):
            if data.get('price_unit'):
                line.price_unit = float(data['price_unit'])
        return {'created': 'draft RFQ', 'name': order.name, 'id': order.id, 'link': self._url(order),
                'total': self._money(order.amount_total), 'currency': order.currency_id.name,
                '_record': order}
