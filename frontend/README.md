# Alloya Frontend

SvelteKit frontend for the Alloya platform.

## Tech stack

- **SvelteKit 2** + **Svelte 5** (runes: `$state`, `$derived`, `$props`, `$effect`)
- **Tailwind CSS v4**
- **TypeScript**
- **bits-ui v2** for headless UI primitives
- **@lucide/svelte** for icons
- **svelte-sonner** for toasts
- **Plain TypeScript i18n module** (`src/lib/i18n/`) — single Russian locale with `Intl.PluralRules`-backed plural handling. No compile step, no runtime library.

## Development

### The four commands you need day-to-day

```bash
npm run dev        # local dev server (+ regenerates OpenAPI SDK)
npm run test       # run the test suite (add :watch for TDD)
npm run format     # auto-fix formatting
npm run validate   # full pre-push gate: lint + types + tests + build + bundle budget
```

Frontend runs at `http://localhost` via Caddy reverse proxy when using `make up`.

### What happens automatically

| Trigger                 | Runs                                                                                                                 |
| ----------------------- | -------------------------------------------------------------------------------------------------------------------- |
| **pre-commit**          | `frontend-lint` + `frontend-check` + `frontend-test` (≈20 s)                                                         |
| **CI (GitHub Actions)** | `lint-frontend` job runs `frontend-lint` + `frontend-check`; `test-frontend` runs `frontend-test` + `frontend-build` |
| **npm run validate**    | Everything above **plus** `build` + bundle-size budget check (≈30 s — for manual pre-push)                           |

You almost never need to invoke the sub-commands directly. If you want to:

- **Just lint**: `npm run lint` (ESLint, then the orphan-message, missing-translation, Cyrillic-literal, untranslated-UI-string, mirror-drift and unguarded-form guards)
- **Just typecheck**: `npm run check`
- **Auto-fix lint issues**: `npm run lint:fix`
- **Check bundle size**: `npm run build && npm run bundle:budget`

### Makefile equivalents (for full-stack workflow)

Every `npm run X` has a `make frontend-X` alias at the repo root for parity with backend commands (`make up`, `make logs`, etc.). Use whichever feels natural.

### Diagnostic tools (rarely needed)

- `npm run audit-site` — manual desktop/mobile browser audit of every URL in the served sitemap; defaults to `http://localhost` (`AUDIT_BASE` overrides it). Uses Playwright Chromium, or an installed browser executable via `AUDIT_CHROME`. Accepts the cookie notice through its UI. Exits `1` on defects, setup/navigation failures or an empty sitemap; metadata-length suggestions are advisory and do not fail the run. Sitemap canonicals are preserved while paths are audited on the selected local/remote origin. The browser crawl is not part of CI; discovery and verdict regression tests are.
- `npm run detect-orphan-messages` — full list of unused message keys (lint shows count only)
- `npm run detect-missing-translations` — list of backend-referenced keys that have no frontend translation
- `npm run detect-duplicates` — jscpd code-duplication report

For loading changes, compare repeated cold mobile runs of the same production build, including hydration readiness, not only Lighthouse's simulated LCP. Keep rejected variants and failed measurements visible. Essential hero text must reveal from server-rendered HTML without waiting for JavaScript; retain reduced-motion behavior. Whole-catalog import rewrites, fewer module preloads and CSS inlining do not automatically improve loading—measure them before adoption.

`static/theme-init.js` is the single pre-paint theme source. `hooks.server.ts:handle` inlines its exact bytes into the document template after `%sveltekit.head%` (including the prerendered CSP meta tag) and before the body, including dashboard routes with `ssr = false`; `svelte.config.js` derives the CSP hash from the same file. Verify saved/system preferences before hydration on both prerendered and dynamic routes, and prove modified script bytes remain blocked. Do not add `unsafe-inline` to allow this script.

### Adaptive layout QA

Responsive QA includes narrow split windows and short landscape windows, not only portrait phones and desktops. Keep an open dialog, search query and unsaved draft through resizing; check scrollable content, reachable dismissal/pagination/actions and all four safe-area edges. Check controls themselves, not only document overflow: a clipped main area can hide an off-screen button. Use 320×626 and 678×466 as stress canvases alongside 390/768/1440-width checks. Display pixels divided by an assumed scale are not a verified Safari viewport. Chrome resizing does not certify iOS keyboard, fold/unfold, browser chrome, PWA or background/return behavior; those remain device/Safari checks.

Website calculators use their card's available width for columns and numeric typography. Check maximum amounts inside each result, not just document overflow. Loss estimates start from configuration in server HTML and reset on industry changes; defaults and endpoints must lie on the slider step grid. `AnimatedNumber` separates visual counting from the final accessible value. Keep estimates explicit: partner annual figures exclude the starter bonus, staffing comparisons assume whole full-time employees, and missed-call revenue is not profit or guaranteed recovery. Numeric sweeps live in the existing data tests; interactive contracts are in `tests/lib/components/website-calculators.test.ts`.

### What the guardrails enforce (so you don't have to remember)

| Guardrail               | Catches                                                             | Config                                    |
| ----------------------- | ------------------------------------------------------------------- | ----------------------------------------- |
| `svelte-check` strict   | TypeScript + Svelte type errors                                     | `tsconfig.json`                           |
| `detect-orphan-*`       | Message keys with no call site, **and keys only a test references** | `scripts/detect-orphan-messages.mjs`      |
| `detect-missing-*`      | Backend `_i18n_key="..."` strings not exported by frontend          | `scripts/detect-missing-translations.mjs` |
| `bundle:budget`         | Server messages >700 KB (~590 KB today), client JS >2.5 MB          | `scripts/check-bundle-budget.mjs`         |
| `RussianPluralForms`    | `plural()` calls missing one of `one`/`few`/`many`/`other`          | `src/lib/i18n/plural.ts` (type-level)     |
| `no-restricted-imports` | Anyone trying to re-introduce paraglide / inlang                    | `eslint.config.js`                        |

Orphan check **hard-fails everywhere it runs** (`npm run lint`, pre-commit, CI) and on two classes: a key with no
call site at all, and a key referenced ONLY from `tests/` — a test that keeps a dead message alive hid
`dashboard_failedcalls` from the UI for months.

### i18n convention (please enforce in code review)

**No user-visible string literals in production code** — use `m.*()` from `$lib/i18n/messages` or an existing localized constant. This includes:

- Fallback messages inside error helpers (`extractErrorMessage`, `getErrorMessage`, resource hooks)
- Toast arguments (`toast.error(...)`, `toast.success(...)`, …)
- Form-validation messages surfaced to the user
- Error responses from `+server.ts` routes
- WebSocket error strings stored in reactive state

Legitimate English literals (logger messages, exception class names, tool/AI-prompt JSON, generated code) are fine. The reviewer test: _"could a Russian user see this exact string?"_ — if yes, it needs `m.*()`.

## API base URL

The frontend talks to the backend via a configured API base URL.

- Local dev (Docker Compose) puts the frontend behind a Caddy reverse proxy and production (Kubernetes) behind Traefik ingress — both serve the API same-origin, so `VITE_API_URL=` (empty string) uses **same-origin** by default.
- For other environments, set `VITE_API_URL` to your backend URL before building.

## Acquisition attribution

`attribution.ts` captures the initial public/auth document entry from the root layout, not each client-side navigation. The unprefixed fields preserve that first entry, including a direct entry; `last_*` describes the latest entry with explicit campaign tags or an external referrer. Direct and internal returns change neither touch. Missing referrers stay unknown: there is no inferred search/AI channel or separate attribution subsystem.

Referrers contain only bounded HTTP(S) hostnames; landing pages contain bounded paths, never queries or fragments. Legacy browser records are sanitized on read. The acquisition window expires 90 days after the first entry, without sliding on later visits. Registration passes it through `WorkspaceAttribution` into the workspace JSON and clears browser storage only after success; joining an existing workspace does not replace its attribution.

`last_paid_yclid` / `last_paid_gclid` retain each network's latest click independently of the last non-direct touch, so a later organic visit cannot erase conversion matching or inherit stale campaign tags. Metrika still prefers the current ClientID, then the first-entry Yclid, then the retained paid Yclid (with `last_yclid` as the legacy fallback). Referrer-only attribution is retained for analysis but does not enqueue an unmatchable Metrika conversion.

Deploy the additive backend schema/conversion changes before the frontend: old backends ignore the new optional fields. Existing clients remain accepted, and no database migration is needed.

## App structure (high level)

- `src/lib/api/client.ts`: API client (JWT handling)
- `src/lib/stores/auth.svelte.ts`: auth state (Svelte 5 runes store)
- `src/lib/stores/websocket.svelte.ts`: WebSocket connection for live events
- `src/lib/i18n/`: message catalogue + locale runtime (single `ru-RU` locale)
- `src/lib/components/ui/`: reusable UI components with barrel exports
- `src/routes/(auth)/login`, `register`, `join`: auth pages
- `src/routes/dashboard/`: protected dashboard pages
  - `assistants/` — manage AI assistants; the detail page embeds the playground test card so there's no separate `playground/` route
  - `calls/` — call history and call detail view
  - `campaigns/` — outbound call campaigns
  - `integrations/` — Integration Hub (CRM/PMS connectors)
  - `kitchen-sink/` — dev-only component gallery (`+page.ts` 404s outside `import.meta.env.DEV`)
  - `knowledge/` — knowledge base documents (linked into assistants from the assistant detail page)
  - `live/` — real-time call monitoring
  - `numbers/` — rented phone numbers and the add-number wizard
  - `settings/` — one page of tabs: account + workspace, notifications, team members, partner program (referral link, tiers, statements), billing, API keys, compliance
  - `teams/` — assistant teams that hand a call to each other (list, `new`, `[id]`)

## Live monitoring

Dashboard and assistant analytics label `success_rate` as «Доля завершённых»: the existing API counts calls with `COMPLETED` status, not successful customer tasks. Assistant rankings identify completion share, average call duration and average cost—not task effectiveness or response speed. Keep those distinctions in marketing and screenshots; label changes do not redefine the metrics.

Assistant, campaign and call lists use native links through `Table.LinkCell`, demonstrated in the kitchen sink. The primary cell is the keyboard stop; action cells remain separate. Check browser context menus, modifier/middle clicks, text selection and call-list back state when changing this shared pattern.

Call history keeps filters and pagination in the URL, and local sort in a SvelteKit snapshot. Same-tab list links record a typed list origin; the detail header returns through browser history only for that origin, preserving native scroll restoration. Direct-entry and modified-click links retain their ordinary href. Recording snapshots restore a paused position after readiness, scoped to the call; an explicit transcript `?t` takes precedence. Playback rejection and later media errors show an alert with retry, which fetches a fresh recording URL. WaveSurfer owns and stops the media on teardown. These UI states do not establish media delivery or override CSP.

The calls layout loads assistant metadata and all-time statistics only for the list route. Query-only navigation reloads rows, not metadata; list re-entry, call mutations and retry refresh metadata separately. Workspace selection still performs a full document navigation. No API rows are stored in the route snapshot.

A failed call load keeps its original error. Users with multiple workspace memberships can open the existing login workspace chooser with the same call destination; this neither probes other workspaces nor claims the call exists there.

The dashboard's live view connects to the backend WebSocket at:

- `WS /api/live/ws?token=<jwt>`

REST and WebSocket startup use `CallSessionService.get_all_active_sessions_with_call_data`: a live entry needs a processing call and a fresh connecting/active session, neither ended, both in the requested workspace. The existing socket heartbeat reconciles a nonempty monitor if an end event was missed. Heartbeat refreshes skip in-flight reads; failed reads retain the list, and snapshots cannot overwrite newer lifecycle events. Reads do not repair historical rows or depend on the stale-session sweep running first.

Call detail and live monitoring amend the exact transcript `sequence`, retaining its original time and audio offset. Historical timeline entries identify an occurrence, so A → B → A remains three captured configurations. Handoffs split speech groups; whispers and typed action outcomes are separate rows, and raw internal tool results stay hidden. Action rows name their captured originating assistant, even when a later specialist is active. `read` means data was read, `accepted` is not a confirmed write, and other action statuses retain their distinct safe summaries.

Whispers require owner/admin permissions and an availability response from the serving handler. The composer checks once on mount/reconnect, then uses owner availability events. A correlated `delivered` receipt confirms provider context injection, not that the instruction was followed; failed/unknown delivery retains the per-call draft and uncertain retries reuse their request UUID. Presets do not clear custom drafts. A completed call or human takeover does not imply availability.

Historical profiles use `AssistantConfigSnapshot`: customer instructions and applied learning are readable through the shared sanitized `MarkdownContent`; platform prompt assembly stays server-side. Secondary settings use `DisclosureButton`. Assistant setup uses its prominent `card` variant for «Дополнительно», with result-delivery recipients immediately after self-learning. `EmailListInput` owns recipient entry and accessible errors; the page owns its draft alongside saved recipients. Collapsing settings preserves both, draft-only edits participate in the unsaved-change guard, and form submission commits a valid pending address or focuses its error.

`MarkdownEditor` reserves its own toolbar row before the content; edit/preview controls must not cover instruction text. The kitchen sink shows the editor with structured instructions, not only a plain paragraph.

Assistant setup chooses integration and MCP connection access, preserving all/selected/none scopes, connection statuses and retryable load errors. «Открыть интеграции» leads to connection management. The form has no action inventory, raw tool descriptions or technical budgets; backend capability diagnostics and execution safeguards remain unchanged. Individual call timelines retain actual operation outcomes.
