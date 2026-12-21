from collections import Counter
from datetime import timedelta
from itertools import permutations

from odoo import api, fields, models

MAX_ORDERS = 20000
MAX_LINES_PER_ORDER = 40


class AispProductAffinity(models.Model):
    _name = 'aisp.product.affinity'
    _description = 'AI Product Affinity (bought together)'
    _order = 'product_id, lift desc, confidence desc'

    product_id = fields.Many2one('product.product', 'Product', required=True, readonly=True,
                                 ondelete='cascade', index=True)
    related_product_id = fields.Many2one('product.product', 'Often Bought With', required=True, readonly=True,
                                         ondelete='cascade')
    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True)
    pair_count = fields.Integer('Orders Together', readonly=True)
    support = fields.Float(digits=(16, 4), readonly=True, help='Share of all orders containing both products.')
    confidence = fields.Float('Confidence %', digits=(16, 1), readonly=True,
                              help='Of the orders with the product, the share that also has the related product.')
    lift = fields.Float(digits=(16, 2), readonly=True,
                        help='How much more often they are bought together than by chance (>1 = real affinity).')

    @api.model
    def _refresh(self, company=None, days=365, min_count=2):
        company = company or self.env.company
        since = fields.Date.context_today(self) - timedelta(days=days)
        orders = self.env['sale.order'].sudo().search([
            ('state', '=', 'sale'), ('company_id', '=', company.id),
            ('date_order', '>=', fields.Datetime.to_datetime(since)),
        ], order='date_order desc', limit=MAX_ORDERS)
        single, pairs = Counter(), Counter()
        total = 0
        for order in orders:
            products = {line.product_id.id for line in order.order_line if self._is_basket_line(line)}
            if not products or len(products) > MAX_LINES_PER_ORDER:
                continue
            total += 1
            single.update(products)
            if len(products) > 1:
                pairs.update(permutations(sorted(products), 2))
        self.sudo().search([('company_id', '=', company.id)]).unlink()
        vals_list = []
        for (a, b), count in pairs.items():
            if count < min_count:
                continue
            confidence = count / single[a]
            lift = confidence / (single[b] / total)
            if lift <= 1.0:
                continue
            vals_list.append({
                'product_id': a, 'related_product_id': b, 'company_id': company.id,
                'pair_count': count, 'support': count / total,
                'confidence': confidence * 100.0, 'lift': lift,
            })
        return self.sudo().create(vals_list)

    @api.model
    def _is_basket_line(self, line):
        if not line.product_id or line.display_type or line.is_downpayment:
            return False
        return not ('is_delivery' in line._fields and line.is_delivery)

    @api.model
    def suggest_for_products(self, products, exclude=None, limit=6, company=None):
        """Products to cross-sell for a basket, best first, as (product, confidence, lift, because)."""
        company = company or self.env.company
        exclude_ids = set((exclude or products).ids)
        rules = self.search([('product_id', 'in', products.ids), ('company_id', '=', company.id),
                             ('related_product_id', 'not in', list(exclude_ids))])
        best = {}
        for rule in rules:
            if not rule.related_product_id.sale_ok or not rule.related_product_id.active:
                continue
            key = rule.related_product_id.id
            score = rule.confidence * rule.lift
            if key not in best or score > best[key][0]:
                best[key] = (score, rule)
        ranked = sorted(best.values(), key=lambda x: -x[0])[:limit]
        return [(r.related_product_id, r.confidence, r.lift, r.product_id) for _s, r in ranked]
