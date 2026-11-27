# Alloya Frontend

SvelteKit frontend for the Alloya platform.

## Tech stack

- **SvelteKit 3** + **Svelte 5** (runes: `$state`, `$derived`, `$props`, `$effect`), Node adapter 6
- **Tailwind CSS v4**
- **TypeScript**
- **bits-ui v2** for headless UI primitives
- **@lucide/svelte** for icons
- **svelte-sonner** for toasts
- **Plain TypeScript i18n module** (`src/lib/i18n/`) — single Russian locale with `Intl.PluralRules`-backed plural handling. No compile step, no runtime library.

## Development

Use Node.js 26 LTS (`nvm use` in `frontend/`). `.nvmrc` pins the CI version; keep both Docker stages and `make frontend-relock` aligned with it.

### The four commands you need day-to-day

```bash
npm run dev        # local dev server (+ regenerates OpenAPI SDK)
npm run test       # run the test suite (add :watch for TDD)
npm run format     # auto-fix formatting
npm run validate   # full pre-push gate: lint + types + tests + build + bundle budget
```

Frontend runs at `http://localhost` via Caddy reverse proxy when using `make up`.

`npm install` and `npm ci` regenerate SvelteKit’s `$app` TypeScript configuration when source and development dependencies are present. Dependency-only Docker stages skip this preparation; genuine sync errors fail the install. If an editor retains a missing `$app/tsconfig` error after installation, restart its TypeScript/Svelte language server and select the workspace TypeScript version.

`vite.config.ts` owns SvelteKit configuration; Vitest reuses it. Library imports use the package's native `#lib/*` mapping with explicit `.js` or `.svelte` extensions. `src/env.ts:variables` declares the public/private environment boundary. The push worker has its own TypeScript project, checked by `npm run check`.

The Docker build accepts `PUBLIC_BASE_URL` (default `https://alloya.ru`); Compose builds for `http://localhost`. SvelteKit's `paths.origin` fixes both prerender URLs and runtime origin/CSRF checks, so a different public origin requires a matching rebuild, not only a runtime environment change. Vite development derives the request origin. Keep CSRF enabled and the theme CSP unchanged.

The serving image updates Alpine packages and removes bundled npm/npx after installing production dependencies; it starts directly with `node build`. Development commands still use npm locally or in the builder stage. Scan the final image as well as lockfiles: base-image packages and bundled tooling are outside the application's dependency lock.

`runed` is overridden to 0.38.0 because older transitive releases pull in SvelteKit 2. Keep the override until bits-ui and svelte-toolbelt accept the Kit 3 release. When upgrading bits-ui, check the first tap on a transcript timestamp and keyboard focus on the copyable demo number. jsdom 31 reports keyboard-visible focus after the synthetic touch sequence in the demo-number test. The suite uses jsdom 30 and the touch journeys run in Chromium and WebKit.

TypeScript stays on 6.0 while Svelte Check and typescript-eslint require it. Public-page components should reference their message catalogs directly so the bundler can omit unused translations.

### What happens automatically

| Trigger                 | Runs                                                                                                                 |
| ----------------------- | -------------------------------------------------------------------------------------------------------------------- |
| **pre-commit**          | `frontend-lint` + `frontend-check` + `frontend-test`                                                                 |
| **CI (GitHub Actions)** | `lint-frontend` job runs `frontend-lint` + `frontend-check`; `test-frontend` runs `frontend-test` + `frontend-build` |
| **npm run validate**    | Lint, formatting, types, tests, build and bundle-size budget                                                         |

`validate` generates the API SDK once before its gates. Standalone `lint`, `check`, `test` and `build` still generate it themselves, including forwarded arguments such as `npm test -- tests/lib/utils/contacts-csv.test.ts`. Their `:prepared` counterparts are internal composition commands: use them only after generation, not as clean-checkout entry points. Pre-commit and each CI job combine Make targets so the shared `frontend-generate` prerequisite runs once; coverage remains enabled in `make frontend-test`.

You almost never need to invoke the sub-commands directly. If you want to:

- **Just lint**: `npm run lint` (ESLint, then the orphan-message, missing-translation, Cyrillic-literal, untranslated-UI-string, mirror-drift and unguarded-form guards)
- **Just typecheck**: `npm run check`
- **Auto-fix lint issues**: `npm run lint:fix`
- **Check bundle size**: `npm run build && npm run bundle:budget`

### Makefile equivalents (for full-stack workflow)

Use `make frontend-lint frontend-check frontend-test frontend-build` at the repo root for the complete frontend gate with one API generation. Each target also works independently; separate Make invocations intentionally regenerate rather than relying on a persistent cache or freshness stamp.

### Diagnostic tools (rarely needed)

- `npm run audit-site` — manual page audit of every URL in the served sitemap; defaults to `http://localhost` (`AUDIT_BASE` overrides it). Uses separate desktop, touch-phone and wide-touch-tablet contexts, verifying pointer/hover signals and logging touch-point reporting before inspecting pages. WebKit emulation can report zero touch points despite emitting real touch events; tap-event evidence belongs to the journey pass. `AUDIT_BROWSER=webkit` selects WebKit; Chromium is the default, with an optional installed executable via `AUDIT_CHROME`. `AUDIT_PROFILE=desktop|phone|tablet` selects one context (default: all); `AUDIT_COLOR_SCHEME=dark` selects dark mode. Exits `1` on defects, setup/navigation failures or an empty sitemap; metadata-length suggestions are advisory and do not fail the run. Sitemap canonicals are preserved while paths are audited on the selected origin. The browser crawl is not part of CI; discovery and verdict regression tests are.
- `npm run audit-dashboard` — the authenticated counterpart, using the same input/engine/theme settings and local origin. Uses the established local demo login, with `AUDIT_EMAIL`/`AUDIT_PASSWORD` overrides when needed. Both audits check initial and narrow layouts in each context; neither page crawl establishes complete journey or physical-device coverage.
  On a connected, idle monitor the audit delivers a synthetic incoming-call event to its own browser tab. The waiting card must disappear and the caller must appear selected with a link to that call. On an empty numbers page, the header’s «Добавить номер» must open the setup wizard. Other actionless cards are checked at both widths.
- `npm run detect-orphan-messages` — full list of unused message keys (lint shows count only)
- `npm run detect-missing-translations` — list of backend-referenced keys that have no frontend translation
- `npm run detect-duplicates` — jscpd code-duplication report

For loading changes, compare repeated cold mobile runs of the same production build, including hydration readiness, not only Lighthouse's simulated LCP. Keep rejected variants and failed measurements visible. Essential hero text must reveal from server-rendered HTML without waiting for JavaScript; retain reduced-motion behavior. Whole-catalog import rewrites, fewer module preloads and CSS inlining do not automatically improve loading—measure them before adoption.

Legal document copy is imported by its three routes, not the shared website catalog. The build groups reused Lucide icons and their shared runtime dependencies to reduce small module requests; application routes and state retain automatic splitting. `bundle:budget` also bounds preloaded JavaScript requests and gzip bytes for Home, Platform and Pricing. Pricing allows 230 KB gzip for the shared accessible tariff-estimate popover (about 227 KB measured, versus 205 KB before it). These are build-size guards, not latency guarantees: compare HTTP/1 and HTTP/2 separately and verify controls as well as paint.

Keep feature-only parsers out of the shared utility barrel: `CampaignForm.svelte` imports its CSV parser directly. Settings tabs are presentation state: `src/routes/dashboard/settings/+page.svelte:commitTabSwitch` uses shallow navigation and reads `page.shallow.url` when present, preserving focus and scroll without reloading workspace data. Deep links, legacy-tab redirects and payment-return cleanup still use normal route loading; tab-owned requests and unsaved-edit confirmation remain in their existing owners.

`static/theme-init.js` is the single pre-paint theme source. `hooks.server.ts:handle` inlines its exact bytes into the document template after `%sveltekit.head%` (including the prerendered CSP meta tag) and before the body, including dashboard routes with `ssr = false`; `vite.config.ts` derives the CSP hash from the same file. Verify saved/system preferences before hydration on both prerendered and dynamic routes, and prove modified script bytes remain blocked. Do not add `unsafe-inline` to allow this script.

### Adaptive layout QA

Check coarse-pointer and fine-pointer modes independently of viewport width, including a tablet or wide touch screen. Confirm the media query actually matches; resizing alone does not exercise the 44px targets or 16px touch inputs. Inspect icon/text alignment, phone prefixes, password-text clearance, avatar actions without hover, calendar/search popups and consent rows. Verify target edges do not overlap neighbours and controls remain reachable in short landscape windows. A forced CSS preview is layout evidence only, not physical touch, iOS zoom or virtual-keyboard certification.

For changes to these shared owners, complete the affected rows below on touch Chromium and touch WebKit, with a fine-pointer desktop control. Use actual tap input for touch interactions; do not substitute hover or programmatic DOM clicks. The existing page audits cover layout and input setup; this journey bank adds the interacting states they do not open. Use local synthetic data and the current kitchen sink for permission failures, busy/disabled controls and long dialogs; never submit test conversions to the live counter.

Transcript and mood inspection remember touch `pointerdown` through click activation, which WebKit can label as mouse. Opening on release is too early: touch leave can dismiss the tooltip before it is read. Keep seeking on click so a tap seeks once; pointer cancellation clears touch intent. Demo-number feedback stays inside its button on touch, with tooltips retained for mouse hover and keyboard focus. The kitchen sink exposes the shared timestamp and mood controls for this check.

| Journey                           | Required outcomes                                                                                                                                                                                                                                                                                                                                                  |
| --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Ad landing → demo or registration | Open navigation with one tap, reach the intended page, reveal pricing assumptions, copy the number with stable feedback, reach registration and return with browser Back. Check the callable destination without initiating an unintended call.                                                                                                                    |
| Registration and assistant setup  | Enter long Russian text, reveal the password without losing input/focus, toggle consent without accidentally opening its link, and keep the draft through validation, scrolling, resizing and picker dismissal. No hidden hover prerequisite for avatar actions.                                                                                                   |
| Call list → details → back        | Retain filters/position, reveal transcript timestamps on demand, open/close profile details, reach recording/error actions, and keep fixed navigation from covering the last control. Use a retained synthetic call, not private production recordings.                                                                                                            |
| Browser demo and recovery         | On the rebuilt same-origin frontend, inspect permission pending/denied, connecting, active, ended and reconnect/error states, including long transcripts. A live audio check is separate: verify first greeting, cancellation and recovery through the existing media QA.                                                                                          |
| Notification settings             | Open settings with default, denied and granted permission. Keep other devices manageable. After a failed upload, reopen settings and retry with the existing native subscription. On an installed iPhone, deny permission, allow it in system settings, enable from a tap, receive and open a push, then disable and check that the device stops receiving pushes. |

In account settings, verify the selected tab and visible panel still match after cancelling a tab change with unsaved edits. Check saved consent before toggling, member counts during loading, and phone search during repeated requests.

For the first visit, use an empty workspace. Recover from a short password, open the policy and return, confirm email in a second tab, retry a failed assistant save and reach its browser test. Check setup actions with zero, one and several assistants and as a viewer. At 200% text, inspect button labels and the email address against their own containers: zero page overflow can hide clipped controls.

In assistant setup, return to the instruction editor after opening learning and analytics. Delay and reject a filter or period change with an expanded row visible, then retry. In call details, expand the historical settings twice and retry a failed recording download. Watch the tapped control and its surrounding content through each transition.

In team and campaign lists, clear a search with no matches and keep the field focused until results return. Check a failed page change and retry against the displayed rows. Reopen the unfiltered list through the sidebar and check that the search, rows and pagination agree. In setup, change the entry assistant and return to an imported campaign contact list after viewing calls. Switch campaigns while a refresh or consent request is pending. Its completion must leave the newly opened campaign and its confirmation untouched.

For calls and assistants, type, change a filter and clear it while observing the search field and the result area. Open a saved assistant search with no matches and clear it. For calls, assistants and knowledge documents, try a non-default page size, delay or fail the next page and retry. Keep the controls above the results in place, including the knowledge upload area.

In phone setup, filter the available numbers by region and category, refresh a chosen number, and retry a failed inventory request. In integrations, sort servers and open row actions with a long URL on screen. In payment history, check the same pending payment twice and then verify settlement. Use synthetic inventory, connections and payment responses for these interactions.

During push disable, the card height and list of other devices should stay stable even when the server takes time to respond.

Start with a common phone and wide touch tablet. Exercise one short landscape/resize sequence with a picker and draft open; then the Duo stress sizes below when the affected layout uses available height or changes navigation. Cover light/dark and reduced motion on the affected journey, not an exhaustive device × page × state matrix. For loading changes, inspect usable controls under slow-network/CPU conditions on the same build; compare cold/warm runs separately.

Physical checks are a separate release record for affected mobile journeys: iPhone Safari, the user's Firefox configuration and Android Chrome where available. Verify keyboard/autofill and focus visibility, browser-bar changes, dialer → page return, permission prompts and background → foreground audio/session recovery. Record device/OS/browser versions and whether the tested origin was a secure context. An unavailable device remains unverified; WebKit automation is not a Safari/iPhone substitute ([Playwright browser scope](https://playwright.dev/docs/browsers#webkit)). Preserve drafts and do not place calls or create accounts merely to inspect a button.

Keep results under the existing ignored output directory: source/build, engine/version, measured input signals, viewport/theme, journey outcomes, screenshots of defects and unverified device steps. The [release procedure](../docs/quality.md#mobile-release-checks) defines when this pass is required. This bank improves detection; it does not establish a conversion lift without funnel evidence.

Tab through controls below expanded content and confirm focus stays above the fixed bottom navigation. Shared `app.css` reserves document scroll padding for dashboard and website navigation; the website's bottom padding includes the footer. Verify the scroll padding clears when navigating to registration or widening to desktop, and the footer remains readable at maximum scroll. Historical assistant profiles use the shared dialog's single scroll area. Playground ended, connection-loss and microphone-error actions use `ActionGroup`; check the complete message and every recovery button with a long transcript at narrow widths.

Responsive QA includes narrow split windows and short landscape windows, not only portrait phones and desktops. Keep an open dialog, search query and unsaved draft through resizing; check scrollable content, reachable dismissal/pagination/actions and all four safe-area edges. Check controls themselves, not only document overflow: a clipped main area can hide an off-screen button. Retain 320×626 as a narrow stress canvas alongside 390/768/1440-width checks. For iPhone Duo coverage, [WebKit's Safari 27.1 viewport table](https://webkit.org/blog/18486/webkit-features-for-safari-27-1/#viewport-sizes) supplies 382×580 (outer portrait), 594×368 (outer landscape), 669×867 (inner portrait), 951×585 (inner landscape) and 385×571 (split window), with taller viewports when browser bars shrink. Resize between these states without reloading. These are CSS viewport sizes, not display pixels divided by an assumed scale. Browser resizing does not certify iOS keyboard, fold/unfold, browser chrome, PWA or background/return behavior; those remain device/Safari checks. Use shared responsive layouts, not device detection or a separate Duo design.

Website calculators use their card's available width for columns and numeric typography. Check maximum amounts inside each result, not just document overflow. Loss estimates start from configuration in server HTML and reset on industry changes; defaults and endpoints must lie on the slider step grid. `AnimatedNumber` separates visual counting from the final accessible value. Keep estimates explicit: partner annual figures exclude the starter bonus, staffing comparisons assume whole full-time employees, and missed-call revenue is not profit or guaranteed recovery. Numeric sweeps live in the existing data tests; interactive contracts are in `tests/lib/components/website-calculators.test.ts`.

`IndustryStoryCards.svelte` shares the complete industry-card composition, including headings and descriptions, between the nine industry pages and the kitchen sink. Its secondary cards follow `FeatureCard` typography and content insets; the featured panel retains its larger hierarchy. `ConversationStory.svelte` supplies the illustrations using `conversation-stories.ts:INDUSTRY_STORIES`. A short shared GSAP timeline coordinates the call/question, outcome and a subtle artwork shift. Text stays inside its surface: answers and sources move together, outbound replies and their results remain grouped, reminders emerge from the calendar, and requests retain their complete details. Pointer exit reverses without restarting; touch devices reveal on viewport entry and retain the outcome. Surfaces use normal flow with relative transforms, without phrase tracking, resize observers or font measurements. Surrounding copy and the screen-reader description carry the meaning independently. GSAP loads near the story only when motion is allowed; offscreen/hidden playback pauses, teardown removes observers/listeners, and reduced motion or a failed import restores the complete illustration. No replay controls or pointer/scroll parallax. Timing derives from the entrance token and is not a latency claim. Mounted lifecycle tests cover all five scene variants, reversal, touch/pointer changes, suspension and late-import cleanup; every industry's copy is exercised. Verify actual transitions and complete pages at 390/768/1440, both themes, resizing, navigation and reduced motion; emulation does not certify physical-device performance.

`VoiceOrb.svelte` owns its canvas lifetime: teardown stops animation and observers, deletes geometry/program resources and releases the WebGL context. Context loss or unavailable graphics shows the existing static brand gradient; no retry loop or renderer pool. `tests/lib/components/ui/voice-orb/voice-orb.test.ts` covers repeated mounts alongside a live sibling, context loss and reduced-motion rendering. Verify real navigation as well: mounted tests cannot certify a browser's GPU availability.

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

**No user-visible string literals in production code** — use `m.*()` from `#lib/i18n/messages` or an existing localized constant. This includes:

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

`YandexMetrika.svelte` is mounted once in the root layout and initializes on public/auth navigation at `alloya.ru`, including direct registration. `defer: true` disables automatic initial pageviews, but the SDK initialization request still carries URL metadata. Both initialization and explicit hits use the same sanitized URL with bounded acquisition parameters and an origin-only referrer. Initial entry uses the page route because the navigation event may not yet have a route ID. Successful registration stores its authenticated session, then allows up to 500 ms for the existing goal callback before the existing full-document navigation; absent, corrupt or throwing analytics proceeds immediately; a callable but blocked tag uses the 500 ms allowance. This is best-effort delivery, not a durable conversion queue or confirmation that Metrica accepted the goal. Click maps, automatic outbound-link tracking and Webvisor are disabled. Dashboard navigation sends no explicit pageview and does not initialize the counter on a fresh document; dashboard browser goals therefore remain incomplete diagnostics. Server-resolved-call and purchase events are server-side activation and purchase signals. No test conversions go to the real counter.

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

## Hosted MCP workflows

`/mcp/n8n` publishes `static/integrations/n8n/alloya-call.json`, verified with n8n 2.42.6 and the regular MCP Client 1.1 (Streamable HTTP, Bearer Auth). It imports inactive, starts with read-only discovery and uses credentials rather than an embedded key. Explicit manual approval of destination, purpose, assistant and source precedes a paid call. Keep the source system's `client_reference` stable across retries; replay protection lasts while the call is retained. No automatic redial or extra AI Agent is involved.

Observation is bounded to 20 reads, 15 seconds apart, without loading recordings or transcripts. A terminal transport status and available analysis are an observation, not proof of business success or final evidence quiescence. `extracted_data.callback_time` is the caller’s spoken preference. `extracted_data.scheduled_callback_at` is the committed booking time at call end. Older reports can omit it. Appointment requests and payment commitments describe the conversation; execution requires its own receipt. Accepted/unknown receipts stay distinct; an empty action list does not prove no external effect. Poll exhaustion does not cancel the call. Production adaptation must preserve authority/budget checks, RU processing of customer data, revocable credentials and execution-retention limits.

The normal suite checks workflow admission/result logic and the shared guide. Run `node frontend/tests/manual/n8n-workflow.mjs run` for the pinned real-engine synthetic failure bank, or `node frontend/tests/manual/n8n-workflow.mjs sdk` for the current backend image's MCP SDK/signature conformance (requires the local `alloya-backend` image). These own their containers and retain results under `backend/output`; they do not dial real numbers or certify physical PSTN, production authorization, voice quality or cluster capacity. Backend protocol/race tests remain the authority for actual admission, key revocation and receipts.

## Browser-assisted setup

### Bounded readiness repair coverage

Browser startup (AS-02): `AssistantTestCard.svelte:connect` prepares input and shared `PCMPlayer.prepare` playback before opening its socket, so audio immediately following `session.started` retains its first samples. Pending permission, worklet loading and AudioContext resume belong to that connection; switching mode, reconnecting or disposing invalidates late success and failure. `tests/lib/components/assistant-test-card.test.ts` owns these browser API boundaries and independently delayed input/output resume; its previous setup completed capture before sending audio and missed the loss. `AudioListenStore` uses the same playback readiness. PCM tests retain suspended-context scheduling, cancellation and playback receipts. These checks do not certify physical speaker output.

| Boundary                  | Protected contract and regression keeper                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Queued browser playback   | `tests/lib/utils/pcm-player-playback-position.test.ts` owns per-item audible time; `tests/lib/components/assistant-test-card.test.ts` owns individual receipts before aggregate inactivity. Stop before/after the next queued item begins, timely/delayed source-end callbacks, natural drain, underruns, anonymous monitoring and disposal are covered. The previous single-item tests missed overlapping queues.                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| Knowledge upload and Save | `tests/routes/dashboard/assistants/new/page-assistant-selection.test.ts` owns visible selection and saved document IDs, Save before/after upload, partial failure, overlapping picker admission and disposal with late success/failure. Shared `AssistantForm.svelte:validate` also serves editing. Creation/avatar cancellation alone did not protect document uploads.                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| Benchmark claims          | `tests/routes/(website)/technology/page.test.ts` protects the cohort in `turn-taking-benchmark.ts`: call denominators, conditional timing eligibility, automated verdict, limitations and date. Method/condition disclosures start closed; the test-rig clock, missing assessments and telephone-playback limits remain in the method. All 19 conditions retain reviewed aggregates and default order on desktop and mobile, with the five café conditions adjacent; missing timing sorts last. Simulations remain separate from SIP calls. The current cohort is `benchmark-20261104-full-qk6ncbmn`; review evidence is in `backend/output/technology-benchmark-20261104.qk6ncbmn/RESULTS.txt`. Historical evidence, prompts, tapes, identifiers and costs stay private. Factual passes are not complete-conversation or physical-PSTN certification. |

These frontend repairs require no new backend frame shape: each identified item uses its own cumulative `playback_position` receipt, then the playground sends aggregate `playback: false`. `PCMPlayer.stop` and `onUtteranceEnd` return all queued item positions, including zero for unheard queued audio; scheduling and cumulative sample counts exclude underrun gaps. `AudioListenStore` still uses anonymous playback, volume, remaining queue duration and disposal without sending receipts. Injected clips currently have no item ID (`web_call.py:WebCallHandler._cp_send_audio_chunk`), so their individual cutoffs cannot be represented by a frontend-only repair. Backend ownership and handler verification remain separate. These keepers use existing audio/socket/API seams, not test-only production hooks; they are not physical-device or speaker-output measurements.

Knowledge uploads belong to `AssistantForm.svelte:handleKnowledgeUpload`. While a batch is pending, inspection reports it and Save validation focuses the associated error instead of persisting an incomplete selection. Successful uploads remain selected if another file fails; retry and Save remain explicit owner actions. Disposal aborts the upload transport, ignores late results and does not start remaining files. Cancellation cannot undo a document already persisted server-side; it does not delete workspace documents.

Save and avatar upload share the existing resource abort signal. Timeout and page teardown revoke late navigation, success feedback and unsaved-guard release before draft editing can resume. This protects the newer draft; cancellation cannot undo an assistant already persisted server-side or guarantee that retry creates no duplicate. The route's existing component keeper covers both creation/upload orderings and APIs that ignore cancellation.

The new-assistant page progressively registers three native WebMCP tools through `assistant-form/webmcp.ts:registerAssistantDraftTools`: inspect roles/current draft, update visible draft content, and inspect required form fields. No chatbot, polyfill, remote MCP endpoint or save tool is added. Unsupported browsers retain the ordinary form. OpenAI's [Site tools](https://learn.chatgpt.com/docs/webmcp) use this imperative API in the built-in browser, sharing the signed-in page. Availability depends on client/model/workspace policy; Chrome separately requires its testing flag or origin trial. No declarative or iframe API is assumed.

Tools exist only in the top-level authenticated new-assistant page for a non-viewer membership, and unregister when leaving, losing access or saving. Registration failure removes the partial tool set without breaking manual setup. Each update requires the latest opaque revision, bound to the entire local form snapshot. Unknown fields, invalid types/roles, oversized input, cancelled execution and stale/disposed callbacks cannot mutate it. A role change shares the normal template-content owner but deliberately leaves voice, action permissions, recording and connection scopes unchanged. `additional_instructions` appends supplied business facts/requirements to current instructions, preserving template rules and owner edits; `system_prompt` replacement is available only for the custom role and cannot be combined with an appendix. The combined prompt has the same resource bound. No lexical policy checker, new inference or hidden prompt assembly is added. Agent updates remain unsaved and use the existing navigation warning; the complete form still needs owner review. A browser agent with generic UI access can click Save—absence of a save tool is not a human-only security guarantee.

Draft instructions and greetings are bounded to 32,000 and 2,000 characters for this experiment. Output contains only visible draft content and public role templates, marked untrusted; no credentials, hidden platform prompt, connection catalog or call history is exposed. Inspection reports form omissions and template/loading warnings, not verified business facts, working bookings, unique names or production readiness. It does not commit a pending email, expand sections or change focus. The primary keeper is `tests/routes/dashboard/assistants/new/page-assistant-selection.test.ts`, exercising visible edits, no saving/permission changes, stale revisions, cleanup and unsupported browsers; the form keeper protects non-mutating inspection. Native Chrome `getTools`/`executeTool` checks and agent-prepared synthetic business drafts are separate manual evidence, not a guarantee of client adoption or browser availability.

To try locally, enable `chrome://flags/#enable-webmcp-testing`, restart Chrome, and open `/dashboard/assistants/new` while signed in. A WebMCP-capable browser agent/client is required; enabling the API does not add a chat interface or make every existing assistant client discover the tools. The Chrome 154 QA client uses JSON-string arguments and parses stringified schemas; current documentation/types describe the newer object-based execution API. This transport difference is confined to the QA client, not serving compatibility code.

The original 2026-10-09 three-business pilot verified mechanics, not safe ready-to-run assistants. Its dental draft rewrote the preset and promised future staff confirmation without verified delivery. That original failure remains retained; preset replacement is now refused rather than merely discouraged. Appended facts and custom instructions remain untrusted and can still be wrong. Validation explicitly lists unchecked facts, capabilities, instruction policy and name uniqueness. Keep owner review and the three-tool scope; mechanical passes do not certify production readiness. Original evidence: `backend/output/webmcp-20261009.wpfuyG/RESULTS.txt`.

The subsequent qualification used native Site tools in the Codex built-in browser, not a Chrome API emulation: inspect, personalize a synthetic dental draft, refuse preset replacement and an edit stale after an owner correction, report missing setup, and remove tools on navigation. It made no saved assistant or paid call. Open the signed-in new-assistant page in a Site-tools-capable client; the Chrome flag is not required for this path. The `/mcp` setup retains the expiring MEMBER key and client approval; shared guides offer one copyable call request, with optional Inspector help and outcome/revocation distinctions in the landing-page FAQ. Actual Claude Code health and MCP Inspector discovery connected locally; Claude's expired model login prevented interactive approval UI verification. Responsive/copy/keyboard checks and current source identity are retained in `backend/output/webmcp-release-20261009.qmZPcO/RESULTS.txt`. No onboarding-conversion improvement is claimed.

The bounded continuation saved two synthetic assistants through the normal UI. Native Site tools preserved templates, refused stale edits, handled owner revisions through the ordinary editor, and disappeared on cancellation/save. The existing draft owner now closes tool admission before asynchronous validation, restores it after failure and stays closed after successful persistence. Pending emails still validate before the form freezes; binding edits clear repaired field errors. Mechanical setup took three Site-tool calls versus six UI actions in the comparable repair draft, excluding planning and owner review—not a human-time or conversion measurement. Five saved-assistant calls retained three raw passes; a question bundled with goodbye was skipped in both failures, although one answer was already given in the preceding turn. Separate recognition verified all 15 delivered playback spans; five earlier whole-recording recognition timeouts remain retained. Owner review, semantic readiness and improved onboarding outcomes remain unqualified. Final frontend 4,605 tests, backend 11,234 tests and independent review passed. Evidence: `backend/output/webmcp-discovery-20261009.jARfvp/RESULTS.txt`.

Connection guides subsequently share `website/McpSetupSteps.svelte`: primary instructions use the same typography and numbering; secondary notes explain where the key is entered and which reference remains literal. Claude/Gemini/DeepSeek use supported environment references, VS Code Chat uses a masked input, and AI Studio receives the token directly. Gemini's single-quoted header prevents shell expansion into project settings. Fresh Compose UI, 390/768/1440 layouts, light/dark, keyboard, exact clipboard contents, 4,608 frontend tests and independent review passed. The two conversation omissions were traced to native generation and ending classification, not lost draft facts or playback. Retained ten-case wording and terminal-answer probes did not qualify a runtime repair. No onboarding-quality or conversion improvement is claimed. Evidence: `backend/output/webmcp-polish-20261009.snYTJe`.

The October 11 paired onboarding comparison retained three matching reviewed drafts (dental, repair, delivery) through ordinary UI and native Site tools. Initial entry used six field edits versus two tool calls plus validation; complete trials contained different adversarial challenges and do not establish faster human setup. Contradictory appended instructions remain accepted as unsaved content, with semantic policy explicitly unchecked. The latest earlier saved-assistant bank passed 5/5 plus two refusal controls, but does not qualify these new drafts; their voice checks remain unstarted while generation is unavailable. All comparison drafts were discarded. Evidence: `backend/output/onboarding-comparison-20261011.hJ9Nvn/RESULTS.txt`.

## Live monitoring

The public demo uses `LiveDemoCall.svelte`: an inbound `tel:` link and a centered number button using `createCopyFeedback`, with the public number in `identity.ts:CONTACTS.DEMO_PHONE`. The number copies on click or keyboard activation; its tooltip describes the action and a temporary checkmark beside the number confirms copying while the digits stay centered. Verify that it matches the active demo DID and its inbound assistant before publishing a number change. There is no public outbound form or anonymous transcript viewer. The authenticated assistant playground, call details and shared transcript/mood components remain unchanged.

The shared number does not transfer the landing page or industry into the call. Demo instructions ask about the business during conversation; industry examples on the website do not select an industry assistant. Retaining the former `VERTICAL_CONTEXT` mapping alone would not restore that connection.

`demo_phone_click` measures only activation of the phone link. Copying or manually dialing the static number does not establish a matched website visit, and no click emits the former `demo_call` or `demo_call_conversation` goals. Keep those historical Metrica goals intact. Coordinate campaign goals before deploying this replacement; see `marketing/direct/README.md`.

The mounted demo keeper checks the actual callable/copied destination, absence of a number form or dialing request, and distinct click semantics even when analytics fails. Check complete landing pages at 390/768/1440, keyboard/copy feedback and both themes. Physical mobile dialer handoff and carrier delivery are separate from viewport emulation.

When changing an analytics period, delay and fail one half of the report: the selected period, totals and chart must still describe the same successful response. On a populated month, inspect the first and last days by touch and by keyboard; the plot can scroll inside the card, and its breakdown stays on screen. In monitoring, introduce a second active call while listening to the first. The selection must stay put; switching calls, leaving the page or ending the call must close its listener even during connection. An active call with no transcript shows a quiet empty state. Its first visible reply replaces it in the selected call. A finished call without visible speech must not keep waiting for a transcript. An empty monitor uses the same empty-list card as the call journal. Live and saved transcripts share their speaker legend, including «Человек» when human speech is present.

Dashboard and assistant analytics label `success_rate` as «Доля завершённых»: the existing API counts calls with `COMPLETED` status, not successful customer tasks. Assistant rankings identify completion share, average call duration and average cost—not task effectiveness or response speed. Keep those distinctions in marketing and screenshots; label changes do not redefine the metrics.

Assistant, campaign and call lists use native links through `Table.LinkCell`, demonstrated in the kitchen sink. The primary cell is the keyboard stop; action cells remain separate. Check browser context menus, modifier/middle clicks, text selection and call-list back state when changing this shared pattern.

Call history keeps filters and pagination in the URL, and local sort in a SvelteKit snapshot. Same-tab list links record a typed list origin; the detail header returns through browser history only for that origin, preserving native scroll restoration. Direct-entry and modified-click links retain their ordinary href. Recording snapshots restore a paused position after readiness, scoped to the call; an explicit transcript `?t` takes precedence. Playback rejection and later media errors show an alert with retry, which fetches a fresh recording URL. WaveSurfer owns and stops the media on teardown. These UI states do not establish media delivery or override CSP.

The calls layout loads assistant metadata and all-time statistics only for the list route. Query-only navigation reloads rows, not metadata; list re-entry, call mutations and retry refresh metadata separately. Workspace selection still performs a full document navigation. No API rows are stored in the route snapshot.

A failed call load keeps its original error. Users with multiple workspace memberships can open the existing login workspace chooser with the same call destination; this neither probes other workspaces nor claims the call exists there.

The dashboard's live view connects to the backend WebSocket at:

- `WS /api/live/ws`

The browser passes its token in the WebSocket subprotocol.

REST and WebSocket startup use `CallSessionService.get_all_active_sessions_with_call_data`: a live entry needs a processing call and a fresh connecting/active session, neither ended, both in the requested workspace. The existing socket heartbeat reconciles a nonempty monitor if an end event was missed. Heartbeat refreshes skip in-flight reads; failed reads retain the list, and snapshots cannot overwrite newer lifecycle events. Reads do not repair historical rows or depend on the stale-session sweep running first.

Call detail and live monitoring amend the exact transcript `sequence`, retaining its original time and audio offset. Historical timeline entries identify an occurrence, so A → B → A remains three captured configurations. Handoffs split speech groups; whispers and typed action outcomes are separate rows, and raw internal tool results stay hidden. Action rows name their captured originating assistant, even when a later specialist is active. `read` means data was read, `accepted` is not a confirmed write, and other action statuses retain their distinct safe summaries.

Whispers require owner/admin permissions and an availability response from the serving handler. The composer checks once on mount/reconnect, then uses owner availability events. A correlated `delivered` receipt confirms provider context injection, not that the instruction was followed; failed/unknown delivery retains the per-call draft and uncertain retries reuse their request UUID. Presets do not clear custom drafts. A completed call or human takeover does not imply availability.

Historical profiles use `AssistantConfigSnapshot`: customer instructions and applied learning are readable through the shared sanitized `MarkdownContent`; platform prompt assembly stays server-side. Secondary settings use `DisclosureButton`. Assistant setup uses its prominent `card` variant for «Дополнительно», with result-delivery recipients immediately after self-learning. `EmailListInput` owns recipient entry and accessible errors; the page owns its draft alongside saved recipients. Collapsing settings preserves both, draft-only edits participate in the unsaved-change guard, and form submission commits a valid pending address or focuses its error.

`MarkdownEditor` reserves its own toolbar row before the content; edit/preview controls must not cover instruction text. The kitchen sink shows the editor with structured instructions, not only a plain paragraph.

Assistant setup chooses integration and MCP connection access, preserving all/selected/none scopes, connection statuses and retryable load errors. «Открыть интеграции» leads to connection management. The form has no action inventory, raw tool descriptions or technical budgets; backend capability diagnostics and execution safeguards remain unchanged. Individual call timelines retain actual operation outcomes.

### Mood timeline examples

`/dashboard/kitchen-sink#mood-examples` reuses `MoodSection`, `RecordingSection` and `ChatBubble`. Its locally generated tone track is a navigation fixture, not a real conversation. The public inbound CTA is at `#website-demo`.

| Case                     | Contract to verify                                                                                                         |
| ------------------------ | -------------------------------------------------------------------------------------------------------------------------- |
| Sparse caller turns      | One continuous curve; first/last scores extend visually to the timeline edges; actual assessments retain their timestamps  |
| Single score / no scores | One constant line even without overall sentiment / no invented neutral curve; recording navigation still works             |
| Human handoff            | Curve and active transcript highlight stop where untranscribed conversation begins; recorded human turns still synchronize |
| Long transcript          | Selection and scroll follow the existing call-detail and playground owners                                                 |

Hover, touch and keyboard reveal the original assessment context on demand, using the same presentation throughout the curve. `Home`/`End` and arrow keys seek when recording/transcript navigation is available. Edge extension belongs only to `MoodWave` rendering: `buildMoodSyncData` preserves coincident timestamps, excludes unmapped turns and never manufactures endpoint scores. Mounted chart tests own rendering/interaction regressions; the gallery and real call detail own visual/playback qualification.
