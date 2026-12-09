# lily-bot

WhatsApp AI customer-service agent for **Lily Service** (Kuwait event & catering rentals).
Python 3.12 · FastAPI · SQLAlchemy 2 (async) · Alembic · Postgres (Supabase in production).

The full design is in [`LILY_BOT_BUILD_SPEC.md`](LILY_BOT_BUILD_SPEC.md) (v4; §14 wins over older sections).
Client source material is in [`docs/client/`](docs/client/) (reference only — do not edit).

## Key rules
- The bot connects to Supabase Postgres as the restricted user **`lily_bot`**:
  its own tables in schema `bot`; read-only on `products`, `delivery_zones`, `blocked_slots`, `booking_slots`;
  **no access** to `bookings` / `booking_rejections`; holds only through SQL functions (Phase 2).
- The bot **never creates bookings** and never invents prices, fees or availability.
- Secrets only in `.env` (never committed). Images live in `media/` on the VPS (Docker volume).

## Layout
```
app/
  main.py, config.py, db.py, logging.py, models.py (schema bot), sqlutil.py
  domain/        enums (slots, statuses, escalation reasons), Kuwait time
  catalog.py     packages / add-ons / settings / aliases loaded from schema bot
  repositories/  BookingRepository (Fake = same rules as SQL, Postgres = calls the SQL functions),
                 BotHoldStore (bot.bot_holds)
  clients/       Shopify (real GraphQL, read-only) / Payment / WhatsApp / Transcriber: interface + fake + real
  booking/       availability, holds, timing, logistics, trays, draft (save_booking_details)
  pricing/       normalise + delivery matcher + area aliases, PriceBook (Shopify, 10-min cache), quote
  seed/          catalog, add-ons, settings, media list (`python -m app.seed`)
  whatsapp/      webhook (verify + signature), payload parser, ingest (dedupe, voice, media,
                 payment-proof alert), 6 s debounce, sender (24h window, drafts, templates), templates
  media/         business images: local files → uploaded to WhatsApp, media id reused 25 days
  ai/            prompt/ (lily_system.md + examples.md), tools (12 tools for Claude), guard,
                 orchestrator (tool loop, Anthropic client), factory (catalog/zones/prices cache)
  cli.py         local chat: `python -m app.cli chat` (real model, everything else faked)
  wiring.py      builds all services from settings
  owner/         AI Inbox API (/owner/*), owner service, owner/customer notifications, fixed texts
  jobs/          owner alerts + 15-min rule, hold reminder/expiry, nudges, hold_converted listener
  payments/      (Phase 7)
alembic/         migrations for schema bot (run as the migration user, not lily_bot)
sql/supabase/    for the EXISTING Supabase DB: the holds migration (holds, slot_status, trigger, view,
                 functions) and supabase-lily-bot-roles.sql (the two bot users)
scripts/staging/ build.sh (builds the staging Supabase), load_csv.py (live exports → staging),
                 run_local.sh (bot + order webhook + server.js on this computer, against staging)
integration/     lily-service-project/ = working copy on branch whatsapp-bot (no remote: cannot push);
                 lily-service-project-whatsapp-bot.patch = the same changes as one patch
db/local/        local Postgres init: Supabase stubs → reference schema → dev products → roles → holds migration
docs/reference/lily-service-project/   read-only clone of the existing system (git-ignored)
tests/unit/      no database needed
tests/ai/        tools, guard, orchestrator with a scripted model (no key needed)
tests/owner/     owner API, owner actions, jobs (no DB, no key)
tests/llm/       example scenarios against the real model (`make test-llm`, needs a key)
tests/db/        need the local Postgres
```

## Local setup
1. Clone the existing system (read-only reference):
   `git clone https://github.com/wafaa99x/lily-service-project.git docs/reference/lily-service-project`
2. `cp .env.example .env` (the defaults work locally; no real credentials needed in Phase 1)
3. `make install` (uses [uv](https://docs.astral.sh/uv/))
4. `make up` — starts Postgres 15 and the app. On first start the DB is built from
   `supabase-schema.sql` + the 2026-10, part-A2, part-A3 and 2026-11-blocks-capacity migrations,
   then the WhatsApp holds migration from `sql/supabase/`; the app then runs
   `alembic upgrade head`, `python -m app.seed` and `python -m app.pricing.sync_area_aliases`.
5. `curl localhost:8000/health`

Run without Docker app container: `make up` (db only is enough), then `make migrate seed aliases run`.

## Useful commands
- `make check-zones` — compare `delivery_zones` with `DELIVERY_DATA` in the theme's `cart-v.js`
- `make aliases` — rebuild `bot.area_aliases` (re-run after the admin edits delivery zones)

## WhatsApp test number (Phase 3 real check)
1. In Meta for Developers: app → WhatsApp → API setup: copy the test **phone number id** and a
   **token**; App settings → Basic: copy the **app secret**. Pick any **verify token** string.
2. `.env`: `USE_FAKE_CLIENTS=false`, `TURN_HANDLER=echo`, `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`,
   `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, `TRANSCRIPTION_*`, and (real mode needs them)
   `SHOPIFY_STORE_DOMAIN` / `SHOPIFY_ADMIN_API_TOKEN`.
3. Expose the app over HTTPS (the VPS, or a tunnel for a quick test) and set the webhook URL to
   `https://<host>/webhook/whatsapp` with the verify token; subscribe to the `messages` field.
4. Message the test number: the bot answers once per burst with "🤖 (test) وصلني منك …".
   Voice notes come back transcribed.

## AI (Phase 4)
- `TURN_HANDLER=ai` + `ANTHROPIC_API_KEY` in `.env`. Model and effort come from `bot.settings`
  (`model_main` = `claude-sonnet-5-5`, `model_effort` = `low`).
- `bot_mode` (in `bot.settings`) is `draft` by default: replies are stored for the owner and NOT
  sent. Set it to `auto` only after the draft period (spec Phase 9).
- `make chat` — talk to the bot in the terminal: real model; booking data, Shopify prices and
  WhatsApp are fakes (seed catalog, a few sample delivery zones). Tool calls are printed.
  Commands: `/state`, `/owner` (resolve alerts → back to mode bot), `/reset`, `/quit`.
- `make test-llm` — the example scenarios (greeting, drinks, haggling, under 24h, 11 AM, ice cream
  upstairs, farm, hostess, booked → alternatives, English, "are you a person", gift case 3, happy
  path to the bill) against the real model. Costs a little per run.

## Owner side (Phase 5)
API for the AI Inbox, called only through the Node proxy with `X-Internal-Key: BOT_INTERNAL_KEY`
(optional `X-Owner-Name` is recorded as who acted):

| Method | Path | What |
|---|---|---|
| GET | `/owner/alerts?status=open\|all` | alerts with customer name/phone |
| GET | `/owner/conversations?mode=` | conversations with open-alert and draft counts |
| GET | `/owner/conversations/{id}` | messages (incl. drafts), alerts, holds, tool log |
| GET | `/owner/drafts` | replies waiting for approval |
| POST | `/owner/alerts/{id}/approve` · `/reject` · `/resolve` | `{note}`; approve/reject a blocking alert → back to the bot, which tells the customer. `period_full` approve = override hold; `gift_order` approve = recipient gets the `gift_recipient_intro` template |
| POST | `/owner/conversations/{id}/takeover` · `/handback` | human mode (bot silent) / back to the bot `{note}` |
| POST | `/owner/conversations/{id}/messages` | `{text}` manual message |
| POST | `/owner/conversations/{id}/payment-link` | `{url}` send the KNET link (needs an active payment hold) |
| POST | `/owner/conversations/{id}/deema-confirm` | `{note}` Deema notice checked |
| POST | `/owner/conversations/{id}/drafts/approve-all` | send every draft of the conversation |
| POST | `/owner/messages/{id}/approve` · `/discard` · `/feedback` | `{text}` (edited) · – · `{rating: 1\|-1, note}` |

Jobs (inside the app, `RUN_JOBS=true`): new alerts → WhatsApp to `OWNER_WHATSAPP_NUMBER` (template
`owner_alert`); 15 min without an answer → owner reminder + one "still checking" to the customer;
payment hold → reminder 30 min before it ends; expired holds released; a second customer asking for
a soft-held slot nudges the holder once; `LISTEN hold_converted` (+ 2-min backup poll) → booking
confirmation. In draft mode every automatic customer message is a draft too.

`make chat` also has `/approve [note]` and `/reject [note]` to try escalate → owner → continue.

## Tests & lint
- `make test` — everything that needs no DB and no API key (unit, rules, AI with a scripted model)
- `make test-rules` — business rules (timing, logistics, delivery, trays, quote, draft, holds)
- `make test-db` — DB tests: every `slot_status` branch, holds, trigger messages, concurrency,
  NOTIFY, permissions, and the same contract scenarios on the real repository
- `make lint` / `make fmt`
- `make reset` — rebuild the local DB from scratch

## Database users
| User | Used by | Rights |
|---|---|---|
| `lily_bot` | the app (`DATABASE_URL`) | data in schema `bot`; SELECT on 4 public objects; nothing else |
| `lily_bot_migrator` | Alembic + seed (`MIGRATION_DATABASE_URL`) | owns schema `bot` (DDL) |

Local passwords are dev-only (`db/local/30_roles.sql`). On Supabase: `sql/supabase/supabase-lily-bot-roles.sql`
(passwords as psql variables); through the pooler the users log in as `lily_bot.<project-ref>`.

## Server (Phase 9)
The same two scripts work on any fresh Ubuntu server (AWS now, Contabo later):
1. `ssh -i KEY ubuntu@HOST 'sudo bash -s' < deploy/server_setup.sh`
   - Updates, firewall (SSH/HTTP/HTTPS) and fail2ban.
   - 2 GB swap.
   - The `lily` user, uv and Python 3.12, nginx and certbot.
2. `SERVER=ubuntu@HOST KEY=... ENV_FILE=bot.env deploy/deploy.sh`
   - Copies the code only: no `.env`, docs, client files or reports.
   - Runs `uv sync`, then the systemd service `lily-bot` (1 worker on 127.0.0.1:8000, restarts on failure and at boot).
   - `ENV_FILE` becomes `/opt/lily-bot/bot.env` (root:lily 640). Leave it out on code-only updates.
   - Until HTTPS is set up, nginx exposes only `/health`.

3. `SERVER=... KEY=... DOMAIN=bot.lilyserve.com deploy/enable_https.sh`
   - Runs once the DNS name points to the server: a Let's Encrypt certificate (auto-renewing) and HTTP→HTTPS redirect.
   - Rate limiting, then everything goes to the bot. `/owner/*` needs the internal key; the webhook needs Meta's token and signature.

Now: AWS eu-north-1 (t3.micro, Ubuntu 26.04), Elastic IP 56.228.85.134, **https://bot.lilyserve.com**.
It runs against **staging** with `FAKE_EXTERNAL_CLIENTS=true`.
Logs: `sudo journalctl -u lily-bot -f`.

## AI Inbox (https://bot.lilyserve.com/inbox)
The owner's control page, served by the bot itself. The existing website, admin panel and Render server are not changed.
- **Login:** named users in `INBOX_USERS` (`name:scrypt$…;name2:…`). Make an entry with `python -m app.inbox.passwd NAME`.
  - Session cookie: HttpOnly, Secure, SameSite=Strict, 12 h.
  - 5 wrong attempts mean a 15-minute lockout.
  - POSTs need the `X-Requested-With: lily-inbox` header.
  - Strict CSP: no inline scripts or styles, no third-party code.
- **Pages:**
  - **Chats:** search, filters, the chat view, drafts (send / edit / discard), take over / hand back, owner messages, payment link, Deema confirm, customer photos, and 👍/👎.
  - **Decisions:** approve, reject, done, history.
  - **Rules:** the temporary rules.
  - **Overview:** chats, waiting items, paid WhatsApp bookings, owner answer time, AI cost this month, held slots, alert reasons, and the **draft ⇄ automatic** switch, which applies at once.
- Works on phones and can be added to the home screen (web manifest). Refreshes every 15 s; optional desktop notifications.
- The same actions as `/owner/*`, served at `/inbox/api/*` with the session. The acting user is recorded as `resolved_by` / `created_by`.

## Temporary owner rules
Urgent changes without touching the core rules. Each one ends at its end time or when it is cancelled:
- Pause the bot, pause Deema, pause a package, close dates, or add an instruction for the bot.
- Manage them in the AI Inbox ("Temporary rules"), or from the owner's WhatsApp: send `#help` to the bot's number.
- Switches are enforced in code. Instructions are followed by the model but can never override the hard rules.

## Real-model tests and cost (Phase 8)
`make test-llm` runs 65 conversation scenarios against the real model (about $0.60 per full run). Every run writes
an exact cost and speed report to `reports/llm/`. Staging webhook checks: `uv run python scripts/staging/webhook_check.py`.

## Staging (Phase 6) — never live
Staging values live in `.env` (`STAGING_*`). Every script refuses the live project ref.
1. `PSQL=/path/to/psql scripts/staging/build.sh`: reference schema → bot users → holds migration → Alembic → seed
2. `uv run python scripts/staging/load_csv.py` then `python -m app.pricing.sync_area_aliases` (as `lily_bot`):
   real products / delivery zones / blocked slots from `docs/client/*_rows.csv`
3. `scripts/staging/run_local.sh`: bot on :8077 (`FAKE_EXTERNAL_CLIENTS=true`: real staging DB, nothing
   sent to WhatsApp/Shopify), the edited order webhook on :8000 (Deno), server.js on :3077 →
   http://localhost:3077/admin-panel.html (password `STAGING_ADMIN_PASSWORD`)

## Status
Phases 1 (skeleton), 2 (SQL migration + services), 3 (WhatsApp), 4 (AI) and 5 (owner side) done.
Phase 6 (existing system on staging) done; the order webhook is deployed to staging only. Live untouched. Waiting for
credentials: the real test-number check (Phase 3) and the real-model scenarios (Phase 4,
`make test-llm`). See the spec §14.13 for the phase order.
