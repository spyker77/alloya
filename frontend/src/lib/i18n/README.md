# i18n

Single-locale (ru-RU) message catalogue and locale runtime. No build step, no
runtime library — `messages.ts` is hand-authored TypeScript, one exported
function per key.

## Files

| File          | Purpose                                                                        |
| ------------- | ------------------------------------------------------------------------------ |
| `runtime.ts`  | `Locale` type, `DEFAULT_LOCALE`, `getLocale()`, URL helpers (pass-through).    |
| `messages.ts` | All `m.*()` message functions, one per key, alphabetically sorted.             |
| `plural.ts`   | `plural(count, forms)` + strict `RussianPluralForms` type (all four required). |
| `lookups.ts`  | Enum → message lookups (subscription status, pricing tier, etc.).              |

## Using messages

Call sites import the catalogue namespace as `m`:

```ts
import * as m from '$lib/i18n/messages';

m.settings_currentplan(); // → "Текущий план"
m.settings_renews_on({ date: '12 мая' }); // → "Продлевается 12 мая"
```

## Adding a new message

Pick a key that matches the alphabetical neighbourhood in `messages.ts` and add:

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

1. Turn `messages.ts` into `messages.ru.ts` and add sibling files per locale.
2. Add a `locale` parameter to `plural()` (or pick the catalogue before calling).
3. Replace the constant in `runtime.ts:getLocale()` with a real resolver
   (cookie, URL prefix, or `Accept-Language`).
4. Wire URL-prefix helpers in `localizeHref()` / `deLocalizeHref()`.

All call sites use `m.*` — no changes required there.

## Convention

**No user-visible string literals in production code.** Every string that a
user might see belongs in `messages.ts` as a `m.*()` key — including the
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
frontend resolves it via `translateKey()` from `lookups.ts`, which falls
back to the raw key if the translation is missing.

That fallback is silent, so a missing key shows up as
`integrations_yclients_name` rendered literally on the page (this is how we
lost the integrations translations during a refactor and only noticed weeks
later). The `detect-missing-translations.mjs` script — wired into
`npm run lint` — scans `backend/src/**/*.py` for `_i18n_key="..."` literals
and fails if any aren't exported from `messages.ts`.

When you add a new integration / channel / etc. on the backend, run
`npm run detect-missing-translations` from `frontend/` to get the list of
new keys to add.

## What this is NOT

This module does not use `paraglide-js`, `@inlang/*`, `svelte-i18n`, or any
other runtime library. The ESLint config blocks those imports (see
`no-restricted-imports` in `eslint.config.js`).
