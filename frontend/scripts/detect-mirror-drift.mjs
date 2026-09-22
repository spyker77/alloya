import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const frontendRoot = join(fileURLToPath(import.meta.url), '..', '..');
const repoRoot = join(frontendRoot, '..');

const py = (rel) => readFileSync(join(repoRoot, 'backend', rel), 'utf8');
const ts = (rel) => readFileSync(join(frontendRoot, rel), 'utf8');

const all = (src, re, pick = (m) => m[1]) => [...src.matchAll(re)].map(pick);
const one = (src, re, label) => {
	const m = src.match(re);
	if (!m) throw new Error(`could not parse ${label}`);
	return m[1];
};
const between = (src, start, end, label) => {
	const at = src.indexOf(start);
	if (at < 0) throw new Error(`could not find ${label}`);
	const rest = src.slice(at + start.length);
	const stop = rest.indexOf(end);
	if (stop < 0) throw new Error(`could not find the end of ${label}`);
	return rest.slice(0, stop);
};
// Slice a bracketed collection by its identifier: skip the type annotation (which may itself contain
// brackets), then depth-match from the opening bracket after the `=`.
const seq = (src, ident, label) => {
	const at = src.indexOf(ident);
	if (at < 0) throw new Error(`could not find ${label}`);
	const eq = src.indexOf('=', at);
	if (eq < 0) throw new Error(`could not find the assignment for ${label}`);
	const rel = src.slice(eq).search(/[[({]/);
	if (rel < 0) throw new Error(`could not find the opening bracket for ${label}`);
	const openAt = eq + rel;
	const open = src[openAt];
	const close = { '[': ']', '(': ')', '{': '}' }[open];
	let depth = 0;
	for (let i = openAt; i < src.length; i++) {
		if (src[i] === open) depth++;
		else if (src[i] === close && --depth === 0) return src.slice(openAt + 1, i);
	}
	throw new Error(`could not find the end of ${label}`);
};

const MIRRORS = [
	{
		name: 'allowed call destinations',
		backend: () => {
			const src = seq(py('src/security/destination_filter.py'), 'ALLOWED_COUNTRIES:', 'ALLOWED_COUNTRIES');
			return all(src, /AllowedCountry\(prefix="([^"]+)"(?:,\s*premium_prefixes=\(([^)]*)\))?/g, (m) => ({
				prefix: m[1],
				premium: all(m[2] ?? '', /"([^"]+)"/g)
			}));
		},
		frontend: () => {
			const src = seq(ts('src/lib/utils/destination.ts'), 'const ALLOWED_COUNTRIES', 'ALLOWED_COUNTRIES');
			return all(src, /\{\s*prefix:\s*'([^']+)',\s*premiumPrefixes:\s*\[([^\]]*)\]/g, (m) => ({
				prefix: m[1],
				premium: all(m[2], /'([^']+)'/g)
			}));
		}
	},
	{
		name: 'legal forms by country',
		backend: () => {
			const src = seq(py('src/utils/legal_forms.py'), 'LEGAL_FORMS_BY_COUNTRY:', 'LEGAL_FORMS_BY_COUNTRY');
			return all(src, /CountryCodeEnum\.(\w+):\s*\[([^\]]*)\]/g, (m) => ({
				country: m[1],
				forms: all(m[2], /LegalFormEnum\.(\w+)/g).map((f) => f.toLowerCase())
			}));
		},
		frontend: () => {
			const src = seq(ts('src/lib/data/legal-forms.ts'), 'export const LEGAL_FORMS_BY_COUNTRY', 'table');
			return all(src, /(\w+):\s*\[([^\]]*)\]/g, (m) => ({
				country: m[1],
				forms: all(m[2], /'([^']+)'/g)
			}));
		}
	},
	{
		name: 'partner tiers',
		backend: () =>
			all(
				seq(py('src/services/partner_tier.py'), 'COMMISSION_SCHEDULES:', 'COMMISSION_SCHEDULES').replace(/_/g, ''),
				/Tier\(PartnerTierEnum\.(\w+),\s*(\d+),\s*(\d+)\)/g,
				(m) => ({ key: m[1].toLowerCase(), pct: Number(m[2]), rub: Number(m[3]) / 100 })
			),
		frontend: () =>
			all(
				seq(ts('src/lib/data/partner-tiers.ts'), 'export const PARTNER_TIERS', 'PARTNER_TIERS').replace(/_/g, ''),
				/key:\s*'(\w+)',\s*share:\s*([\d.]+),\s*threshold:\s*(\d+)/g,
				(m) => ({ key: m[1], pct: Math.round(Number(m[2]) * 100), rub: Number(m[3]) })
			)
	},
	{
		name: 'yandex voice catalog + gender split',
		backend: () => {
			const src = py('src/enums/assistant.py');
			const lower = (names) => names.map((n) => n.toLowerCase()).sort();
			const names = (start, end, label, re) => lower(all(between(src, start, end, label), re));
			const genders = seq(src, 'VOICE_GENDERS: dict', 'VOICE_GENDERS');
			const byGender = (gender) =>
				lower(
					all(genders, /YandexVoiceEnum\.(\w+): VoiceGenderEnum\.(\w+)/g, (m) => m).flatMap((m) =>
						m[2] === gender ? [m[1]] : []
					)
				);
			return {
				all: names('class YandexVoiceEnum', '\n\n', 'YandexVoiceEnum', /^\s+(\w+) = "/gm),
				feminine: byGender('FEMININE'),
				masculine: byGender('MASCULINE')
			};
		},
		frontend: () => {
			const src = ts('src/lib/constants.ts');
			const list = (ident, label) => all(seq(src, ident, label), /'([^']+)'/g).sort();
			return {
				all: list('export const VOICES', 'VOICES'),
				feminine: list('export const FEMININE_VOICES', 'FEMININE_VOICES'),
				masculine: list('export const MASCULINE_VOICES', 'MASCULINE_VOICES')
			};
		}
	},
	{
		name: 'TTS preview character cap',
		backend: () => Number(one(py('src/services/voice_preview.py'), /MAX_PREVIEW_CHARS = (\d+)/, 'MAX_PREVIEW_CHARS')),
		frontend: () =>
			Number(one(ts('src/lib/components/voice-studio/VoiceStudio.svelte'), /PREVIEW_MAX = (\d+)/, 'PREVIEW_MAX'))
	},
	{
		name: 'knowledge per-file size cap',
		backend: () => one(py('src/services/knowledge.py'), /MAX_FILE_SIZE = ([\d *]+)/, 'MAX_FILE_SIZE').trim(),
		frontend: () => one(ts('src/lib/constants.ts'), /KNOWLEDGE_MAX_FILE_SIZE = ([\d *]+?);/, 'MAX_FILE_SIZE').trim()
	},
	{
		name: 'campaign call-list cap',
		backend: () =>
			one(py('src/schemas/campaign.py'), /MAX_CALL_LIST_CONTACTS = ([\d_]+)/, 'MAX_CALL_LIST_CONTACTS').replace(
				/_/g,
				''
			),
		frontend: () =>
			one(ts('src/lib/constants.ts'), /MAX_CAMPAIGN_CONTACTS = ([\d_]+);/, 'MAX_CAMPAIGN_CONTACTS').replace(/_/g, '')
	},
	{
		name: 'avatar upload size cap',
		backend: () => one(py('src/services/assistant.py'), /MAX_AVATAR_SIZE = ([\d *]+)/, 'MAX_AVATAR_SIZE').trim(),
		frontend: () =>
			one(ts('src/lib/components/ui/avatar/helpers.ts'), /AVATAR_MAX_BYTES = ([\d *]+?);/, 'AVATAR_MAX_BYTES').trim()
	},
	{
		name: 'call-result email recipient cap',
		backend: () =>
			Number(one(py('src/schemas/assistant.py'), /MAX_TRANSCRIPT_EMAIL_RECIPIENTS = (\d+)/, 'recipient cap')),
		frontend: () => Number(one(ts('src/lib/constants.ts'), /MAX_TRANSCRIPT_EMAIL_RECIPIENTS = (\d+);/, 'recipient cap'))
	},
	{
		name: 'public tariff prices and minute terms',
		backend: () =>
			all(seq(py('src/services/plan_catalog.py'), 'PLAN_CATALOG:', 'PLAN_CATALOG'), /PlanSpec\(([\s\S]*?)\n\s*\),/g)
				.filter((block) => /is_active=True/.test(block))
				.map((block) => ({
					key: one(block, /slug="([^"]+)"/, 'plan slug'),
					monthly: Number(one(block, /monthly_price=([\d_]+)/, 'monthly price').replaceAll('_', '')) / 100,
					minutes: Number(one(block, /included_minutes=([\d_]+)/, 'included minutes').replaceAll('_', '')),
					overage: Number(one(block, /price_per_extra_minute=([\d_]+)/, 'overage price').replaceAll('_', '')) / 100
				})),
		frontend: () =>
			all(seq(ts('src/lib/data/pricing.ts'), 'export const PRICING_TIERS', 'PRICING_TIERS'), /\{([\s\S]*?)\}/g).map(
				(block) => ({
					key: one(block, /key:\s*'([^']+)'/, 'tier key'),
					monthly: Number(one(block, /monthlyPrice:\s*([\d_]+)/, 'monthly price').replaceAll('_', '')),
					minutes: Number(one(block, /includedMinutes:\s*([\d_]+)/, 'included minutes').replaceAll('_', '')),
					overage: Number(one(block, /overageRate:\s*([\d_]+)/, 'overage price').replaceAll('_', ''))
				})
			)
	},
	{
		name: 'drain token path and header (backend ↔ both preStop hooks)',
		backend: () => {
			const src = py('src/handlers/drain_token.py');
			return {
				path: one(src, /DRAIN_TOKEN_PATH = Path\("([^"]+)"\)/, 'DRAIN_TOKEN_PATH'),
				header: one(src, /DRAIN_TOKEN_HEADER = "([^"]+)"/, 'DRAIN_TOKEN_HEADER')
			};
		},
		frontend: () => {
			const helm = (rel) => readFileSync(join(repoRoot, 'helm', rel), 'utf8');
			const hooks = [helm('templates/backend/deployment.yaml'), helm('templates/livekit/dispatcher.yaml')];
			const shared = (re, label) => {
				const values = hooks.map((h) => one(h, re, label));
				if (values[0] !== values[1]) throw new Error(`${label} differs between the two preStop hooks`);
				return values[0];
			};
			return {
				path: shared(/open\('([^']+)'\)\.read\(\)/, 'preStop token path'),
				header: shared(/headers=\{'([^']+)': token\}/, 'preStop token header')
			};
		}
	},
	{
		// The dispatcher's drain must force-stop BEFORE the preStop hook times out, which must fit inside the
		// pod's grace period — and all three hang off MAX_CALL_LENGTH. Bumping the limit without re-deriving
		// the helm numbers re-creates SIGKILLed mid-call drains with every gate green.
		name: 'dispatcher drain timing ladder (MAX_CALL_LENGTH → preStop → grace)',
		backend: () => {
			const maxCall = Number(
				one(py('src/handlers/call_helpers/constants.py'), /MAX_CALL_LENGTH: int = (\d+)/, 'MAX_CALL_LENGTH')
			);
			const slack = Number(
				one(
					py('src/handlers/call_helpers/telephony/livekit_dispatcher.py'),
					/DRAIN_DEADLINE_SECONDS = LIMITS\.MAX_CALL_LENGTH \+ (\d+)/,
					'DRAIN_DEADLINE_SECONDS'
				)
			);
			const deadline = maxCall + slack;
			return { preStop: deadline + 10, grace: deadline + 30 };
		},
		frontend: () => {
			const helm = (rel) => readFileSync(join(repoRoot, 'helm', rel), 'utf8');
			return {
				preStop: Number(
					one(helm('templates/livekit/dispatcher.yaml'), /health\/drain'[^\n]*?timeout=(\d+)/, 'preStop timeout')
				),
				grace: Number(
					one(
						between(helm('values.yaml'), 'dispatcher:', 'mediaStreamBaseUrl', 'dispatcher block'),
						/terminationGracePeriodSeconds: (\d+)/,
						'dispatcher grace'
					)
				)
			};
		}
	}
];

const failures = [];
for (const mirror of MIRRORS) {
	let backend, frontend;
	try {
		backend = JSON.stringify(mirror.backend());
		frontend = JSON.stringify(mirror.frontend());
	} catch (err) {
		failures.push(`${mirror.name}: ${err.message} — the guard cannot see this mirror any more, fix the extractor`);
		continue;
	}
	if (backend !== frontend) {
		failures.push(`${mirror.name}\n     backend:  ${backend}\n     frontend: ${frontend}`);
	}
}

if (failures.length) {
	console.error(`${failures.length} mirror(s) drifted from backend source:\n`);
	for (const f of failures) console.error(`  ✗ ${f}\n`);
	process.exit(1);
}

console.log(`${MIRRORS.length} backend mirrors in sync`);
