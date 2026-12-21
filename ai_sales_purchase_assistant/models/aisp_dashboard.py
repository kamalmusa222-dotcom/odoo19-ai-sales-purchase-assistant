import json
import logging
from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.tools import format_amount

from . import aisp_markdown

_logger = logging.getLogger(__name__)

BRIEF_SCHEMA_SYSTEM = """You are a senior sales and procurement analyst. You receive a JSON snapshot of a \
company's Odoo sales, purchasing, stock and customer analytics. Write a short daily brief for the manager in \
{lang}: a one-line headline, then three to six bullet points with the most important facts and the specific \
action to take today (name products, customers and vendors). Use only the numbers in the snapshot. Markdown, \
no tables, at most 180 words."""


class AispDashboard(models.AbstractModel):
    _name = 'aisp.dashboard'
    _description = 'AI Sales & Purchase Dashboard'

    # ------------------------------------------------------------ refresh
    @api.model
    def _cron_refresh_all(self):
        for company in self.env['res.company'].search([]):
            try:
                self.with_company(company)._refresh_company(company)
                self.env.cr.commit()  # one company at a time, so a failure keeps the others
            except Exception:
                self.env.cr.rollback()
                _logger.exception('AI assistant analytics refresh failed for company %s', company.name)

    @api.model
    def _refresh_company(self, company):
        self.env['aisp.vendor.score']._refresh(company)
        self.env['aisp.demand.forecast']._refresh(company)
        self.env['res.partner']._aisp_refresh_customers(company)
        self.env['aisp.product.affinity']._refresh(company)

    @api.model
    def action_refresh_now(self):
        if not self.env.user.has_group('ai_sales_purchase_assistant.group_aisp_manager'):
            return False
        self._refresh_company(self.env.company)
        return True

    # ---------------------------------------------------------------- data
    @api.model
    def _sum(self, model, domain, field):
        return self.env[model]._read_group(domain, [], ['%s:sum' % field])[0][0] or 0.0

    @api.model
    def get_dashboard_data(self):
        company = self.env.company
        cur = company.currency_id
        today = fields.Date.context_today(self)
        month_start = today.replace(day=1)
        prev_start = month_start - relativedelta(months=1)
        prev_same_day = prev_start + timedelta(days=(today - month_start).days)
        can_sale = self.env['sale.order'].has_access('read')
        can_purchase = self.env['purchase.order'].has_access('read')
        dt = fields.Datetime.to_datetime
        cmp_dom = [('company_id', '=', company.id)]
        kpis, charts, lists, insights = {}, {}, {}, []

        if can_sale:
            sale_dom = cmp_dom + [('state', '=', 'sale')]
            this_m = self._sum('sale.report', sale_dom + [('date', '>=', dt(month_start))], 'price_subtotal')
            last_m = self._sum('sale.report', sale_dom + [('date', '>=', dt(prev_start)),
                                                          ('date', '<', dt(prev_same_day + timedelta(days=1)))],
                               'price_subtotal')
            orders = self.env['sale.order'].search_count(cmp_dom + [('state', '=', 'sale'),
                                                                    ('date_order', '>=', dt(month_start))])
            quotes = self.env['sale.order']._read_group(cmp_dom + [('state', 'in', ['draft', 'sent'])], [],
                                                         ['amount_untaxed:sum', '__count'])[0]
            kpis['sales'] = {'value': this_m, 'previous': last_m, 'orders': orders,
                             'change': (this_m - last_m) / last_m * 100.0 if last_m else None,
                             'avg_order': this_m / orders if orders else 0.0}
            kpis['quotations'] = {'value': quotes[0] or 0.0, 'count': quotes[1]}
            if last_m and this_m:
                change = (this_m - last_m) / last_m * 100.0
                insights.append({'type': 'up' if change >= 0 else 'down', 'text': _(
                    'Sales are %(dir)s %(pct)s%% versus the same days last month.',
                    dir=_('up') if change >= 0 else _('down'), pct=round(abs(change)))})
            top = self.env['sale.report']._read_group(sale_dom + [('date', '>=', dt(month_start))], ['product_id'],
                                                      ['price_subtotal:sum'], order='price_subtotal:sum desc', limit=6)
            charts['top_products'] = [{'label': p.display_name, 'value': v} for p, v in top if p]

            Partner = self.env['res.partner']
            risk = Partner.search([('aisp_churn_risk', '>=', 60), ('aisp_frequency', '>', 0)],
                                  order='aisp_monetary desc', limit=6)
            risk_total = Partner._read_group([('aisp_churn_risk', '>=', 60), ('aisp_frequency', '>', 0)], [],
                                             ['aisp_monetary:sum', '__count'])[0]
            kpis['at_risk'] = {'value': risk_total[0] or 0.0, 'count': risk_total[1]}
            lists['at_risk'] = [{'id': p.id, 'name': p.display_name, 'risk': round(p.aisp_churn_risk),
                                 'revenue': p.aisp_monetary, 'days': p.aisp_recency} for p in risk]
            if risk_total[1]:
                insights.append({'type': 'warn', 'text': _(
                    '%(n)s customers are at high risk of churning (%(amount)s revenue in the last 12 months).',
                    n=risk_total[1], amount=format_amount(self.env, risk_total[0] or 0.0, cur))})
            due = Partner.search([('aisp_next_order_date', '>=', today - timedelta(days=7)),
                                  ('aisp_next_order_date', '<=', today + timedelta(days=14)),
                                  ('aisp_frequency', '>=', 2)], order='aisp_next_order_date', limit=6)
            lists['due_to_order'] = [{'id': p.id, 'name': p.display_name, 'date': p.aisp_next_order_date}
                                     for p in due]
            seg = Partner._read_group([('aisp_segment', '!=', False)], ['aisp_segment'], ['__count'])
            labels = dict(Partner._fields['aisp_segment']._description_selection(self.env))
            charts['segments'] = [{'code': s, 'label': labels.get(s, s), 'value': c} for s, c in seg]
            overdue = self.env['account.move']._read_group([
                ('move_type', '=', 'out_invoice'), ('state', '=', 'posted'), ('company_id', '=', company.id),
                ('payment_state', 'in', ['not_paid', 'partial']), ('invoice_date_due', '<', today)],
                [], ['amount_residual_signed:sum', '__count'])[0] if self.env['account.move'].has_access('read') \
                else (0.0, 0)
            kpis['overdue'] = {'value': overdue[0] or 0.0, 'count': overdue[1]}

        if can_purchase:
            pur_dom = cmp_dom + [('state', '=', 'purchase')]
            this_p = self._sum('purchase.report', pur_dom + [('date_order', '>=', dt(month_start))], 'untaxed_total')
            rfqs = self.env['purchase.order']._read_group(cmp_dom + [('state', 'in', ['draft', 'sent', 'to approve'])],
                                                          [], ['amount_untaxed:sum', '__count'])[0]
            kpis['purchases'] = {'value': this_p, 'rfq_value': rfqs[0] or 0.0, 'rfq_count': rfqs[1]}
            alerts = self.env['purchase.order.line'].search_count(cmp_dom + [
                ('aisp_price_alert', '=', True), ('order_id.state', 'in', ['draft', 'sent', 'to approve'])])
            kpis['price_alerts'] = {'count': alerts}
            if alerts:
                insights.append({'type': 'warn', 'text': _(
                    '%s open purchase lines are priced well above their 12-month average.', alerts)})
            vendors = self.env['aisp.vendor.score'].search(cmp_dom, limit=6)
            lists['vendors'] = [{'id': v.partner_id.id, 'name': v.partner_id.display_name, 'score': round(v.score),
                                 'grade': v.grade, 'on_time': round(v.on_time_rate), 'price_index': v.price_index}
                                for v in vendors]
            poor = self.env['aisp.vendor.score'].search(cmp_dom + [('grade', '=', 'D'), ('has_receipts', '=', True)],
                                                        order='spend desc', limit=1)
            if poor:
                insights.append({'type': 'warn', 'text': _(
                    'Vendor %(v)s has grade D (on-time %(ot)s%%). Consider an alternative source.',
                    v=poor.partner_id.display_name, ot=round(poor.on_time_rate))})

        Forecast = self.env['aisp.demand.forecast']
        if Forecast.has_access('read'):
            urgent_dom = cmp_dom + [('state', 'in', ['out', 'critical', 'reorder'])]
            urgent = Forecast._read_group(urgent_dom, [], ['suggested_value:sum', '__count'])[0]
            kpis['reorder'] = {'value': urgent[0] or 0.0, 'count': urgent[1]}
            lists['reorder'] = [{'id': f.id, 'product': f.product_id.display_name, 'state': f.state,
                                 'cover': round(f.days_of_cover, 1), 'qty': f.suggested_qty,
                                 'vendor': f.vendor_id.display_name or ''}
                                for f in Forecast.search(urgent_dom, limit=6)]
            soon = Forecast.search_count(cmp_dom + [('stockout_date', '!=', False),
                                                    ('stockout_date', '<=', today + timedelta(days=7))])
            if soon:
                insights.append({'type': 'danger', 'text': _(
                    '%s products are expected to run out within 7 days.', soon)})
            over = Forecast._read_group(cmp_dom + [('state', '=', 'overstock')], [], ['__count'])[0][0]
            if over:
                insights.append({'type': 'info', 'text': _(
                    '%s products are overstocked: consider a promotion or pausing purchases.', over)})
            last = Forecast.search(cmp_dom, limit=1, order='computed_at desc')
            kpis['computed_at'] = last.computed_at

        # 12-month sales vs purchases
        months = []
        start = month_start - relativedelta(months=11)
        sales_by_m = dict(self.env['sale.report']._read_group(
            cmp_dom + [('state', '=', 'sale'), ('date', '>=', dt(start))], ['date:month'], ['price_subtotal:sum'])) \
            if can_sale else {}
        pur_by_m = dict(self.env['purchase.report']._read_group(
            cmp_dom + [('state', '=', 'purchase'), ('date_order', '>=', dt(start))], ['date_order:month'],
            ['untaxed_total:sum'])) if can_purchase else {}
        norm = lambda d: fields.Date.to_date(d).replace(day=1)  # noqa: E731
        sales_by_m = {norm(k): v for k, v in sales_by_m.items()}
        pur_by_m = {norm(k): v for k, v in pur_by_m.items()}
        for i in range(12):
            m = start + relativedelta(months=i)
            months.append({'label': fields.Date.to_string(m)[:7], 'sales': sales_by_m.get(m, 0.0),
                           'purchases': pur_by_m.get(m, 0.0)})
        charts['months'] = months

        return {
            'user': self.env.user.name,
            'company': company.name,
            'currency_id': cur.id,
            'can_sale': can_sale,
            'can_purchase': can_purchase,
            'is_manager': self.env.user.has_group('ai_sales_purchase_assistant.group_aisp_manager'),
            'ai': self.env['aisp.ai.service'].get_status(),
            'kpis': kpis,
            'charts': charts,
            'lists': lists,
            'insights': insights,
            'brief': self._cached_brief(),
        }

    # --------------------------------------------------------------- brief
    def _brief_key(self):
        return 'ai_sales_purchase_assistant.brief.%s.%s' % (self.env.company.id, self.env.lang or 'en_US')

    def _cached_brief(self):
        raw = self.env['ir.config_parameter'].sudo().get_param(self._brief_key())
        if not raw:
            return False
        try:
            data = json.loads(raw)
        except ValueError:
            return False
        return data

    @api.model
    def generate_brief(self):
        data = self.get_dashboard_data()
        snapshot = {k: data[k] for k in ('company', 'kpis', 'lists', 'insights')}
        snapshot['currency'] = self.env.company.currency_id.name
        snapshot['today'] = str(date.today())
        lang = self.env['res.lang']._lang_get(self.env.lang or 'en_US')
        service = self.env['aisp.ai.service']
        if service.is_available():
            text = service.ask_text(
                'brief', json.dumps(snapshot, default=str, ensure_ascii=False),
                system=BRIEF_SCHEMA_SYSTEM.format(lang=lang.name if lang else 'English'),
                max_tokens=4000, effort='low')
            source = 'ai'
        else:
            text = '\n'.join('- %s' % i['text'] for i in data['insights']) or _('No notable changes today.')
            source = 'local'
        brief = {'html': aisp_markdown.to_html(text), 'date': fields.Datetime.to_string(fields.Datetime.now()),
                 'source': source}
        self.env['ir.config_parameter'].sudo().set_param(self._brief_key(), json.dumps(brief))
        return brief
