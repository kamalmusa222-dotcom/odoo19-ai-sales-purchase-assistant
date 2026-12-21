# AI Sales & Purchase Assistant for Odoo 19

`ai_sales_purchase_assistant` adds an AI assistant to Odoo 19 Sales and Purchase. A chat assistant built on Claude answers questions about your own data. Forecasting, scoring and alerts run locally inside Odoo. All analytics work without an API key; the Claude features switch on once a key is set. The module ships with a full Arabic translation.

## Features

### Assistant (Claude API)
- **Chat with your data** in Arabic or English: sales, purchases, stock, customers, vendors, open documents. Claude calls 13 tools that read Odoo with the current user's access rights, so a salesperson cannot read purchase data through it.
- **Drafts only**: on request it creates draft quotations and RFQs. A person reviews and confirms them.
- **Daily brief**: a short written summary of the dashboard with today's actions.
- **AI writing**: follow-up e-mails for quotations and sales descriptions for products. You can pick the language and tone, and edit the text before sending.
- **Vendor document reader**: upload a vendor quotation, proforma invoice or price list (PDF or image). Claude extracts the vendor and every line, then matches them to your vendors (by VAT, e-mail, name) and products (by vendor code, internal reference, barcode, name). The result is a draft RFQ with the file attached.
- **Usage log**: tokens, duration and estimated cost for every request.
- **Local mode**: without a key, the chat answers common questions (what to buy, this month's sales, at-risk customers, vendor scores, price alerts) from local analytics.

### Analytics (no API key needed)
- **Smart reordering**: Holt (trend-aware) exponential smoothing of weekly sales gives daily demand. Safety stock comes from demand variability and the target service level, then reorder point, target stock, days of cover, expected stock-out date and a suggested quantity. One click creates RFQs grouped by the best vendor (price weighted by vendor score).
- **Vendor scorecard**: on-time rate, average delay, fill rate, return rate, and a price index against other vendors for the same products. Score 0-100, grade A-D.
- **Customer intelligence**: RFM segments (champion, loyal, at risk, lost…), churn risk from order rhythm, payment risk from overdue invoices, and expected next order date. Warnings appear on quotations.
- **Cross-sell**: market-basket analysis (support, confidence, lift). Quotations show a suggestions button to add products bought together.
- **Purchase price alerts**: purchase lines priced above the 12-month average (threshold in Settings) are flagged on the order.
- **Dashboard** (OWL): KPIs, a 12-month sales vs purchases chart, top products, customer segments, products to buy now, at-risk customers, vendor ranking, customers due to order.

Analytics are recalculated every night by a scheduled action, or on demand from the dashboard or Settings.

## Installation

1. Copy `ai_sales_purchase_assistant` into your addons path.
2. Install **AI Sales & Purchase Assistant**. It depends on `sale_management`, `purchase_stock` and `mail`.
3. For the Claude features, install the official SDK on the Odoo server and restart Odoo:
   ```
   pip install anthropic
   ```
4. Create an API key in the Claude Console (platform.claude.com → API Keys). Then open **AI Assistant → Configuration → Settings**, paste the key, choose the model and press **Test connection**.

The default model is Claude Opus 5.5; Sonnet 5.5, Haiku 5.5 and Fable 5.2 can be selected. Requests use the API's server-side refusal fallback on the models that support it.

## Security

- Groups: **AI Assistant / User** (implied by Sales and Purchase users) and **Administrator**.
- Conversations are private to their user. Administrators see all conversations and the usage log.
- The API key is stored as a system parameter, visible only to system administrators.

## Tests

```
odoo -d <test_db> -i ai_sales_purchase_assistant --test-tags=/ai_sales_purchase_assistant --stop-after-init
```

The tests mock the Claude API, so they need no key or network.

## License

LGPL-3
