# Lily Service – WhatsApp AI Agent: Build Spec for Claude Code (v4)

You are a senior engineer building a WhatsApp AI customer-service agent for **Lily Service** (Kuwait event & catering rentals).
The existing system is in `wafaa99x/lily-service-project`; a read-only copy is in `docs/reference/lily-service-project/` (read `PROJECT.md`, `supabase-schema.sql`, the migrations, `shopify-order-webhook.ts` for context). **Never modify that folder.**

## Decisions already made (v4)
1. **The bot is a new, separate server project: `lily-bot`** (Python, FastAPI), deployed on a VPS.
2. **The bot connects directly to Supabase Postgres** as the restricted user `lily_bot` (option B). Its own tables live in schema `bot`. Booking access **only** through SQL functions (`slot_status`, `create_booking_hold`, `upgrade_booking_hold`, `release_booking_hold`, `get_booking_hold`); read-only on `products`, `delivery_zones`, `blocked_slots`, `booking_slots`; **no** access to `bookings` / `booking_rejections`. No Node `/api/bot/*` booking routes.
   - Prices/products → **Shopify Admin API, read-only**
   - KNET payment link → **FastAPI payment server** `/api/payment/start`
3. **Images live on the VPS** (`media/` folder, Docker volume). No Supabase Storage, no service-role key in the bot.
4. **The bot never creates bookings.** It checks availability, creates temporary holds and alerts the owner. A booking is created only after payment, by the existing order webhook.
5. **Build the bot server first** with fakes and a local Postgres copy of the Supabase schema, so it runs and is tested without any credentials.
6. Credentials: create `.env.example` with every variable and **ask me for real values only when a phase needs them**. Never hard-code secrets.

**Section 14 overrides everything above it where they conflict** (architecture, DB access, media, escalation modes, gifts, env, phase order).

Work **one phase at a time**. Stop at the end of each phase so I can review.

---

## 0. The existing system (facts, don't re-design these)

| Part | Where | What it does |
|---|---|---|
| **Supabase Postgres** | project `adcjzrstjrdxzfobcfbl` | Tables `products`, `bookings`, `blocked_slots`, `delivery_zones`, `booking_rejections`, `availability_ping`; view `booking_slots` |
| **DB trigger `enforce_booking_integrity`** | Supabase | **The booking authority.** Rejects: past dates, slot start < now + 24h (06:30 / 14:30 Asia/Kuwait), admin blocks, same product booked, linked product booked (Naseem ↔ Dafwa via `products.linked_product_id`), ≥ 2 places used in (date, slot). Uses `pg_advisory_xact_lock` per (date, slot). |
| **Node/Express `server.js`** | Render `lily-service-project-jk88.onrender.com` | Admin login (JWT), `/api/admin/db` passthrough, Shopify sync + webhook forwarding to Supabase Edge Functions |
| **Edge Function `shopify-order-webhook`** | Supabase | On `orders/paid` → reads line-item props `_bk_date` / `_bk_slot` → inserts `bookings` (trigger validates) → failures go to `booking_rejections` |
| **FastAPI payment API** | `https://api.lilyserve.com` | `POST /api/payment/start {cart, customer, total_amount}` → `{success, payment_url}` (KNET). Repo not yet reviewed. |
| **Shopify theme** | widget, cart, delivery fee, KNET customer page | Reads `booking_slots` view with the anon key; delivery fee = one of 4 fee variants (3/5/7/10) |
| **Admin panel** | `admin-panel.html` (single-file SPA served by Node) | Dashboard, bookings, orders, blocks, products |

Key consequences:
- **Website bookings only exist after payment.** There is no "hold" concept today.
- Prices of packages and add-ons live in **Shopify** (add-ons are products with `is_bookable = false`). Delivery fees live in `delivery_zones` (and are duplicated in `cart-v.js`).
- The bot must **reuse the trigger rules**, not re-implement them.

---

## 1. Target architecture

```
Customer (WhatsApp)
   │
Meta WhatsApp Cloud API ──webhook──► lily-bot (NEW, Python FastAPI on VPS, HTTPS)
   ├─ ingest: dedupe, 6s debounce, voice → text
   ├─ conversation store (Supabase schema `bot`)
   ├─ handoff gate (mode human / waiting_owner → silent)
   ├─ orchestrator ──► Claude API (prompt + history + tools)
   ├─ tools ──► Supabase SQL functions  (availability, holds; same rules as trigger)
   │        ──► Shopify Admin API       (package/add-on prices, cached)
   │        ──► delivery_zones          (fees)
   │        ──► FastAPI /api/payment/start (KNET link)
   ├─ guard (checks every reply)
   └─ owner API (AI Inbox) ◄── admin-panel.html via Node proxy /api/bot/*
Website (Shopify) ─► booking_slots view now also counts active WhatsApp holds
Paid order (web or WhatsApp link) ─► existing order webhook ─► bookings (hold converted)
```

**Principles**
1. One rule set: move the trigger's checks into a SQL function `slot_status(...)` that the trigger, the hold function and the bot all call.
2. The AI never decides or calculates. Tools return statuses, prices, totals and approved phrases.
3. WhatsApp holds appear on the website automatically (through the `booking_slots` view the widget already reads). No theme change needed for that.
4. One agent, official `anthropic` Python SDK. No LangChain / RAG / MCP.

---

## 2. Repos and where code goes

| Repo | Changes |
|---|---|
| **`lily-bot`** (NEW) | The whole bot service (below) |
| **`lily-service-project`** | New SQL migration, small edit to `shopify-order-webhook.ts`, Node proxy route, AI Inbox page in `admin-panel.html` |
| **FastAPI payment repo** | Server-to-server call from the bot with an API key + pass-through of `_bk_hold` (see §8) **[NEEDS REVIEW OF THAT REPO]** |

`lily-bot` structure:
```
app/
├── main.py, config.py, db.py (asyncpg pool to Supabase, service connection)
├── whatsapp/   webhook.py, ingest.py, sender.py, templates.py, transcribe.py
├── ai/         orchestrator.py, tools.py, guard.py, prompt/lily_system.md, prompt/examples.md
├── booking/    availability.py, holds.py, timing.py, logistics.py   (thin wrappers over SQL functions)
├── pricing/    catalog.py (Shopify prices, cached), delivery.py, quote.py
├── payments/   knet.py (calls FastAPI /api/payment/start)
├── media/      library.py
├── owner/      notifier.py, routes.py
├── jobs/       workers.py (APScheduler inside the app to start)
└── sql/        bot schema migrations (idempotent .sql, same style as the main repo)
tests/rules/, tests/conversations/
deploy/         Dockerfile or systemd unit, nginx.conf example
```

---

## 3. Database changes

### 3.1 Migration in `lily-service-project`: `supabase-migration-2026-12-whatsapp-holds.sql`
Same style as existing migrations: idempotent, header explaining what it does, safe while the shop is live, CHECK queries and UNDO at the bottom.

1. **`public.booking_holds`**
   `id uuid pk, product_id text fk products, booking_date date, slot text check (morning/evening), conversation_id uuid, customer_phone text, hold_type text check ('soft','payment'), status text check ('active','converted','expired','released') default 'active', capacity_override boolean default false, expires_at timestamptz not null, converted_booking_id uuid, created_at timestamptz default now()`.
   RLS on, **no** anon/authenticated policies (service connection only).
2. **`bookings`** add: `source text default 'website'` (`website` / `whatsapp` / `manual`), `hold_id uuid`, `preferred_time text`.
3. **`public.slot_status(p_product text, p_date date, p_slot text, p_exclude_hold uuid default null, p_allow_over_capacity boolean default false) returns text`**
   Extract exactly the current trigger checks, in this order, and add holds:
   `not_bookable` → `past` → `under_24h` → `blocked` → `package_booked` (booking **or active hold** on the product) → `linked_booked` (booking or active hold on the linked product) → `period_full` (places used by bookings + package blocks + **active holds**, pair counted once, same DISTINCT/LEAST logic) → `available`.
   An active hold = `status='active' AND expires_at > now()`. Exclude `p_exclude_hold`.
4. **Rewrite `enforce_booking_integrity()`** to keep its early returns (inactive row, edit without moving), take the advisory lock, then call `slot_status(NEW..., NEW.hold_id, <override>)` and raise the **same exception messages** as today for each status (the order webhook and `booking_rejections` depend on them). `<override>` = the hold referenced by `NEW.hold_id` has `capacity_override = true`. After a successful insert with `hold_id`, mark that hold `converted` (AFTER INSERT trigger).
5. **`public.create_booking_hold(p_product, p_date, p_slot, p_conversation uuid, p_phone text, p_type text, p_minutes int, p_override boolean default false) returns jsonb`**
   Takes the same advisory lock, calls `slot_status`, inserts only if `available` (or `period_full` with `p_override`), returns `{status, hold_id, expires_at}`. Grant execute only to the service role.
6. **`public.release_booking_hold(p_hold uuid, p_status text)`** → `released` / `expired`.
7. **`booking_slots` view**: add a third `UNION ALL` branch for active holds (priority 2). Same 4 output columns, so the widget and cart pick it up with no theme change.
8. Triggers on `booking_holds` insert/update → `bump_availability_ping()` so open product pages refresh.
9. CHECK queries: Naseem hold blocks Dafwa in `booking_slots`; a hold + 1 booking = slot full; expired hold frees the slot.

Test this migration against a local Postgres in CI (copy the existing schema + migrations in order, then this one).

### 3.2 Bot schema in Supabase: `bot.*` (lives in the `lily-bot` repo, `sql/001_bot_schema.sql`)

| Table | Columns |
|---|---|
| `bot.catalog` | product_id (fk public.products), key (`stand_naseem`…), name_ar, name_en, shopify_variant_id, floor_rule (`ground_only`/`wide_stairs`), auto_bookable, detail_media_id, required_fields (jsonb), rules (jsonb: phrase limits, tray limits…) |
| `bot.catalog_addons` | key, applies_to (text[] of catalog keys), name_ar, shopify_variant_id, max_qty, escalate (bool, e.g. hostess), notes |
| `bot.area_aliases` | delivery_zone_id fk public.delivery_zones, alias (normalised) |
| `bot.media` | id, file_url, mime, caption_ar, wa_media_id, wa_media_uploaded_at |
| `bot.settings` | key, value jsonb |
| `bot.conversations` | id, phone (E.164 unique), customer_name, language, mode (`bot`/`human`/`waiting_owner`), stage, booking_draft jsonb, active_hold_id, last_customer_msg_at, last_bot_msg_at |
| `bot.messages` | id, conversation_id, direction, kind, text, media_id, wa_message_id unique, is_draft, created_at |
| `bot.owner_alerts` | id, conversation_id, reason, summary, payload jsonb, status, resolved_by, resolved_at |
| `bot.tool_logs` | id, conversation_id, turn_id, tool, input, output, duration_ms, tokens jsonb, created_at |
| `bot.reply_feedback` | id, message_id, rating, note, created_by |

**Prices are NOT stored in the bot.** `pricing/catalog.py` reads variant prices from the Shopify Admin API (token already used by Node) and caches them for 10 minutes. The checkout charges Shopify prices, so the quote must match them.

### 3.3 Seed data for `bot.*`

**Catalog** (map to the real `products.id` values; find them by name / `shopify_product_id` and show me the mapping before inserting):

| key | floor_rule | auto_bookable | notes |
|---|---|---|---|
| stand_naseem | wide_stairs | true | linked to Dafwa already in `products`; no phrases; cold cups only as extras |
| stand_dafwa | wide_stairs | true | up to 5 phrases (20 cards) |
| lily_cake | wide_stairs | true | 2 cakes of cheesecake/tiramisu/saffron; ≤5 card phrases + 1 circle phrase |
| ice_cream | **ground_only** | true | extra biscuits → ask flavour split |
| diyafa_mawj | wide_stairs | true | 3 trays (choc, sweets, savory); phrase ≤4 words; max 5 trays; drink swap |
| diyafa_rose | wide_stairs | true | 2 trays (choc, savory); frame phrase/image; max 3 trays; drink swap |
| stand_tawziat | wide_stairs | **false** | always owner |

Expected Shopify prices (use only to **verify** what Shopify returns; flag mismatches to me): Naseem 38, Dafwa 38, Lily Cake 65, Ice Cream 45, Mawj 60, Rose 47, Tawziat 28. Add-ons: cups +10/+20/+30 = 2/4/6, cake plates +10/+20 = 3/5, ice cream +20 biscuits = 5, chocolate tray 16, sweets tray 12, savory/grape leaves tray 12, swap to chocolate +5, swap savory→sweets free, hostess 15 (escalate). If an add-on has no Shopify variant, list it as **[TODO-CLIENT: create variant]**.

**Suppliers** (in `rules` of the Diyafa packages): Chocolate: Nobles (2 fixed), Milagro (2 fixed), La mer (choose 4), Chocolate and More (choose 2). Arabic sweets: House 28 (Buqsha), Host (Ghorayeba). Savory: La mer (mixed), Arkan (savory **or** 100 grape leaves). One supplier per tray. Popular (only if asked): Nobles, House 28, Arkan.

**Areas:** fees come from `public.delivery_zones` (131 rows). Generate `bot.area_aliases` with normalised Arabic + common English spellings. Also write a check script that compares `delivery_zones` with `DELIVERY_DATA` in `cart-v.js` and reports differences.

**Settings:**
```
morning_window = {"start":"06:30","end":"08:30","ends_at":"12:00"}
evening_window = {"start":"14:30","end":"18:30","ends_at":"23:00"}
soft_hold_minutes = 60
payment_hold_minutes = 120
payment_reminder_minutes = 90
debounce_seconds = 6
history_messages = 25
max_tool_calls_per_turn = 8
bot_mode = "draft"                  # draft | auto
payment_link_mode = "owner_sends"   # owner_sends | bot_sends  [CLIENT DECISION]
deema_formula = null                # [TODO-CLIENT]
ai_disclosure_policy = "dont_volunteer_dont_deny"   # [CLIENT DECISION]
model_main = "claude-sonnet-5-5"
model_light = "claude-haiku-5-5"
```
(24h rule and capacity 2 are **not** settings. They live in `slot_status()`.)

**Media ids:** `general_prices`, `booking_policy`, `diyafa_mawj_details`, `diyafa_rose_details`, `stand_dafwa_details`, `stand_naseem_details`, `lily_cake_details`, `lily_cake_circle_phrase`, `lily_cake_card_phrase`, `ice_cream_details`, `tawziat_details`, `choc_nobles`, `choc_milagro`, `choc_lamer`, `choc_and_more`, `sweets_house28_host`, `savory_arkan`, `arkan_grape_leaves`, `savory_lamer`, `vendors_overview` **[TODO-CLIENT: missing]**, `ice_cream_phrase_zoom`, `dafwa_phrase_zoom` **[TODO-CLIENT: crops]**. Store in Supabase Storage (bucket `bot-media`, private).

---

## 4. Business rules

### 4.1 Availability (`booking/availability.py`)
`check_availability(key, date, slot)`:
1. `auto_bookable = false` → `needs_owner`
2. `SELECT public.slot_status(product_id, date, slot)` → map: `available`, `under_24h`, `blocked` (say unavailable, don't mention admin), `package_booked` / `linked_booked` → `package_booked`, `period_full`, `past`.
3. Always return `alternatives`: other auto-bookable packages with `available` for the same date+slot, and whether the other slot that day is free for this package.

### 4.2 Holds (`booking/holds.py`)
- `soft` (60 min): customer asks to wait/think after hearing it's available.
- `payment` (120 min): when all details are collected and the bill is accepted.
- Both via `create_booking_hold()`. A hold blocks the slot on WhatsApp **and the website**.
- Upgrading soft → payment: release the soft hold and create the payment hold in one transaction.
- Owner-approved `period_full`: create the hold with `p_override = true`.
- Jobs (every minute): payment hold at 90 min unpaid → reminder; expired → `release_booking_hold(id,'expired')`, polite message, log.
- Second customer asks for a held slot → they get `package_booked` + alternatives; the first customer gets an early polite "please confirm" nudge (once).

### 4.3 Timing (`booking/timing.py`)
`check_requested_time(slot, text)` → `inside_window` (06:30–08:30 / 14:30–18:30, inclusive) / `outside_window` (11 AM, 12 PM, full day, overlap) / `unclear`.
- inside → save `preferred_time`, use the safe phrase (§7)
- outside → never refuse; collect date, package, time, area → escalate `outside_window_time`

### 4.4 Logistics, delivery, quote
- `check_logistics(key, floor, stairs_wide)`: ice cream not ground → `ground_only`; others not ground and stairs not wide → `needs_owner`; else `ok`.
- `get_delivery_fee(text)`: normalise Arabic (ال, أ/إ/آ→ا, ة→ه, ى→ي, tatweel, diacritics) → match `delivery_zones.area_name` / aliases → `{governorate, area, fee}` or `unknown` (مزرعة/شاليه/مخيم/بر/unlisted → escalate).
- `build_quote(conversation)`: Shopify prices + delivery fee → exact bill text:
```
[اسم الباكج] [السعر] دك
توصيل [المنطقة] [سعر التوصيل] دك
[إضافة] [السعر] دك

الإجمالي: [المجموع] دك
مع ديمه الحساب: [قسط ديمه] دك
```
Numbers without trailing zeros. Omit the Deema line until `deema_formula` is set. Any unknown part → `needs_owner`.

### 4.5 Required fields (`bot.catalog.required_fields`)
All: customer_name, phone (from WhatsApp), date, slot, preferred_time (asked), area, block, street, house, floor, stairs_wide (if not ground), notes. These match the KNET page's customer fields.
Per package as in §3.3 (phrases, cakes, suppliers, trays, flavour split, drink swap). Gifts: sender_name, recipient_name, recipient_phone, gift_case 1/2/3.

### 4.6 Escalation reasons (enum)
`under_24h`, `period_full`, `outside_window_time`, `hostess_request`, `tawziat_request`, `add_to_existing_booking`, `unknown_area`, `stairs_check`, `complaint`, `delivery_issue`, `gift_order`, `other_policy`, `technical`, `booking_ready_for_payment`, `payment_proof_received`.
Haggling/discounts are **never** escalated.

---

## 5. Tools for Claude (`ai/tools.py`)

| Tool | Input | Output |
|---|---|---|
| `get_current_datetime` | – | Kuwait date, weekday, time |
| `get_package_info` | key | contents, live price, add-ons, rules, detail_media_id |
| `check_availability` | key, date, slot | status, alternatives |
| `check_requested_time` | slot, requested_time | inside/outside/unclear, window, approved_phrase |
| `check_logistics` | key, floor, stairs_wide | ok / ground_only / needs_owner |
| `get_delivery_fee` | area_text | {area, fee} or unknown |
| `save_booking_details` | fields | saved, rejected[{field,reason}], missing[] |
| `build_quote` | – | text, total, deema or needs_owner |
| `send_media` | media_id | queued (sent after the text) |
| `hold_slot` | – (uses draft; type soft) | hold_id, expires_at or slot_taken |
| `submit_for_payment` | payment_method (`link`/`deema`) | payment hold + owner alert (+ link if `bot_sends`) |
| `escalate_to_owner` | reason, summary, details | alert_id; mode → `waiting_owner` for blocking reasons |

Log every call in `bot.tool_logs`.

---

## 6. Orchestrator, guard, WhatsApp

**Orchestrator** (`ai/orchestrator.py`): load conversation → stop if mode is `human`/`waiting_owner` → system = cached prompt + cached examples + dynamic block (Kuwait now, booking_draft, stage, active hold) → last N messages → tool loop (max 8) → guard → draft (save for owner) or send → save. Retries with backoff. On a final failure send nothing and raise a `technical` alert. Keep all Anthropic-specific code in this file.

**Guard** (`ai/guard.py`): retry if the reply has a KWD amount not returned by a tool in this conversation; says متوفر/available without a matching `available` result this turn; contains `[SEND_MEDIA`, `(مرفق`, Python, "bot", "AI"; promises confirmation without a hold/payment; is over ~700 chars (except the bill). Second failure → `technical` escalation.

**WhatsApp** (`whatsapp/`): Meta verify GET; POST with `X-Hub-Signature-256` check; dedupe on `wa_message_id`; 200 fast; debounce 6s; voice → transcription (Arabic/Gulf); customer images (e.g. Deema notice) → save + `payment_proof_received` alert; 24-hour window check in `sender.py` (outside it, templates only: `payment_reminder`, `hold_expired`, `gift_recipient_intro`, `booking_confirmed`, **[TODO-CLIENT] wording**); cache uploaded media ids.

---

## 7. System prompt (`ai/prompt/lily_system.md`)
Source: client's original instructions + 3 knowledge docs in `docs/client/`. Sections: `<role> <language_and_tone> <hard_rules> <tool_rules> <workflow> <timing> <gifts> <escalation> <policies_and_phrases> <soft_skills>`.

- **Keep:** identity, Kuwaiti dialect + English switching, brevity, no repeated greetings, don't volunteer info, every approved phrase/template, the 8-step flow, drinks inquiry → both Naseem + Dafwa images, Tawziat only by name, supplier rules, soft skills, gift cases, general policies, haggling reply "نعتذر منكم والله، أسعارنا ثابتة 💜" with no escalation.
- **Remove:** all prices/fees, `[SEND_MEDIA…]`, "(مرفق صورة…)", Python/cropping, the old 6–8 / 2–6 windows.
- **Add:** "never state a price, fee, total, availability or time window unless a tool returned it"; "call check_availability before saying a slot is free; use get_current_datetime for relative dates"; "images only via send_media"; "after escalating, say the deferral phrase once and promise nothing".
- **Deferral phrases:** general "ثواني أختي/أخي أراجع المسؤول ونرجع نأكد لك خبر على طول 🙏"; timing/stand "حاضر، دقايق أتأكد لكم من توفر الستاند مع الإدارة وأردلكم خبر 💜"; English "Give me just a moment to double-check this with our team and get right back to you 🙏".
- **Timing:** morning delivered 6:30–8:30 AM, stays until 12 PM; evening delivered 2:30–6:30 PM, stays until 11 PM. "When will it arrive?" → give the window, ask their preferred time. Inside the window → never refuse; WhatsApp booking → save it; website booking → write it in Order Notes; always add (in Arabic): "We will inform the driver to prioritise your preferred time as much as possible depending on the delivery route and areas, within our standard delivery window." Outside the window → never refuse or argue; collect date, package, time, area; "checking stand availability with management"; escalate.
- **AI disclosure** (`ai_disclosure_policy`): don't volunteer it; if asked directly, don't deny it, offer the team, keep helping; never claim to be human.
- **`examples.md`:** 15–20 short Kuwaiti examples with tool calls (greeting, drinks, booked → alternatives, period full, under 24h, 7:30 AM, 11 AM, ice cream 2nd floor, farm, haggling, hostess, gift case 3, messy voice notes, full happy path to the bill).

---

## 8. Payment and conversion to a booking

Goal: a WhatsApp booking ends exactly like a website booking (a paid Shopify order → existing webhook → `bookings` row), so the admin panel, rejections and Shopify all stay consistent.

1. `submit_for_payment` → payment hold (120 min) → owner alert `booking_ready_for_payment` with the bill.
2. Link creation (`payments/knet.py`): call `POST https://api.lilyserve.com/api/payment/start` server-to-server with a cart shaped like the Shopify cart the KNET page sends:
   - package line: Shopify variant id, qty 1, properties `_bk_date`, `_bk_slot`, **`_bk_hold`** (hold id), `_bk_source = whatsapp`, phrases/choices as visible properties
   - add-on lines (their variants)
   - delivery-fee line (the 3/5/7/10 fee variant from `cart-v.js` `DELIVERY_VARIANTS`) + `Delivery Governorate` / `Delivery Area` attributes
   - customer: names, phone, area, block, street, house, notes (+ preferred time)
   **[NEEDS FASTAPI REPO]** Confirm that FastAPI creates the Shopify order with these line-item properties after KNET success, and add an API-key header for server calls. Until confirmed, `payment_link_mode = owner_sends` and the owner pastes a link.
3. `payment_link_mode`: `owner_sends` → the owner taps "Send payment link" in the AI Inbox (the bot generates it and sends it); `bot_sends` → sent automatically after the bill is accepted.
4. **Edit `shopify-order-webhook.ts`** (and its `.md` copy): read `_bk_hold` → set `bookings.hold_id`, `source='whatsapp'`; read the preferred time from properties or notes into `preferred_time`. The trigger then excludes that hold from the checks and marks it converted.
5. On conversion, the bot (polling `booking_holds.status='converted'` every minute, or a Postgres `NOTIFY`) sends the confirmation and sets stage `confirmed`.
6. Deema: customer sends the notice → `payment_proof_received` alert → owner confirms in the AI Inbox → owner completes the order in Shopify (manual for now) → the same webhook path. **[TODO-CLIENT]** confirm the Deema process.
7. If payment arrives after the hold expired and the slot was taken, the existing `booking_rejections` + refund flow handles it. Also alert the owner.

---

## 9. Owner side

**lily-bot API** (`owner/routes.py`), protected by an internal key, only called through Node:
alerts list, conversation view (messages, draft, hold, tool log), approve/reject alert (approve `period_full` → override hold, back to bot with a note), takeover/handback, send manual message, send payment link, confirm Deema, approve draft, 👍/👎 feedback.

**Node (`server.js`)**: add `app.all('/api/bot/*', requireAuth, proxy)` → forwards to `BOT_API_URL` with header `X-Internal-Key: BOT_INTERNAL_KEY`. Two new env vars on Render.

**`admin-panel.html`**: new **AI Inbox** page in the same style (open alerts, chat view, action buttons, draft approval); a WhatsApp badge on bookings with `source='whatsapp'`; active holds shown on the dashboard.

**Owner WhatsApp alert** (to `OWNER_WHATSAPP_NUMBER`):
`🔔 حجز جاهز – ستاند دفوة – الخميس 10/12 مساء – سلوى (+965…) – بانتظار رابط الدفع`

---

## 10. Deployment (lily-bot on a VPS)
- Docker (or systemd) + Nginx + Let's Encrypt on a subdomain, e.g. `bot.lilyserve.com`. Meta requires HTTPS.
- DB: Supabase **pooler** connection string (session mode) with SSL, using a dedicated Postgres role with only the needed grants on `public` and `bot`. Don't use the anon key.
- Env: `DATABASE_URL`, `ANTHROPIC_API_KEY`, `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, `OWNER_WHATSAPP_NUMBER`, `SHOPIFY_STORE_DOMAIN`, `SHOPIFY_ADMIN_API_TOKEN`, `PAYMENT_API_URL`, `PAYMENT_API_KEY`, `BOT_INTERNAL_KEY`, `TRANSCRIPTION_API_KEY`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` (storage only).
- Health endpoint, structured logs, Sentry, daily usage/cost summary from `bot.tool_logs`.

---

## 11. Tests
- **SQL** (local Postgres with all migrations): every `slot_status` branch; a Naseem hold blocks Dafwa; hold + booking = full; expired hold frees the slot; a converting booking ignores its own hold; override allows a 3rd; two concurrent `create_booking_hold` → one wins; existing trigger exception messages unchanged; `booking_slots` includes holds.
- **Python rules:** windows (06:29, 06:30, 08:30, 08:31, 11:00, 14:30, 18:30, 18:31, "full day"), logistics, area normalisation (السالمية/سالمية/Salmiya; مزرعة → unknown), quote formatting, required fields, hold timers.
- **Webhook:** `_bk_hold` → `hold_id` + converted.
- **Conversations:** YAML scenarios run through the real orchestrator against a test DB with WhatsApp mocked; start with the examples, target 50+.
- **Guard:** bad replies are caught.

---

## 12. Phases (stop after each)

| # | Scope | Done when |
|---|---|---|
| 0 | Read both repos; report the product id mapping, Shopify variant ids/prices, the delivery_zones vs cart-v.js diff, and questions | I approve |
| 1 | SQL migration in `lily-service-project` (holds, `slot_status`, trigger, view, functions) + SQL tests | Tests green; I run it on Supabase |
| 2 | `lily-bot` skeleton, `bot` schema + seeds, catalog/prices from Shopify, availability/holds/timing/logistics/delivery/quote + tests | `pytest tests/rules` green |
| 3 | WhatsApp webhook, ingest, debounce, voice, sender, templates | Echo bot works on a test number |
| 4 | Prompt + examples, tools, orchestrator, guard, draft mode | Example scenarios pass on a test number |
| 5 | Owner API + Node proxy + AI Inbox page + owner alerts | Escalate → approve → continue works |
| 6 | Payment link + webhook `_bk_hold` + confirmation | WhatsApp booking becomes a real paid booking |
| 7 | 50+ conversation tests, usage report | Pass rate reported |
| 8 | VPS deploy, Meta templates, draft mode 1–2 weeks, then auto | I approve |

---

## 13. Open items (config/TODO, never guess)
1. FastAPI payment repo: server-to-server call, order creation, `_bk_hold` pass-through
2. Who sends the payment link (`payment_link_mode`)
3. Deema formula and confirmation process
4. AI-disclosure answer
5. Owner alert number
6. Missing `vendors_overview` image; phrase crops for ice cream and Dafwa
7. Add-ons without Shopify variants (if any)
8. WhatsApp template wording
9. `PROJECT.md` still says "3 morning / 3 evening" in places; the trigger enforces 2. Update the doc.
13. Supabase legacy API keys (`service_role` JWT) retire in early 2027. `server.js` sends `SUPABASE_SERVICE_ROLE_KEY` as a Bearer token to edge functions, so moving the existing project to `sb_secret_...` keys is a separate task. Staging uses the legacy key to match live.
14. ~~Real `products` rows~~ Done 2026-12-06 from the live export. Seven packages map to real ids. One to confirm: `stand_tawziat` → `product-8811195007173` "توزيعات الـورد" (the catalog calls it "ستاند توزيعات").
15. Live `delivery_zones` holds every area 8 times: 1,048 rows for 131 areas. The copies are identical and were created on 8 dates, so `supabase-schema.sql` was probably run repeatedly. The bot collapses identical copies. Cleaning live is a CLIENT DECISION; we never change live.
16. `shopify-order-webhook.md` in the existing repo was older than the `.ts`: it lacked the add-on skip and the duplicate-delivery re-check. Both now carry the same code. CHECK with the client which one is deployed on live.
17. `server.js` defaults `SHOPIFY_ORDER_WEBHOOK_URL` / `SHOPIFY_PRODUCTS_WEBHOOK_URL` to the LIVE project. Any non-live run must set both. `scripts/staging/run_local.sh` does.
18. (Only if the bot ever creates links; not planned, the owner sends them.) `_bk_*` properties for the package line:
    - `_bk_date`, `_bk_slot`
    - `_bk_hold` (hold uuid)
    - `_bk_source=whatsapp`: the only thing that sets the WhatsApp label
    - `_bk_time` (preferred time)

(See section 14 for the current phase order.)

---


## 14. v4: Direct Supabase access, escalation modes, gifts, phase order (OVERRIDES everything above where they conflict)

v4 replaces the v3 "Node `/api/bot/*` API + separate bot Postgres" design. Where §1–§13 conflict with this section, **this section wins**.

### 14.1 Architecture (option B)
- `lily-bot` connects **directly to Supabase Postgres** as a restricted database user **`lily_bot`** (Supabase pooler, **session mode**, SSL). There are **no** Node `/api/bot/*` booking routes.
- The bot's own tables live in schema **`bot`** in Supabase. There is **no** separate bot Postgres in production.
- Node keeps only one bot-related job: the **AI Inbox proxy** (`app.all('/api/bot/*', requireAuth, proxy)` → lily-bot `/owner/*` with `X-Internal-Key`), as in §9.
- Prices still come from the Shopify Admin API (read-only). The KNET link still comes from FastAPI `/api/payment/start`.

### 14.2 Permissions of `lily_bot`
| Object | Access |
|---|---|
| schema `bot` (all tables) | SELECT, INSERT, UPDATE, DELETE (runtime). DDL is done by a separate migration user (`MIGRATION_DATABASE_URL`), never by `lily_bot`. |
| `public.products`, `public.delivery_zones`, `public.blocked_slots`, `public.booking_slots` (view) | SELECT only. Where RLS is on, add `FOR SELECT TO lily_bot` policies. |
| `public.slot_status()`, `public.create_booking_hold()`, `public.upgrade_booking_hold()`, `public.release_booking_hold()`, `public.get_booking_hold()` | EXECUTE. All five are `SECURITY DEFINER`, `SET search_path = public, pg_temp`; EXECUTE revoked from `PUBLIC`, `anon`, `authenticated`; granted to `lily_bot` and `service_role`. |
| `public.bookings`, `public.booking_rejections`, `public.booking_holds` (table) | **No access.** Holds are only touched through the functions. |

`lily_bot` is `NOLOGIN` except through the pooler, has no `BYPASSRLS`, no `CREATE` on `public`.
CHECK during Phase 6: if `booking_slots` is a `security_invoker` view it would need `bookings` access; it must stay a normal (owner-rights) view.

### 14.3 SQL functions and NOTIFY (added to the §3.1 migration)
- `slot_status(...)`: as in §3.1.
- `create_booking_hold(p_product, p_date, p_slot, p_conversation uuid, p_phone text, p_type text, p_minutes int, p_override boolean default false, p_idempotency_key text default null) returns jsonb` → `{status: 'held' | <slot_status>, hold_id, expires_at}`. If an active hold with the same `idempotency_key` exists, return it instead of creating a new one (adds `booking_holds.idempotency_key text unique`).
- `release_booking_hold(p_hold uuid, p_status text) returns jsonb` → `{status}`; only `released` / `expired`; no-op on a hold that is already converted.
- `get_booking_hold(p_hold uuid) returns jsonb` → `{hold_id, status, expires_at, converted_booking_id}`. Never returns booking or customer data.
- Trigger on `booking_holds` AFTER UPDATE: when `status` becomes `converted` → `pg_notify('hold_converted', json_build_object('hold_id', id, 'booking_id', converted_booking_id)::text)`.
- `upgrade_booking_hold(p_hold uuid, p_type text, p_minutes int) returns jsonb` → `{status: 'held' | 'not_active', hold_id, expires_at}`. In **one transaction** under the same advisory lock: checks the hold is active, changes `hold_type` and sets `expires_at = now() + p_minutes`. The slot is never free in between. Same grants as the other hold functions.

**As built (Phase 2)** — `sql/supabase/supabase-migration-2026-12-whatsapp-holds.sql`:
- `slot_status(p_product, p_date, p_slot, p_exclude_hold, p_allow_over_capacity, p_check_active DEFAULT TRUE, p_exclude_booking DEFAULT NULL)`. The two extra parameters: the trigger passes `p_check_active = FALSE` (website keeps today's behaviour for inactive products; the bot treats inactive products as `not_bookable`), and `p_exclude_booking` for UPDATE (a moved booking does not count against itself).
- The trigger only honours `bookings.hold_id` when the hold matches the booking's product, date and slot and is `active` or `expired`; otherwise `hold_id` is cleared and the order is checked like any website order (a guessed or reused hold id gives no bypass). An `expired` hold still converts if the slot is free (late payment).
- `create_booking_hold` with an `idempotency_key` that belongs to an ended hold returns `{status: 'idempotency_key_used'}`.
- `get_booking_hold` reports an active hold past its expiry as `expired`.

### 14.4 Bot data access (`app/repositories/`)
- **`BookingRepository`** (interface) with methods: `get_products()`, `get_delivery_zones()`, `slot_status(product_id, date, slot)`, `check_availability(product_id, date, slot)` (status + alternatives, built from `slot_status` calls), `create_hold(...)`, `release_hold(hold_id, status)`, `get_hold(hold_id)`, `upgrade_hold(hold_id, hold_type, minutes)` (calls `upgrade_booking_hold`).
  - `PostgresBookingRepository`: SQLAlchemy 2 async, calls the SQL functions / reads the allowed tables.
  - `FakeBookingRepository`: in-memory, reproduces the `slot_status` rules (24h, blocks, same/linked product, capacity 2, holds) for tests and `USE_FAKE_CLIENTS=true`.
- **`HoldConversionListener`**: dedicated asyncpg connection that runs `LISTEN hold_converted` (needs a session-mode or direct connection, not the transaction pooler); reconnects with backoff. **Backup:** every 2 min, `get_booking_hold()` for each active payment hold in `bot.bot_holds`.
- `bot.bot_holds` stays (local record of holds the bot created + `idempotency_key`).
- `delivery_zones_cache` is **removed**: read `public.delivery_zones` directly, cached in memory for 1 hour. `bot.area_aliases.delivery_zone_id` and `bot.catalog.product_id` reference the `public` tables.
- `/internal/hold-converted` endpoint is **removed** (NOTIFY replaces it).

**As built (Phase 3)** — `app/whatsapp/`:
- Webhook answers 200 right after the signature check; processing runs in the background. Batches for another `phone_number_id` are ignored. Without `WHATSAPP_APP_SECRET` the webhook only works when `APP_ENV=dev`.
- Dedupe on `wa_message_id` (unique column). Messages are marked read. Delivery statuses only move forward (`failed` always wins).
- Debounce 6 s (from `bot.settings`), capped at 5× so a constant stream is still answered; one turn at a time per conversation. After a restart, conversations with an unanswered customer message from the last 15 min get a turn.
- Voice notes and customer images/documents are saved under `MEDIA_DIR/inbound/<conversation>/`. A failed transcription still starts a turn (the AI asks the customer to type).
- A customer image/document creates a `payment_proof_received` alert **only while the conversation stage is `awaiting_payment`**; other images go to the AI turn as "[image]" (an inspiration photo is not a payment proof).
- Sender: free text/images only within 24 h of the customer's last message, otherwise a template. Drafts are stored (`is_draft`) and not sent until the owner approves (`send_draft`).
- Templates: `payment_reminder`, `hold_expired`, `gift_recipient_intro` (client's own wording), `booking_confirmed`, plus **`owner_alert`** (the owner's number is usually outside the 24 h window). All wording **[TODO-CLIENT: approve, then submit to Meta]**.
- Transcription: one client for any OpenAI-compatible `/audio/transcriptions` API (OpenAI, Groq…), set by `TRANSCRIPTION_API_URL` / `TRANSCRIPTION_MODEL`.
- `TURN_HANDLER`: `echo` (Phase 3 test bot), `none`, `ai` (Phase 4).

**As built (Phase 4)** — `app/ai/`:
- Model: `model_main` from `bot.settings` (`claude-sonnet-5-5`), effort `model_effort` (`low`, re-check in Phase 8), adaptive thinking (the model default), official `anthropic` SDK (retries with backoff), server-side refusal fallback (`fallbacks: "default"`). A refusal or API failure after retries → nothing is sent, `technical` alert.
- Prompt caching: system = `lily_system.md` + `examples.md` (one cache breakpoint) + automatic caching of the history. The per-turn context (Kuwait now, draft, missing fields, stage, mode, hold, open owner requests, owner notes) is a **mid-conversation system message** after the last customer message, so the cached prefix stays valid.
- The tool list never changes. While `waiting_owner`, the 4 disabled tools answer `not_available_while_waiting_for_owner`.
- Escalation details: `check_requested_time` outside the window returns `escalate_after_collecting` (collect date, package, time, area first); `check_availability` `period_full` returns `escalate_if_customer_insists` (alternatives first). Any other tool `escalate` the model does not raise itself in that turn is raised by the orchestrator (safety net). Same open reason twice → one alert.
- Guard: one retry with the reasons (the rejected reply is dropped from the history); a second failure → `technical` alert and the general deferral phrase (nothing at all if the conversation was already waiting).
- Images queued by `send_media` go out right after the text. `bot_mode = draft` (default) stores text and images as drafts; drafts count as "said" in the next turn's history.
- Reply language: Arabic whenever the customer writes Arabic (English product names are common), English for Latin-only text.
- `submit_for_payment` rebuilds the bill: if a price changed since the customer saw it, it returns `bill_changed` (show the new bill first). `payment_link_mode = bot_sends` needs Phase 7; until then the owner sends the link.
- Customer images reach the model as "[image]" (no vision yet).
- Local chat: `python -m app.cli chat` (real model, fake data). Real-model scenarios: `tests/llm` (`make test-llm`).

**As built (Phase 5)** — `app/owner/`, `app/jobs/`:
- Owner API `/owner/*` (list in README), `X-Internal-Key` checked with a constant-time compare; without `BOT_INTERNAL_KEY` only `APP_ENV=dev` is allowed. `X-Owner-Name` is stored as `resolved_by` / feedback `created_by`.
- Approve/reject of a blocking alert: alert closed with the note → mode `bot` only when no other blocking alert is open (human mode is never changed) → a background "team update" turn: the bot writes the next message with the owner's answer (draft or sent per `bot_mode`). `resolve` closes without a bot message.
- `period_full` approve → soft hold with `p_override = true`. `under_24h` approve → the bot collects details and shows the bill but never holds or submits (the DB refuses holds under 24 h; see open item 11). The same reason for the same package/date/slot, once approved, is not escalated again (`already_approved` + the owner's note).
- `gift_order` approve → recipient conversation (`role = gift_recipient`, linked both ways, draft with `gift_from`) + `gift_recipient_intro` template; the recipient's turns get a gift context (collect only what the case needs, never prices/payment, then escalate `gift_order` "تفاصيل المستلمة"). Case 3: the sender gets no bill until the team confirms.
- Payment link: the owner pastes the KNET link (`payment_link_mode = owner_sends`); refused without an active payment hold; closes the `booking_ready_for_payment` alert. Deema: the owner confirms the notice → alert closed, customer told; the booking itself comes from the Shopify order (same webhook path).
- Jobs in the app process (`RUN_JOBS`): owner WhatsApp alerts (template `owner_alert`, one-line summary; no number → Inbox only) every 30 s; 15-min rule; payment reminder when 30 min are left; expiry → `release_booking_hold(…,'expired')`, customer told, stage `hold_expired`; a hold that is converted but past expiry is confirmed, not expired. Nudge: a soft hold on the same package (or linked stand, or any package for a full period) gets one nudge when another customer is told the slot is taken.
- `HoldConversionListener` (asyncpg, `LISTEN hold_converted`, reconnects with backoff) + backup poll every 2 min → hold `converted`, stage `confirmed`, payment alerts closed, confirmation message (template `booking_confirmed` outside the window). Idempotent.
- Draft mode: every automatic customer message (reminders, still checking, expiry, confirmation) is a draft; outside the 24 h window drafts cannot be sent (the owner gets a 409).
- `check_availability` on the customer's own held slot returns `held_for_you`.
- The owner's own WhatsApp number never gets a bot turn (messages are stored).
- Migration 0003: `messages.author` (bot / owner / system), `owner_alerts.owner_notified_at`, drafts index.

### 14.5 Media (overrides §3.3 storage)
Images live on the VPS in a local `media/` folder (Docker volume), listed in `bot.media` by file name. The bot uploads them to WhatsApp itself and caches `wa_media_id` (re-upload when older than Meta's expiry). **No Supabase Storage and no service-role key anywhere in the bot.**

### 14.6 Other clients (`app/clients/`, unchanged from v3)
Each has a **real** (httpx, 5–10 s timeouts, 2 retries, logging) and a **fake** implementation: `ShopifyClient` (read-only, variant prices cached 10 min), `PaymentClient` (FastAPI, `X-Api-Key`), `WhatsAppClient` (text, image + cached media id, template, download media), `Transcriber` (interface + one provider). The LLM is used only in `ai/orchestrator.py`.

### 14.7 Escalation modes (overrides §4.6 usage, §5 `escalate_to_owner`, §6 handoff gate)
`bot.conversations.mode`: `bot` | `waiting_owner` | `human`.

| Type | Reasons | Effect |
|---|---|---|
| **Blocking** | `under_24h`, `period_full`, `outside_window_time`, `hostess_request`, `tawziat_request`, `add_to_existing_booking`, `unknown_area`, `stairs_check`, `complaint`, `delivery_issue`, `gift_order`, `other_policy`, `technical` | mode → `waiting_owner`. Bot says the deferral phrase **once**, then keeps answering **general questions only** (package contents, policies, delivery windows, images) and promises nothing. Disabled tools while waiting: `check_availability`, `hold_slot`, `build_quote`, `submit_for_payment`. Still allowed: `get_current_datetime`, `get_package_info`, `send_media`, `save_booking_details`, `escalate_to_owner` (for a different new reason). |
| **Non-blocking** | `booking_ready_for_payment`, `payment_proof_received` | mode stays `bot`; bot keeps chatting normally. |

- Owner resolves an alert (approve / reject + note) → mode back to `bot`; the owner's note goes into the dynamic prompt block for the next turn.
- **15-minute rule** (setting `owner_alert_reminder_minutes = 15`): an alert with no owner action after 15 min → remind the owner (WhatsApp + Inbox), and send the customer **one** polite "still checking" message (inside the 24h window only). Wording **[TODO-CLIENT: approve]**: AR "لا زلنا نتأكد لكم مع المسؤول، دقايق ونرجع لكم خبر 🙏" / EN "We're still checking this with our team, we'll get back to you shortly 🙏".
- **Full silence only when `mode = human`** (owner took over). Customer messages are still stored; no bot replies and no automatic customer messages until handback.

### 14.8 Gift orders (overrides the gift parts of §4.5 and §7)
1. The bot collects the gift details: sender_name, recipient_name, recipient_phone, gift_case (1/2/3), package, and whatever that case needs from the sender.
2. It escalates `gift_order` (blocking) **before any contact with the recipient**.
3. Only after the owner approves in the AI Inbox does the bot message the recipient, **always with the approved WhatsApp template `gift_recipient_intro`** (params: sender name, package name). Never free text as a first contact.
4. The recipient gets their own conversation, linked to the sender's (`bot.conversations.linked_conversation_id`, `role = customer | gift_recipient`).
5. Payment: cases 1 and 2 → payment flow with the sender after approval; case 3 → only after the recipient confirms date/options.

### 14.9 Environment variables (`.env.example`)
`APP_ENV`, `LOG_LEVEL`, `USE_FAKE_CLIENTS`, `DATABASE_URL` (runtime: Supabase **session-pooler** URL for user `lily_bot`; local docker Postgres in dev), `MIGRATION_DATABASE_URL` (Alembic, owner of schema `bot`), `LISTEN_DATABASE_URL` (session/direct connection for LISTEN; defaults to `DATABASE_URL`), `ANTHROPIC_API_KEY`, `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, `OWNER_WHATSAPP_NUMBER`, `SHOPIFY_STORE_DOMAIN`, `SHOPIFY_ADMIN_API_TOKEN`, `PAYMENT_API_URL`, `PAYMENT_API_KEY`, `BOT_INTERNAL_KEY`, `TRANSCRIPTION_API_KEY`, `MEDIA_DIR` (default `./media`), `SENTRY_DSN`.
Removed: `BOOKING_API_URL`, `BOOKING_API_KEY`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`.

### 14.10 Local development and tests
- `docker-compose.yml`: `app` + `db` (Postgres 15).
- Reference copy of the existing system: `docs/reference/lily-service-project/` (**read-only, never modified**, git-ignored).
- `db/local/` init: Supabase stubs (roles `anon`, `authenticated`, `service_role`, `auth` schema/functions the files use, extensions) → the reference files **in this order**: `supabase-schema.sql`, the 2026-10 migration, 2026-10 part A2, part A3, `supabase-migration-2026-11-blocks-capacity.sql` (read from the reference folder, mounted read-only) → `lily_bot` + migration user and grants (as in 14.2). From Phase 2: the new migration (§3.1 + §14.3).
- Tests use `FakeBookingRepository` by default; DB tests (marked `db`) run against the local Postgres.

### 14.11 Inbound endpoints on the bot
`GET/POST /webhook/whatsapp` (Meta), `/owner/*` (AI Inbox API, `X-Internal-Key`, via the Node proxy), `GET /health`.

### 14.12 New open items (add to §13)
1. The real `products.id` values for the catalog seed (placeholders with **[TODO]** until then; Dafwa/Naseem Shopify ids taken from the reference schema).
2. **24h rule vs payment holds [CLIENT DECISION]:** a payment hold created 24–26 h before the slot can expire into the 24h window; the order then fails the trigger's 24h check and goes to `booking_rejections` (refund). Options: (a) the bot refuses payment holds when slot start < now + 24h + payment_hold_minutes and escalates `under_24h`; (b) the trigger lets a booking that converts an active hold skip the 24h check. Default until decided: (a).
3. Wording of the "inside the window" phrase (`app/booking/timing.py`) **[TODO-CLIENT: approve]**.
4. Shopify Admin API version (`SHOPIFY_API_VERSION`, default 2026-10): confirm on the first real call.
5. Transcription provider + model **[CLIENT DECISION]** (voice notes are sent to that provider).
6. WhatsApp Graph API version (`WHATSAPP_API_VERSION`, default v24.0): confirm on the first real call.
7. Template wording (5 templates) **[TODO-CLIENT: approve]**, then submit to Meta for approval.
8. Approval of the "still checking" wording (14.7).
9. Wording of the `submit_for_payment` replies (`app/ai/tools.py` `PAYMENT_SAY`) **[TODO-CLIENT: approve]**.
10. AI disclosure answer (`ai_disclosure_policy`): current default "أنا المساعدة الرقمية لليلي سيرفس 💜 …" (offer the team, keep helping) **[CLIENT DECISION]**.
11. **Under-24h bookings after the owner approves [CLIENT DECISION]:** the trigger rejects every booking under 24 h, so neither the bot nor a Shopify order can create one. How does the owner book these today (admin panel insert, a trigger exception)? Until decided, the bot collects the details and the bill and the team finishes the booking by hand.
12. Wording of the Phase 5 messages (`app/owner/texts.py`: still checking, payment reminder, hold expired, nudge, booking confirmed, payment link, Deema received) **[TODO-CLIENT: approve]**.

### 14.13 New phase order

| # | Scope | Needs credentials? |
|---|---|---|
| **1** | `lily-bot` skeleton (this folder, git init + `.gitignore`): FastAPI app, config, `.env.example`, Docker + docker-compose (app + local Postgres built from the reference schema + `lily_bot` role, `media/` volume), Alembic for schema `bot`, bot tables, seed catalog/settings/media list, `BookingRepository` interface + fake (+ Postgres skeleton), fake clients, health endpoint, pytest + lint, README | No |
| **2** | SQL migration (§3.1 + §14.3) written and tested on local Postgres; `PostgresBookingRepository`; services: availability, holds, timing, logistics, delivery-fee matching, quote, required fields; tests with fakes and the local DB | No |
| **3** | WhatsApp: webhook, signature check, dedupe, debounce, sender, media, templates, transcription; tested with recorded Meta payloads | No (real test later) |
| **4** | AI: cleaned prompt + examples, tools, orchestrator, guard, escalation modes, draft mode; local CLI chat (`python -m app.cli chat`) | Anthropic key only |
| **5** | Owner API (AI Inbox), owner alerts + 15-min reminders, gift approval flow, hold reminder/expiry jobs, NOTIFY listener + backup poll | No |
| **6** | Existing system: apply the migration on staging Supabase, create `lily_bot`, order webhook `_bk_hold`, Node Inbox proxy, AI Inbox page | Staging Supabase |
| **7** | Payment: real PaymentClient + FastAPI changes | FastAPI repo + key |
| **8** | Conversation test suite (50+), usage report | Anthropic key |
| **9** | VPS deploy (Nginx, HTTPS, systemd/Docker), Meta setup, draft mode 1–2 weeks, then auto | All |

At the start of each phase, list the credentials or information that phase needs, and wait for me if any are missing.

**Decision (2026-12-08): Option B.** The AI Inbox is served by the bot at `/inbox` (`app/inbox/`), with its own login. `server.js` and `admin-panel.html` on Render stay **unchanged**; the integration/ patch for them is no longer needed.
- **What live still needs:** the Supabase holds migration and the order-webhook edit.
- **Built:**
  - Shared owner API (`app/owner/routes.py`: `api` served at `/owner` with the key and at `/inbox/api` with the session).
  - `GET /stats`, `GET/POST /settings` (allow-list: `bot_mode`; refreshes the knowledge cache at once), `GET /messages/{id}/file` (inbound folder only).
  - Store additions: `get_many`, `model_usage`, `status_counts`.
  - Parallel reads.
- **Server:**
  - `INBOX_USERS` holds an `owner` user; the password is in the local `.env` as `INBOX_OWNER_PASSWORD`.
  - Page speed is about 2–5 s against staging (Seoul, 243 ms per round trip) and is expected to be well under 1 s against live (Frankfurt, 23 ms).

**Client answers (2026-12-08).**
- **Alerts:** go to the owner's personal number, +965 66010191 (`OWNER_WHATSAPP_NUMBER`).
- **Payment hold:** 2 hours (`payment_hold_minutes` = 120). Unpaid holds are released.
- **Deema:** 4 instalments, with no formula on the client's side.
  - `deema_formula = {"installments": 4}`, so the bill shows "مع ديمه الحساب: total/4 دك".
  - When the customer chooses Deema, the owner is alerted ("بانتظار رابط ديمه (4 دفعات)") and sends a Deema payment link from the Inbox. The customer is told the Deema link is coming.
  - While Deema is paused, the instalment line is removed from the bill.
- **"Is this a bot?":** the fixed approved phrase is "أنا المساعد الذكي لخدمة عملاء ليلي سيرفس 💜 موجود عشان أساعدكم، وإذا تحتاجون أي مساعدة إضافية أقدر أحولكم للفريق ✨" (English equivalent included).
- **Delivery rules:** website-aligned and already as built.
  - Windows 06:30–08:30 and 14:30–18:30.
  - Inside a window: never refuse, save `preferred_time`, use the approved phrase.
  - Outside a window: collect date, package, time and area, say "checking stand availability with management", and escalate.
- **Still from the client:** a few real chat examples (tone); the 19 + 1 images.
- **Tests:** 66/66 real-model scenarios, $0.68 per full run.

**As built: temporary owner rules (2026-12-07).** These are urgent, time-limited changes that never edit the core rules. Code: `app/owner/rules.py`, `app/owner/commands.py`; table `bot.owner_rules` (migration 0004).
- **Switches, enforced in code:**
  - `pause_bot`: no AI replies, and every chat waits for the owner. Fixed system messages, such as the paid confirmation, still go out.
  - `pause_deema`: `submit_for_payment` returns `deema_unavailable`.
  - `pause_package`: the package is "unavailable" in `check_availability`, `hold_slot` and `submit_for_payment`, and is removed from alternatives.
  - `close_dates`: "unavailable" for every package, with no alternatives. This is reported only through `check_availability`, like a blocked day, so the model never guesses nearby dates.
- **Notes:** free text, with an optional end time.
- **The model is told:**
  - Active Deema and package pauses, and notes, go in a `<temporary_owner_rules>` block in the turn context.
  - The system prompt's `<temporary_rules>` section says to follow them strictly. They never override `hard_rules`; on a conflict the model follows the hard rule and escalates `other_policy`.
- **Owner access:**
  - API: `GET/POST /owner/rules` and `POST /owner/rules/{id}/cancel`.
  - AI Inbox: a "Temporary rules" box.
  - The owner's WhatsApp: `#help`, `#rules`, `#pause|#resume deema|bot|<package>`, `#close d/m [d/m]`, `#open d/m`, `#note [2h|until 18:00] text`, `#cancel n`, plus Arabic keywords.
- **Guard fixes found while testing:**
  - "ما هو متوفر" is now a negation.
  - "if … available" is a condition, not a claim.
  - Arabic punctuation (، ؟ ؛) no longer hides a claim or a forbidden word.
- **Tests:**
  - 14 unit, API and command tests, plus a Postgres store test.
  - 6 real-model scenarios: Deema paused (twice), package paused, closed dates, a note followed, and a note that cannot break a core rule.
  - Full run 65/65.

**As built (Phase 8).**
- **Scenarios:** `tests/llm/test_scenarios.py` has 59 real-model scenarios (enquiries, policies, timing, availability, logistics, owner cases, gifts, messy input, bill and payment).
- **Cost meter:** `tests/llm/conftest.py` records every API call and writes `reports/llm/<time>.md|json`. Costs are exact, from the API usage via `app/ai/cost.py`.
- **Webhook checks:** `scripts/staging/webhook_check.py` runs 9 repeatable checks against the deployed staging function.
- **First run (2026-12-06), Sonnet 5.5 at effort low:**
  - 58/59 passed. The one failure was an over-strict test (contents answered from the instructions, correctly). After fixing it: 59/59.
  - $0.60 for 72 customer messages (164 API calls): $0.0083 per message on average, 4.5 s average reply, 8.5 s slowest.
- **Cache cost:**
  - Warm cache: about $0.008 per message.
  - A message with a cold cache (first message, or more than 5 minutes after the last call) also writes the about 13k-token prefix: about $0.035.
- **Effort stays `low`:** no failure came from too little reasoning.

**Decision (2026-12-06): payment follows the client's original instructions.** The owner reviews the booking and sends the payment link (original escalation rule 8). The bot never creates links: `payment_link_mode = owner_sends`, with no change to the FastAPI payment server.
- **The problem:** a link the owner makes by hand carries no `_bk_hold`.
- **The fix:** when a paid order has no `_bk_hold`, `shopify-order-webhook.ts` looks for an active or expired **payment** hold with the same product, date and slot and the same phone (last 8 digits). It uses that hold only on a single exact match, and the order is labelled WhatsApp.
- **Any other case** is checked like a website order: a held slot is rejected and goes to the refund list, as today.
- **Verified on staging** (deployed function):
  - Another phone → rejected.
  - The customer's phone, typed as 8 digits → linked → the bot confirms.
- **Client instruction:** when making the link, enter the customer's WhatsApp number as the phone.

**As built (Phase 6, part 2, existing system).** The work copy is `integration/lily-service-project`, on branch `whatsapp-bot`, with no remote. `integration/lily-service-project-whatsapp-bot.patch` holds the same changes as one patch.
- **`shopify-order-webhook.ts` / `.md`:**
  - `_bk_hold` (UUID-checked) → `hold_id`.
  - `_bk_source=whatsapp` → `source`.
  - `_bk_time` / "Preferred Time" → `preferred_time`.
  - Website orders are unchanged.
- **`server.js`:** `app.all('/api/bot/*', requireAuth, …)` → `BOT_API_URL/owner/*` with `X-Internal-Key`.
  - GET and POST only; the path is allow-listed; 20 s timeout.
  - Unset env gives 503 "not configured".
- **`admin-panel.html`:**
  - AI Inbox page: alerts with approve / reject / resolve, the conversation list, a chat view, drafts (send / edit / discard), take over / hand back, owner messages, payment link, Deema confirm, and 👍/👎 feedback.
  - A nav badge counts open alerts and refreshes every 30 s.
  - The dashboard gets a "WhatsApp holds" card.
  - Bookings get a WhatsApp badge showing the preferred time.
  - Every bot value is escaped.
- **Bot additions:**
  - `GET /owner/holds`.
  - `FAKE_EXTERNAL_CLIENTS`: real DB with every outside service faked, for staging; refused in prod.
  - The delivery-zones query collapses identical duplicate rows.
- **Verified on staging, with the webhook running locally under Deno:**
  - A signed paid WhatsApp order → booking with `source='whatsapp'`, `hold_id` and `preferred_time` → hold converted → NOTIFY → the bot confirms (stage confirmed, payment alert resolved, confirmation draft).
  - A website order is unchanged.
  - A forged, garbage or repeated hold id gives no bypass and no WhatsApp label.
  - A duplicate delivery → `already-booked`. A bad HMAC → 401.
  - The proxy rejects requests without a login, a fake token, a bad path and DELETE.
  - Every owner action works through the proxy.
  - Headless-Chrome screenshots show no new browser errors.
- **Deployed to staging** (2026-12-06), staging only. A signed paid order through the deployed function gave the same result: the booking is linked to the hold, the bot confirms, and the payment alert is resolved. `scripts/staging/run_local.sh` with `ORDER_WEBHOOK=deployed` uses it.

**As built (Phase 6, part 1, database).** The rule is staging only: live (ref `adcjzrstjrdxzfobcfbl`) is never touched, and `scripts/staging/build.sh` refuses the live ref.
- `scripts/staging/build.sh` builds staging in this order:
  1. The reference schema, applied once.
  2. Placeholder products, until the live CSV is loaded.
  3. `sql/supabase/supabase-lily-bot-roles.sql`, which creates `lily_bot` and `lily_bot_migrator`. Their passwords come in as psql variables and are kept in `.env` as `STAGING_*_PASSWORD`.
  4. The holds migration, run twice to prove it is idempotent.
  5. Alembic, as the migrator.
  6. The seed.
- Through the pooler, the users log in as `lily_bot.<ref>` and `lily_bot_migrator.<ref>`.
- Verified on staging:
  - `booking_slots` is a normal view, not `security_invoker`.
  - `lily_bot` is denied on `bookings`, `booking_rejections`, `booking_holds`, writes to `public`, and DDL.
  - `anon` and `authenticated` cannot execute the hold functions or read `booking_holds`.
  - All 48 `tests/db` tests pass on staging, LISTEN through the session pooler included.

Start with **Phase 1**.

### 14.14 Business detail kept from the original instructions
Extra cups differ per package (not a conflict): **Naseem +10 / +20 only; Dafwa +10 / +20 / +30.** `bot.catalog_addons.applies_to` must reflect this.
