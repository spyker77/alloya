# Frontend perf harness

Real-browser performance measurement for the marketing site. Captures LCP
element attribution, scroll FPS, and per-resource byte counts — things that
headless Lighthouse can't fully measure (paint timing, RAF, view transitions
are gated on `document.visibilityState !== 'hidden'`).

This is **on-demand tooling**, not part of the regular dev loop. Playwright is
in main devDeps; the Chromium binary itself is downloaded on demand.

## One-time setup

```bash
npx playwright install chromium
```

## Run

Expects a production build already serving on `PERF_BASE_URL` (default
`http://127.0.0.1:4174`):

```bash
# From frontend/
npm run build
PORT=4174 HOST=127.0.0.1 node build/index.js &

# Bytes / LCP / FCP / CLS / scroll FPS per route
PERF_BASE_URL=http://127.0.0.1:4174 node scripts/perf/measure.mjs

# Frame-time distribution + jank analysis (replaces 'mean FPS' with p50/p95/max)
PERF_BASE_URL=http://127.0.0.1:4174 node scripts/perf/visual-artefacts.mjs

# Visible browser (real RAF, real view transitions firing)
PERF_HEADLESS=false node scripts/perf/measure.mjs
```

Output: `frontend/.perf/<timestamp>-<git-sha>.json` (gitignored). Compact
summary prints to stdout.
