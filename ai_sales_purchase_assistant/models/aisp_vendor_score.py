from collections import defaultdict
from datetime import timedelta

from odoo import api, fields, models

GRADES = [('A', 'A - Excellent'), ('B', 'B - Good'), ('C', 'C - Average'), ('D', 'D - Poor')]


def grade_for(score):
    if score >= 85:
        return 'A'
    if score >= 70:
        return 'B'
    if score >= 55:
        return 'C'
    return 'D'


class AispVendorScore(models.Model):
    _name = 'aisp.vendor.score'
    _description = 'AI Vendor Scorecard'
    _order = 'score desc, spend desc'
    _rec_name = 'partner_id'

    partner_id = fields.Many2one('res.partner', 'Vendor', required=True, readonly=True, ondelete='cascade',
                                 index=True)
    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    order_count = fields.Integer('Orders', readonly=True)
    spend = fields.Monetary('Spend (12 months)', readonly=True)
    product_count = fields.Integer('Products Bought', readonly=True)
    on_time_rate = fields.Float('On-Time %', digits=(16, 1), readonly=True,
                                help='Received quantity that arrived on or before the planned date.')
    avg_delay = fields.Float('Avg. Delay (days)', digits=(16, 1), readonly=True,
                             help='Average lateness of late receipts.')
    fill_rate = fields.Float('Fill Rate %', digits=(16, 1), readonly=True,
                             help='Received / ordered quantity on lines whose planned date has passed.')
    return_rate = fields.Float('Return Rate %', digits=(16, 1), readonly=True)
    price_index = fields.Float('Price Index', digits=(16, 2), readonly=True,
                               help='Vendor average price / all-vendor average price for the same products. '
                                    'Below 1 = cheaper than the market.')
    score = fields.Float('Score', digits=(16, 1), readonly=True)
    grade = fields.Selection(GRADES, readonly=True, index=True)
    has_receipts = fields.Boolean(readonly=True)
    computed_at = fields.Datetime(readonly=True)

    @api.model
    def _refresh(self, company=None):
        company = company or self.env.company
        today = fields.Date.context_today(self)
        since = today - timedelta(days=365)
        Line = self.env['purchase.order.line'].sudo()
        lines = Line.search([
            ('order_id.state', '=', 'purchase'), ('company_id', '=', company.id),
            ('order_id.date_order', '>=', fields.Datetime.to_datetime(since)),
            ('display_type', '=', False), ('product_id', '!=', False),
        ])
        stats = defaultdict(lambda: {
            'orders': set(), 'spend': 0.0, 'products': set(), 'qty_ordered_due': 0.0, 'qty_received_due': 0.0,
            'on_time': 0.0, 'received': 0.0, 'late_days': [], 'returned': 0.0, 'prices': defaultdict(list)})
        all_prices = defaultdict(list)
        for line in lines:
            partner = line.order_id.partner_id.commercial_partner_id
            st = stats[partner.id]
            st['orders'].add(line.order_id.id)
            st['spend'] += line.currency_id._convert(line.price_subtotal, company.currency_id, company,
                                                     line.order_id.date_order.date())
            st['products'].add(line.product_id.id)
            if line.product_qty:
                unit = line.currency_id._convert(line.price_subtotal / line.product_qty, company.currency_id,
                                                 company, line.order_id.date_order.date())
                st['prices'][line.product_id.id].append(unit)
                all_prices[line.product_id.id].append(unit)
            if line.date_planned and line.date_planned.date() < today:
                st['qty_ordered_due'] += line.product_qty
                st['qty_received_due'] += min(line.qty_received, line.product_qty)
            for move in line.move_ids.filtered(lambda m: m.state == 'done'):
                if move.location_dest_id.usage == 'supplier':  # return to vendor
                    st['returned'] += move.product_qty
                    continue
                st['received'] += move.product_qty
                delay = (move.date.date() - line.date_planned.date()).days if line.date_planned else 0
                if delay <= 0:
                    st['on_time'] += move.product_qty
                else:
                    st['late_days'].append(delay)
        market = {pid: sum(v) / len(v) for pid, v in all_prices.items() if v}

        self.sudo().search([('company_id', '=', company.id)]).unlink()
        now = fields.Datetime.now()
        vals_list = []
        for partner_id, st in stats.items():
            has_receipts = st['received'] > 0
            on_time = st['on_time'] / st['received'] if has_receipts else 0.7
            fill = st['qty_received_due'] / st['qty_ordered_due'] if st['qty_ordered_due'] else 1.0
            returns = st['returned'] / st['received'] if has_receipts else 0.0
            ratios = [(sum(p) / len(p)) / market[pid] for pid, p in st['prices'].items() if market.get(pid)]
            index = sum(ratios) / len(ratios) if ratios else 1.0
            price_score = min(1.0, max(0.0, 0.75 - (index - 1.0) * 2.5))
            score = 100.0 * (0.40 * on_time + 0.25 * price_score + 0.20 * min(1.0, fill)
                             + 0.15 * max(0.0, 1.0 - returns * 5))
            vals_list.append({
                'partner_id': partner_id,
                'company_id': company.id,
                'order_count': len(st['orders']),
                'spend': st['spend'],
                'product_count': len(st['products']),
                'on_time_rate': on_time * 100.0,
                'avg_delay': sum(st['late_days']) / len(st['late_days']) if st['late_days'] else 0.0,
                'fill_rate': min(1.0, fill) * 100.0,
                'return_rate': returns * 100.0,
                'price_index': index,
                'score': score,
                'grade': grade_for(score),
                'has_receipts': has_receipts,
                'computed_at': now,
            })
        records = self.sudo().create(vals_list)
        Partner = self.env['res.partner'].sudo()
        Partner.search([('aisp_vendor_grade', '!=', False)]).write({'aisp_vendor_score': 0.0,
                                                                    'aisp_vendor_grade': False})
        for rec in records:
            rec.partner_id.write({'aisp_vendor_score': rec.score, 'aisp_vendor_grade': rec.grade})
        return records

    def action_open_orders(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('purchase.purchase_form_action')
        action['domain'] = [('partner_id', 'child_of', self.partner_id.id)]
        action['context'] = {}
        return action
