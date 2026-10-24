# i18n

Single-locale (ru-RU) message catalogue and locale runtime. No build step, no
runtime library — the `messages-*.ts` files are hand-authored TypeScript, one exported
function per key.

## Files

| File                    | Purpose                                                                               |
| ----------------------- | ------------------------------------------------------------------------------------- |
| `runtime.ts`            | `Locale` type, `DEFAULT_LOCALE`, `getLocale()`, URL helpers (pass-through).           |
| `messages-shared.ts`    | Keys used by BOTH the dashboard and the website (auth, errors, common actions).       |
| `messages-dashboard.ts` | Dashboard-only `m.*()` functions, alphabetically sorted.                              |
| `messages-website.ts`   | Marketing-site `m.*()` functions, including legal navigation and company labels.      |
| `messages-legal.ts`     | Privacy, terms and partner-agreement copy, kept out of ordinary public entry graphs.  |
| `plural.ts`             | `plural(count, forms)` + strict `RussianPluralForms` type (all four required).        |
| `lookups-dashboard.ts`  | Enum → message lookups for dashboard surfaces (subscription status, pricing tier, …). |
| `lookups-website.ts`    | Enum → message lookups used by the marketing site.                                    |

## Using messages

Call sites import the catalogue namespace as `m`:

```ts
import * as m from '#lib/i18n/messages-dashboard.js';

m.settings_currentplan(); // → "Текущий план"
m.settings_renews_on({ date: '12 мая' }); // → "Продлевается 12 мая"
```

## Adding a new message

Pick the file for the surface (`messages-shared.ts` if both use it, `messages-legal.ts` for legal-page copy), find the alphabetical neighbourhood and add:

```ts
// Static string:
export const my_new_key = (): string => 'Привет';

// Parameterised:
export const my_greeting = (p: { name: string }): string => `Привет, ${p.name}!`;

// Plural (Russian categories: one / few / many / other):
export const calls_count = (p: { count: number }): string =>
	plural(p.count, {
		one: `${p.count} звонок`,
		few: `${p.count} звонка`,
		many: `${p.count} звонков`,
		other: `${p.count} звонка`
	});
```

Plurals require the `other` branch (TypeScript enforces this). The `zero` and
`two` categories exist in `PluralCategory` but Russian doesn't use them.

## Adding a second locale

This is the expansion point. Rough plan:

1. Turn each `messages-*.ts` into `messages-*.ru.ts` and add sibling files per locale.
2. Add a `locale` parameter to `plural()` (or pick the catalogue before calling).
3. Replace the constant in `runtime.ts:getLocale()` with a real resolver
   (cookie, URL prefix, or `Accept-Language`).
4. Wire URL-prefix helpers in `localizeHref()` / `deLocalizeHref()`.

All call sites use `m.*` — no changes required there.

## Convention

**No user-visible string literals in production code.** Every string that a
user might see belongs in a `messages-*.ts` file as a `m.*()` key — including the
"invisible" cases that usually get missed:

- Fallback error messages inside `extractErrorMessage`, `getErrorMessage`,
  `createResource`, and similar helpers
- Toast arguments (`toast.error(...)`)
- Form-validation messages
- Error responses returned from `+server.ts` SvelteKit endpoints
- WebSocket error strings stored in reactive state

Legitimate English literals (logger messages, exception class names,
tool-definition JSON for the AI, generated SDK code) are fine. Reviewer
test: _"could a Russian user see this exact string?"_ — if yes, it needs
`m.*()`.

## Backend-emitted keys

Some translations come from runtime values rather than static call sites —
integration provider names, notification channel labels, etc. The backend
emits a `*_i18n_key` string (e.g. `integrations_yclients_name`); the
frontend resolves it via `translateKey()` from `lookups-dashboard.ts`, which falls
back to the raw key if the translation is missing.

That fallback is silent, so a missing key shows up as
`integrations_yclients_name` rendered literally on the page (this is how we
lost the integrations translations during a refactor and only noticed weeks
later). The `detect-missing-translations.mjs` script — wired into
`npm run lint` — scans `backend/src/**/*.py` for `_i18n_key="..."` literals
and fails if any aren't exported from the `messages-*.ts` files.

The privacy page owns its section mapping; shared website lookups must not import or re-export the legal catalogue. The orphan and backend-key guards list all four catalogues explicitly.

When you add a new integration / channel / etc. on the backend, run
`npm run detect-missing-translations` from `frontend/` to get the list of
new keys to add.

## What this is NOT

This module does not use `paraglide-js`, `@inlang/*`, `svelte-i18n`, or any
other runtime library. The ESLint config blocks those imports (see
`no-restricted-imports` in `eslint.config.js`).
