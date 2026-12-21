import math
from collections import defaultdict
from datetime import timedelta
from statistics import median

from odoo import _, api, fields, models

SEGMENTS = [
    ('champion', 'Champion'),
    ('loyal', 'Loyal'),
    ('potential', 'Potential Loyalist'),
    ('new', 'New Customer'),
    ('need_attention', 'Needs Attention'),
    ('at_risk', 'At Risk'),
    ('hibernating', 'Hibernating'),
    ('lost', 'Lost'),
]
RISK_LEVELS = [('low', 'Low'), ('medium', 'Medium'), ('high', 'High')]


def _quintile_scores(values, reverse=False):
    """Map each key to a 1..5 score by rank (5 = best)."""
    ordered = sorted(values.items(), key=lambda kv: kv[1], reverse=reverse)
    n = len(ordered)
    return {key: 1 + int(i * 5 / n) for i, (key, _v) in enumerate(ordered)} if n else {}


def segment_for(r, f):
    if r >= 4 and f >= 4:
        return 'champion'
    if f >= 4 and r >= 3:
        return 'loyal'
    if r >= 4 and f <= 1:
        return 'new'
    if r >= 3 and f >= 2:
        return 'potential'
    if r == 3:
        return 'need_attention'
    if r <= 2 and f >= 3:
        return 'at_risk'
    if r == 2:
        return 'hibernating'
    return 'lost'


class ResPartner(models.Model):
    _inherit = 'res.partner'

    aisp_recency = fields.Integer('Days Since Last Order', readonly=True)
    aisp_frequency = fields.Integer('Orders (12 months)', readonly=True)
    aisp_monetary = fields.Float('Revenue (12 months)', readonly=True, digits=(16, 2))
    aisp_rfm = fields.Char('RFM Score', readonly=True, help='Recency / Frequency / Monetary, 1 (low) to 5 (high).')
    aisp_segment = fields.Selection(SEGMENTS, 'Customer Segment', readonly=True, index=True)
    aisp_churn_risk = fields.Float('Churn Risk %', readonly=True, digits=(16, 0))
    aisp_avg_interval = fields.Float('Avg. Days Between Orders', readonly=True, digits=(16, 0))
    aisp_next_order_date = fields.Date('Expected Next Order', readonly=True)
    aisp_payment_risk = fields.Selection(RISK_LEVELS, 'Payment Risk', readonly=True)
    aisp_overdue_amount = fields.Float('Overdue Amount', readonly=True, digits=(16, 2))
    aisp_overdue_days = fields.Integer('Oldest Overdue (days)', readonly=True)
    aisp_vendor_score = fields.Float('Vendor Score', readonly=True, digits=(16, 1))
    aisp_vendor_grade = fields.Selection([('A', 'A'), ('B', 'B'), ('C', 'C'), ('D', 'D')], 'Vendor Grade',
                                         readonly=True)
    aisp_scored_at = fields.Datetime('Analysed On', readonly=True)

    @api.model
    def _aisp_refresh_customers(self, company=None):
        company = company or self.env.company
        today = fields.Date.context_today(self)
        since = today - timedelta(days=365)
        Order = self.env['sale.order'].sudo()
        orders = Order.search_read(
            [('state', '=', 'sale'), ('company_id', '=', company.id)],
            ['partner_id', 'date_order', 'amount_untaxed', 'currency_id'], order='date_order')
        per_partner = defaultdict(list)
        partners = self.sudo().browse()
        partner_cache = {}
        for o in orders:
            pid = o['partner_id'][0]
            if pid not in partner_cache:
                partner_cache[pid] = self.sudo().browse(pid).commercial_partner_id.id
            per_partner[partner_cache[pid]].append(o)
        last_date, frequency, monetary, intervals = {}, {}, {}, {}
        currencies = {}
        for pid, rows in per_partner.items():
            dates = [r['date_order'].date() for r in rows]
            last_date[pid] = dates[-1]
            recent = [r for r in rows if r['date_order'].date() >= since]
            frequency[pid] = len(recent)
            total = 0.0
            for r in recent:
                cur_id = r['currency_id'][0]
                cur = currencies.setdefault(cur_id, self.env['res.currency'].browse(cur_id))
                total += cur._convert(r['amount_untaxed'], company.currency_id, company, r['date_order'].date())
            monetary[pid] = total
            unique_days = sorted(set(dates))
            if len(unique_days) > 1:
                gaps = [(b - a).days for a, b in zip(unique_days, unique_days[1:])]
                intervals[pid] = sum(gaps) / len(gaps)
        typical = median(intervals.values()) if intervals else 60.0
        recency = {pid: (today - d).days for pid, d in last_date.items()}
        r_score = _quintile_scores({k: -v for k, v in recency.items()})
        f_score = _quintile_scores(frequency)
        m_score = _quintile_scores(monetary)

        overdue = self._aisp_overdue(company, today)
        self.sudo().search([('aisp_segment', '!=', False)]).write({
            'aisp_segment': False, 'aisp_rfm': False, 'aisp_churn_risk': 0.0})
        now = fields.Datetime.now()
        for pid in last_date:
            partners |= self.sudo().browse(pid)
            interval = intervals.get(pid) or max(30.0, typical)
            ratio = recency[pid] / interval if interval else 0.0
            churn = (1.0 - math.exp(-max(0.0, ratio - 1.0))) * 100.0
            # a customer with no order in the last year has no frequency score
            f = f_score.get(pid, 1) if frequency[pid] else 1
            amount, days = overdue.get(pid, (0.0, 0))
            if amount and (days > 60 or (monetary[pid] and amount > 0.5 * monetary[pid])):
                pay_risk = 'high'
            elif amount and days > 15:
                pay_risk = 'medium'
            else:
                pay_risk = 'low'
            self.sudo().browse(pid).write({
                'aisp_recency': recency[pid],
                'aisp_frequency': frequency[pid],
                'aisp_monetary': monetary[pid],
                'aisp_rfm': '%s%s%s' % (r_score[pid], f, m_score.get(pid, 1)),
                'aisp_segment': segment_for(r_score[pid], f),
                'aisp_churn_risk': churn,
                'aisp_avg_interval': intervals.get(pid, 0.0),
                'aisp_next_order_date': last_date[pid] + timedelta(days=int(interval)),
                'aisp_payment_risk': pay_risk,
                'aisp_overdue_amount': amount,
                'aisp_overdue_days': days,
                'aisp_scored_at': now,
            })
        return partners

    @api.model
    def _aisp_overdue(self, company, today):
        moves = self.env['account.move'].sudo().search([
            ('move_type', '=', 'out_invoice'), ('state', '=', 'posted'), ('company_id', '=', company.id),
            ('payment_state', 'in', ('not_paid', 'partial')), ('invoice_date_due', '<', today),
        ])
        result = defaultdict(lambda: (0.0, 0))
        for move in moves:
            pid = move.commercial_partner_id.id
            amount, days = result[pid]
            result[pid] = (amount + move.amount_residual_signed, max(days, (today - move.invoice_date_due).days))
        return dict(result)

    def action_aisp_open_insights(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Customer Insights'),
            'res_model': 'res.partner',
            'res_id': self.id,
            'view_mode': 'form',
            'views': [(self.env.ref('ai_sales_purchase_assistant.res_partner_view_form_aisp_insights').id, 'form')],
            'target': 'new',
        }
