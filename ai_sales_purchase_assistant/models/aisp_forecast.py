import math
from collections import defaultdict
from datetime import timedelta
from statistics import NormalDist, pstdev

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_round

FORECAST_STATES = [
    ('out', 'Out of Stock'),
    ('critical', 'Critical'),
    ('reorder', 'Reorder Now'),
    ('ok', 'Healthy'),
    ('overstock', 'Overstock'),
    ('no_demand', 'No Demand'),
]
STATE_SEQUENCE = {'out': 1, 'critical': 2, 'reorder': 3, 'ok': 4, 'overstock': 5, 'no_demand': 6}


def holt_forecast(series, alpha=0.4, beta=0.2):
    """Double exponential smoothing on a weekly series.

    Returns (level, trend) after the last observation.
    """
    if not series:
        return 0.0, 0.0
    if len(series) == 1:
        return float(series[0]), 0.0
    level, trend = float(series[0]), float(series[1] - series[0])
    for value in series[1:]:
        last_level = level
        level = alpha * value + (1 - alpha) * (level + trend)
        trend = beta * (level - last_level) + (1 - beta) * trend
    return level, trend


class AispDemandForecast(models.Model):
    _name = 'aisp.demand.forecast'
    _description = 'AI Demand Forecast & Reorder Suggestion'
    _order = 'state_sequence, days_of_cover, suggested_value desc, id'
    _rec_name = 'product_id'

    product_id = fields.Many2one('product.product', 'Product', required=True, readonly=True,
                                 ondelete='cascade', index=True)
    categ_id = fields.Many2one(related='product_id.categ_id', store=True, string='Category')
    uom_id = fields.Many2one(related='product_id.uom_id', string='Unit')
    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    state = fields.Selection(FORECAST_STATES, readonly=True, index=True)
    state_sequence = fields.Integer(readonly=True)
    qty_available = fields.Float('On Hand', digits='Product Unit', readonly=True)
    qty_forecast = fields.Float('Forecasted Stock', digits='Product Unit', readonly=True,
                                help='On hand + incoming - outgoing.')
    weeks = fields.Integer('History (weeks)', readonly=True)
    qty_sold = fields.Float('Sold in History', digits='Product Unit', readonly=True)
    daily_demand = fields.Float('Forecast Daily Demand', digits=(16, 3), readonly=True,
                                help='Holt (trend-aware) exponential smoothing of weekly sales, per day.')
    trend_pct = fields.Float('Weekly Trend %', digits=(16, 1), readonly=True,
                             help='Weekly growth (+) or decline (-) of demand.')
    demand_std = fields.Float('Daily Demand Std. Dev.', digits=(16, 3), readonly=True)
    lead_days = fields.Integer('Lead Time (days)', readonly=True)
    safety_stock = fields.Float(digits='Product Unit', readonly=True,
                                help='z(service level) x daily std. dev. x sqrt(lead time).')
    reorder_point = fields.Float(digits='Product Unit', readonly=True,
                                 help='Daily demand x lead time + safety stock.')
    target_qty = fields.Float('Target Stock', digits='Product Unit', readonly=True,
                              help='Reorder point + daily demand x coverage days.')
    days_of_cover = fields.Float(digits=(16, 1), readonly=True, help='9999 = no demand.')
    stockout_date = fields.Date('Expected Stock-out', readonly=True)
    suggested_qty = fields.Float('Suggested Qty', digits='Product Unit', readonly=True)
    vendor_id = fields.Many2one('res.partner', 'Best Vendor', readonly=True)
    vendor_grade = fields.Selection(related='vendor_id.aisp_vendor_grade', string='Vendor Grade')
    unit_cost = fields.Monetary('Unit Cost', readonly=True)
    suggested_value = fields.Monetary('Suggested Value', readonly=True)
    purchase_line_id = fields.Many2one('purchase.order.line', 'RFQ Line', readonly=True)
    computed_at = fields.Datetime(readonly=True)

    # ---------------------------------------------------------------- compute
    @api.model
    def _settings(self):
        ICP = self.env['ir.config_parameter'].sudo()
        prefix = 'ai_sales_purchase_assistant.'
        return {
            'history_days': max(28, int(ICP.get_param(prefix + 'history_days', 180) or 180)),
            'service_level': min(99.9, max(50.0, float(ICP.get_param(prefix + 'service_level', 95) or 95))),
            'cover_days': max(1, int(ICP.get_param(prefix + 'cover_days', 30) or 30)),
            'default_lead': max(1, int(ICP.get_param(prefix + 'default_lead', 7) or 7)),
        }

    @api.model
    def _refresh(self, company=None):
        company = company or self.env.company
        cfg = self._settings()
        z = NormalDist().inv_cdf(cfg['service_level'] / 100.0)
        today = fields.Date.context_today(self)
        start = today - timedelta(days=cfg['history_days'])
        weeks = max(4, cfg['history_days'] // 7)
        week0 = start - timedelta(days=start.weekday())

        Product = self.env['product.product'].sudo().with_company(company)
        report = self.env['sale.report'].sudo()
        series = defaultdict(lambda: [0.0] * weeks)
        totals = defaultdict(float)
        rows = report._read_group(
            [('date', '>=', fields.Datetime.to_datetime(start)), ('state', '=', 'sale'),
             ('company_id', '=', company.id), ('product_id', '!=', False)],
            ['product_id', 'date:day'], ['product_uom_qty:sum'])
        for product, day, qty in rows:
            idx = min(weeks - 1, max(0, (fields.Date.to_date(day) - week0).days // 7))
            series[product.id][idx] += qty
            totals[product.id] += qty

        products = Product.search([
            ('is_storable', '=', True), ('purchase_ok', '=', True),
            ('company_id', 'in', [False, company.id]),
        ])
        products |= Product.browse(list(series))
        products = products.filtered(lambda p: p.is_storable)

        self.sudo().search([('company_id', '=', company.id)]).unlink()
        scores = {s.partner_id.id: s.score for s in self.env['aisp.vendor.score'].sudo().search(
            [('company_id', '=', company.id)])}
        now = fields.Datetime.now()
        vals_list = []
        for product in products:
            weekly = series.get(product.id, [0.0] * weeks)
            # drop the leading empty weeks before the first sale (new products)
            first = next((i for i, v in enumerate(weekly) if v), None)
            history = weekly[first:] if first is not None else []
            level, trend = holt_forecast(history)
            horizon = cfg['cover_days'] / 7.0
            weekly_fc = max(0.0, level + trend * horizon / 2.0)
            daily = weekly_fc / 7.0
            std = (pstdev(history) / math.sqrt(7)) if len(history) > 1 else daily * 0.5
            sellers = product.seller_ids.filtered(
                lambda s: not s.company_id or s.company_id == company)
            vendor_info = self._best_seller(product, sellers, scores)
            lead = vendor_info.delay if vendor_info and vendor_info.delay else cfg['default_lead']
            safety = z * std * math.sqrt(lead)
            rop = daily * lead + safety
            target = rop + daily * cfg['cover_days']
            on_hand = product.qty_available
            forecast = product.virtual_available
            cover = forecast / daily if daily > 0 else 9999.0
            suggested = 0.0
            if daily > 0 and forecast <= rop:
                suggested = target - forecast
                if vendor_info and vendor_info.min_qty:
                    suggested = max(suggested, vendor_info.min_qty)
                suggested = float_round(suggested, precision_rounding=product.uom_id.rounding or 1.0,
                                        rounding_method='UP')
            if daily <= 0:
                state = 'no_demand'
            elif on_hand <= 0:
                state = 'out'
            elif forecast < safety or cover < lead / 2.0:
                state = 'critical'
            elif forecast <= rop:
                state = 'reorder'
            elif forecast > target * 2:
                state = 'overstock'
            else:
                state = 'ok'
            if state == 'no_demand' and not on_hand:
                continue
            unit_cost = vendor_info.price if vendor_info else product.standard_price
            if vendor_info and vendor_info.currency_id and vendor_info.currency_id != company.currency_id:
                unit_cost = vendor_info.currency_id._convert(unit_cost, company.currency_id, company, today)
            vals_list.append({
                'product_id': product.id,
                'company_id': company.id,
                'state': state,
                'state_sequence': STATE_SEQUENCE[state],
                'qty_available': on_hand,
                'qty_forecast': forecast,
                'weeks': len(history),
                'qty_sold': totals.get(product.id, 0.0),
                'daily_demand': daily,
                'trend_pct': (trend / level * 100.0) if level > 0 else 0.0,
                'demand_std': std,
                'lead_days': lead,
                'safety_stock': safety,
                'reorder_point': rop,
                'target_qty': target,
                'days_of_cover': min(cover, 9999.0),
                'stockout_date': today + timedelta(days=int(cover)) if daily > 0 and cover < 3650 else False,
                'suggested_qty': suggested,
                'vendor_id': vendor_info.partner_id.id if vendor_info else False,
                'unit_cost': unit_cost,
                'suggested_value': suggested * unit_cost,
                'computed_at': now,
            })
        return self.sudo().create(vals_list)

    @api.model
    def _best_seller(self, product, sellers, scores):
        """Cheapest-weighted-by-score vendor: price matters, but a poor score costs up to +30%."""
        sellers = sellers.filtered(lambda s: s.partner_id.active and (not s.product_id or s.product_id == product))
        if not sellers:
            return self.env['product.supplierinfo']
        def key(s):
            score = scores.get(s.partner_id.id, 70.0)
            return (s.price or product.standard_price or 1.0) * (1.0 + (100.0 - score) / 100.0 * 0.3), s.sequence
        return sorted(sellers, key=key)[0]

    def action_refresh(self):
        self._refresh()
        return {'type': 'ir.actions.client', 'tag': 'soft_reload'}

    # --------------------------------------------------------------- actions
    def action_create_rfq(self):
        lines = self.filtered(lambda f: f.suggested_qty > 0 and not f.purchase_line_id)
        if not lines:
            raise UserError(_("Select suggestions with a suggested quantity that have no RFQ yet."))
        missing = lines.filtered(lambda f: not f.vendor_id)
        if missing:
            raise UserError(_("These products have no vendor; add one on the product's Purchase tab:\n%s",
                              '\n'.join(missing.mapped('product_id.display_name'))))
        orders = self.env['purchase.order']
        for (vendor, company), group in lines.grouped(lambda f: (f.vendor_id, f.company_id)).items():
            order = self.env['purchase.order'].with_company(company).create({
                'partner_id': vendor.id,
                'company_id': company.id,
                'origin': _('AI reorder suggestion'),
                'order_line': [fields.Command.create({
                    'product_id': f.product_id.id,
                    'product_qty': f.suggested_qty,
                }) for f in group],
            })
            for forecast in group:
                line = order.order_line.filtered(lambda l, p=forecast.product_id: l.product_id == p)[:1]
                forecast.sudo().purchase_line_id = line
            orders |= order
        action = self.env['ir.actions.act_window']._for_xml_id('purchase.purchase_rfq')
        if len(orders) == 1:
            action.update(res_id=orders.id, views=[(False, 'form')], view_mode='form')
        else:
            action['domain'] = [('id', 'in', orders.ids)]
        return action

    def action_open_product(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'product.product',
            'res_id': self.product_id.id,
            'views': [(False, 'form')],
        }
