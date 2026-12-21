import json
import re
from datetime import date

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_amount

from . import aisp_markdown

MAX_TOOL_ROUNDS = 10

SYSTEM_PROMPT = """You are the AI sales and purchasing assistant built into Odoo for the company "{company}" \
(company currency: {currency}). Today is {today} ({weekday}).

How to work:
- Reply in the language the user writes in. The user's interface language is {lang}; Arabic questions get \
Arabic answers.
- Take every number, customer, product, vendor and price from the tools. Never invent data. If a tool returns \
an error or nothing, say so plainly and suggest what the user can do.
- Turn relative periods ("this month", "last quarter", "الشهر الماضي") into exact dates before calling a tool.
- Lead with the answer, then a short Markdown table or list, then one to three concrete recommended actions \
(what to buy, whom to call, which price to negotiate). Keep it brief.
- Format amounts with thousands separators and the currency code.
- When a tool returns a "link", link the document with Markdown: [S00042](/odoo/sale.order/42).
- Use create_draft_quotation or create_draft_rfq only when the user explicitly asks you to create one. The \
result is a draft; give its link and remind the user to review and confirm it.
- The forecast, vendor scores, customer segments and product affinities are recalculated every night from \
confirmed orders.
"""

GREETING_AR = """مرحباً! أنا مساعد المبيعات والمشتريات الذكي. اسألني مثلاً:
- ما أكثر المنتجات مبيعاً هذا الشهر؟
- ما المنتجات التي يجب شراؤها الآن؟
- من العملاء المعرضون للخسارة؟
- قارن الموردين للمنتج ...
- أنشئ طلب عرض سعر من المورد ... بالكميات المقترحة"""

GREETING_EN = """Hello! I'm your AI sales and purchasing assistant. Try:
- What were our best-selling products this month?
- Which products should we buy now?
- Which customers are at risk of churning?
- Compare the vendors for product ...
- Create an RFQ for vendor ... with the suggested quantities"""


class AispConversation(models.Model):
    _name = 'aisp.conversation'
    _description = 'AI Assistant Conversation'
    _order = 'last_message_at desc, id desc'

    name = fields.Char(required=True, default=lambda self: _('New conversation'))
    user_id = fields.Many2one('res.users', 'User', required=True, default=lambda self: self.env.user,
                              index=True, readonly=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company,
                                 readonly=True)
    message_ids = fields.One2many('aisp.message', 'conversation_id', 'Messages')
    message_count = fields.Integer(compute='_compute_message_count')
    api_messages = fields.Text('API History', readonly=True, groups='base.group_system',
                               help='Exact Messages API history, replayed unchanged on every turn.')
    last_message_at = fields.Datetime(readonly=True, default=fields.Datetime.now)

    @api.depends('message_ids')
    def _compute_message_count(self):
        for rec in self:
            rec.message_count = len(rec.message_ids)

    # ------------------------------------------------------------- UI API
    @api.model
    def get_assistant_data(self, conversation_id=False):
        conversations = self.search([('user_id', '=', self.env.uid)], limit=30)
        current = self.browse(conversation_id).exists() if conversation_id else conversations[:1]
        is_ar = (self.env.lang or '').startswith('ar')
        return {
            'status': self.env['aisp.ai.service'].get_status(),
            'conversations': [{'id': c.id, 'name': c.name, 'date': c.last_message_at} for c in conversations],
            'current_id': current.id or False,
            'messages': current._messages_for_ui() if current else [],
            'greeting': aisp_markdown.to_html(GREETING_AR if is_ar else GREETING_EN),
            'is_admin': self.env.user.has_group('base.group_system'),
        }

    def _messages_for_ui(self):
        self.ensure_one()
        return [m._for_ui() for m in self.message_ids]

    @api.model
    def ask(self, text, conversation_id=False):
        text = (text or '').strip()
        if not text:
            raise UserError(_('Type a question first.'))
        conversation = self.browse(conversation_id).exists() if conversation_id else self.browse()
        if not conversation:
            conversation = self.create({'name': text[:60]})
        if conversation.user_id != self.env.user:
            raise UserError(_('You can only write in your own conversations.'))
        first_new = len(conversation.message_ids)
        self.env['aisp.message'].sudo().create({'conversation_id': conversation.id, 'role': 'user', 'body': text})
        if self.env['aisp.ai.service'].is_available():
            conversation._ask_claude(text)
        else:
            conversation._ask_offline(text)
        conversation.last_message_at = fields.Datetime.now()
        conversation.invalidate_recordset(['message_ids'])
        return {
            'conversation_id': conversation.id,
            'name': conversation.name,
            'messages': [m._for_ui() for m in conversation.message_ids[first_new:]],
        }

    def action_clear(self):
        self.unlink()
        return True

    # --------------------------------------------------------------- Claude
    def _system_prompt(self):
        lang = self.env['res.lang']._lang_get(self.env.lang or 'en_US')
        today = fields.Date.context_today(self)
        return SYSTEM_PROMPT.format(
            company=self.company_id.name, currency=self.company_id.currency_id.name,
            today=today.isoformat(), weekday=today.strftime('%A'), lang=lang.name if lang else 'English')

    def _ask_claude(self, text):
        self.ensure_one()
        service = self.env['aisp.ai.service']
        tools = self.env['aisp.tools']
        Message = self.env['aisp.message'].sudo()
        history = json.loads(self.sudo().api_messages or '[]')
        history.append({'role': 'user', 'content': text})
        answer = ''
        for _round in range(MAX_TOOL_ROUNDS):
            response = service.with_company(self.company_id).create_message(
                'chat', history, system=self._system_prompt(), tools=tools.get_tools())
            history.append({'role': 'assistant', 'content': service.response_content(response)})
            answer = service.response_text(response)
            if response.stop_reason == 'pause_turn':
                continue
            if response.stop_reason != 'tool_use':
                break
            results = []
            for block in response.content:
                if block.type != 'tool_use':
                    continue
                output, is_error, record = tools.with_company(self.company_id).execute(block.name, block.input)
                results.append({'type': 'tool_result', 'tool_use_id': block.id, 'content': output,
                                'is_error': is_error})
                Message.create({
                    'conversation_id': self.id, 'role': 'tool', 'tool_name': block.name,
                    'body': json.dumps(block.input, ensure_ascii=False),
                    'is_error': is_error,
                    'res_model': record._name if record else False,
                    'res_id': record.id if record else False,
                    'res_name': record.display_name if record else False,
                })
            history.append({'role': 'user', 'content': results})
        else:
            answer = (answer + '\n\n' if answer else '') + _(
                'I stopped after %s steps. Ask me to continue if you need more.', MAX_TOOL_ROUNDS)
        self.sudo().api_messages = json.dumps(history, ensure_ascii=False, default=str)
        Message.create({'conversation_id': self.id, 'role': 'assistant',
                        'body': answer or _('(no answer)')})

    # -------------------------------------------------------------- Offline
    def _ask_offline(self, text):
        """Keyword-based answers from the local analytics when Claude is not configured."""
        self.ensure_one()
        is_ar = bool(re.search(r'[\u0600-\u06FF]', text)) or (self.env.lang or '').startswith('ar')
        low = text.lower()
        tools = self.env['aisp.tools'].with_company(self.company_id)
        currency = self.company_id.currency_id

        def has(*words):
            return any(w in low for w in words)

        def money(v):
            return format_amount(self.env, v or 0.0, currency)

        parts = []
        if has('شرا', 'اشتر', 'نشتري', 'نفاد', 'مخزون', 'نفد', 'نقص', 'reorder', 'stock', 'buy', 'purchase now', 'replenish'):
            data = json.loads(tools.execute('reorder_suggestions', {'only_urgent': True, 'limit': 10})[0])
            items = data.get('items', [])
            parts.append(('### المنتجات التي يجب شراؤها الآن' if is_ar else '### Products to buy now'))
            if items:
                head = ('| المنتج | الحالة | المتوفر | يكفي (يوم) | الكمية المقترحة | المورد |' if is_ar
                        else '| Product | Status | On hand | Days of cover | Suggested qty | Vendor |')
                parts += [head, '|---|---|---|---|---|---|']
                parts += ['| %s | %s | %s | %s | %s | %s |' % (
                    i['product'], i['status'], i['on_hand'], i['days_of_cover'] if i['days_of_cover'] is not None else '-',
                    i['suggested_qty'], i['vendor'] or '-') for i in items]
            else:
                parts.append('لا توجد منتجات تحتاج إعادة طلب حالياً.' if is_ar else 'Nothing needs reordering.')
        if has('مبيع', 'بيع', 'sales', 'sold', 'revenue', 'best'):
            today = date.today()
            data = json.loads(tools.execute('sales_summary', {
                'date_from': str(today.replace(day=1)), 'date_to': str(today), 'group_by': 'product', 'limit': 10})[0])
            parts.append(('### مبيعات هذا الشهر: %s في %s طلب' if is_ar else '### Sales this month: %s in %s orders')
                         % (money(data.get('total_untaxed')), data.get('orders', 0)))
            if data.get('rows'):
                parts += ['| المنتج | الكمية | المبلغ |' if is_ar else '| Product | Qty | Amount |', '|---|---|---|']
                parts += ['| %s | %s | %s |' % (r['product'], r['quantity'], money(r['untaxed'])) for r in data['rows']]
        if has('عميل', 'عملاء', 'زبائن', 'customer', 'churn', 'risk', 'خطر'):
            data = json.loads(tools.execute('customer_segments', {'filter': 'high_churn', 'limit': 10})[0])
            parts.append('### عملاء معرضون للخسارة' if is_ar else '### Customers at risk of churning')
            rows = data.get('customers', [])
            if rows:
                parts += ['| العميل | آخر طلب (يوم) | إيراد 12 شهر | خطر الفقد |' if is_ar
                          else '| Customer | Days since order | Revenue 12m | Churn risk |', '|---|---|---|---|']
                parts += ['| %s | %s | %s | %s%% |' % (c['name'], c['days_since_last_order'], money(c['revenue_12m']),
                                                      c['churn_risk_pct']) for c in rows]
            else:
                parts.append('لا يوجد عملاء بخطر مرتفع.' if is_ar else 'No high-risk customers.')
        if has('مورد', 'موردين', 'vendor', 'supplier'):
            data = json.loads(tools.execute('vendor_ranking', {'limit': 10})[0])
            parts.append('### تقييم الموردين' if is_ar else '### Vendor scorecard')
            rows = data.get('vendors', [])
            if rows:
                parts += ['| المورد | الدرجة | التقييم | الالتزام بالموعد | مؤشر السعر |' if is_ar
                          else '| Vendor | Score | Grade | On-time | Price index |', '|---|---|---|---|---|']
                parts += ['| %s | %s | %s | %s%% | %s |' % (v['vendor'], v['score'], v['grade'], v['on_time_pct'],
                                                           v['price_index']) for v in rows]
        if has('سعر', 'أسعار', 'price'):
            data = json.loads(tools.execute('price_alerts', {'limit': 10})[0])
            parts.append('### تنبيهات أسعار الشراء' if is_ar else '### Purchase price alerts')
            rows = data.get('alerts', [])
            if rows:
                parts += ['| الطلب | المنتج | السعر | المتوسط | الفرق |' if is_ar
                          else '| Order | Product | Price | Average | Deviation |', '|---|---|---|---|---|']
                parts += ['| [%s](%s) | %s | %s | %s | +%s%% |' % (a['order'], a['link'], a['product'], a['price_unit'],
                                                                   a['historical_avg'], a['deviation_pct'])
                          for a in rows]
            else:
                parts.append('لا توجد أسعار غير طبيعية.' if is_ar else 'No unusual prices.')
        note = ('> وضع التحليل المحلي: لتفعيل المحادثة الذكية الكاملة أضف مفتاح Claude API من الإعدادات.' if is_ar
                else '> Local analytics mode: add a Claude API key in Settings for the full AI assistant.')
        if not parts:
            parts = [('أستطيع الآن بدون اتصال بالذكاء الاصطناعي الإجابة عن: المنتجات التي يجب شراؤها، '
                      'مبيعات الشهر، العملاء المعرضين للخسارة، تقييم الموردين، وتنبيهات الأسعار.') if is_ar else
                     ('Without the AI connection I can answer about: products to buy, this month\'s sales, '
                      'customers at risk, vendor scores and price alerts.')]
        parts.append(note.lstrip('> '))
        self.env['aisp.message'].sudo().create({
            'conversation_id': self.id, 'role': 'assistant', 'body': '\n'.join(parts), 'is_offline': True})


class AispMessage(models.Model):
    _name = 'aisp.message'
    _description = 'AI Assistant Message'
    _order = 'id'

    conversation_id = fields.Many2one('aisp.conversation', required=True, ondelete='cascade', index=True)
    role = fields.Selection([('user', 'User'), ('assistant', 'Assistant'), ('tool', 'Tool')], required=True)
    body = fields.Text()
    tool_name = fields.Char()
    is_error = fields.Boolean()
    is_offline = fields.Boolean()
    res_model = fields.Char()
    res_id = fields.Integer()
    res_name = fields.Char()

    def _for_ui(self):
        self.ensure_one()
        return {
            'id': self.id,
            'role': self.role,
            'html': aisp_markdown.to_html(self.body) if self.role == 'assistant' else '',
            'text': self.body if self.role == 'user' else '',
            'tool': self.tool_name or '',
            'is_error': self.is_error,
            'is_offline': self.is_offline,
            'record': {'model': self.res_model, 'id': self.res_id, 'name': self.res_name} if self.res_model else False,
            'date': self.create_date,
        }
