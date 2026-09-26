import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { chromium } from 'playwright';

const BASE = process.env.AUDIT_BASE ?? 'http://localhost:5173';
const EMAIL = process.env.AUDIT_EMAIL ?? 'demo@alloya.ru';
const PASSWORD = process.env.AUDIT_PASSWORD ?? 'DemoPass0+';
const OUT = process.env.AUDIT_OUT ?? 'output/billing-states';
const BASE_OVERVIEW = JSON.parse(readFileSync(process.env.AUDIT_OVERVIEW ?? 'output/overview.demo.json', 'utf8'));
const catalogResponse = await fetch(new URL('/api/billing/plans', BASE));
if (!catalogResponse.ok) throw new Error(`Billing catalogue HTTP ${catalogResponse.status}`);
const catalog = await catalogResponse.json();
const cheaperPlan = catalog.find(
	(plan) =>
		plan.is_active &&
		plan.currency === BASE_OVERVIEW.subscription.plan.currency &&
		plan.monthly_price > 0 &&
		plan.monthly_price < BASE_OVERVIEW.subscription.plan.monthly_price
);
if (!cheaperPlan) throw new Error('Capture an overview with a paid tariff that has a cheaper catalogue alternative');

const DAY = 24 * 3600 * 1000;
const iso = (offsetDays) => new Date(Date.now() + offsetDays * DAY).toISOString();

function overview(patch = {}, subPatch = {}, planPatch = {}) {
	const base = structuredClone(BASE_OVERVIEW);
	const sub = base.subscription;
	Object.assign(sub, {
		current_period_start: iso(-10),
		current_period_end: iso(20),
		...subPatch
	});
	Object.assign(sub.plan, planPatch);
	const status = sub.status;
	const paidThrough = sub.current_period_end !== null && new Date(sub.current_period_end) > new Date();
	const managed = status === 'active' || status === 'past_due';
	const pendingRenewal = patch.pending_renewal === true;
	const scheduledChange = patch.scheduled_change ?? null;
	const renewalPlan = scheduledChange ? scheduledChange.plan : sub.plan;
	const flags = {
		can_change_plan:
			status === 'active' && paidThrough && !pendingRenewal && new Date(sub.current_period_start) <= new Date(),
		can_cancel_scheduled_change:
			Boolean(scheduledChange) && !pendingRenewal && new Date(sub.current_period_start) <= new Date(),
		can_subscribe: !(managed && paidThrough) && !pendingRenewal,
		can_cancel: managed && !sub.cancel_at_period_end,
		can_resume: status === 'active' && paidThrough && sub.cancel_at_period_end,
		cancel_is_immediate: managed && !paidThrough,
		renewal_price_minor: managed && !sub.cancel_at_period_end ? renewalPlan.monthly_price : 0,
		scheduled_change: scheduledChange
	};
	return {
		...base,
		...flags,
		included_seconds_remaining: 2000 * 60,
		cycle_seconds_used: 1000 * 60,
		cycle_billed_minor: 0,
		monthly_burn_minor: 21000,
		numbers_released_by_cancel: 1,
		calls_admitted: true,
		calls_blocked_i18n_key: null,
		renewal_credit_minor: 0,
		autopay_enabled: true,
		usage_cycle_end: iso(20),
		card_provider: 'cloudpayments',
		access_terminates_at: null,
		trial: null,
		...patch
	};
}

const TRIAL_PLAN = {
	name: 'Trial',
	slug: 'trial',
	tier: 'trial',
	monthly_price: 0,
	included_minutes: 60,
	price_per_extra_minute: 0,
	is_active: false
};

const SCHEDULED_DOWNGRADE = {
	plan: cheaperPlan,
	applies_at: iso(20)
};

const CELLS = [
	{ key: 'real_demo_unstubbed', data: null },
	...['active', 'past_due'].map((status) => ({
		key: `${status}_expired_scheduled_downgrade`,
		data: overview(
			{ scheduled_change: { ...SCHEDULED_DOWNGRADE, applies_at: iso(-1) }, calls_admitted: false },
			{ status, current_period_start: iso(-31), current_period_end: iso(-1) }
		)
	})),
	{
		key: 'active_prepaid_downgrade',
		data: overview(
			{ scheduled_change: { ...SCHEDULED_DOWNGRADE, applies_at: iso(1) }, usage_cycle_end: iso(1) },
			{ current_period_start: iso(1), current_period_end: iso(31) }
		)
	},
	{
		key: 'active_prepaid_downgrade_cancelling',
		data: overview(
			{ scheduled_change: { ...SCHEDULED_DOWNGRADE, applies_at: iso(1) }, usage_cycle_end: iso(1) },
			{ current_period_start: iso(1), current_period_end: iso(31), cancel_at_period_end: true }
		)
	},
	{
		key: 'trial_fresh',
		dashboard: true,
		data: overview(
			{
				included_seconds_remaining: 60 * 60,
				cycle_seconds_used: 0,
				trial: { plan_name: 'Trial', included_minutes: 60, used_minutes: 0, remaining_minutes: 60, at_cap: false },
				autopay_enabled: false,
				can_change_plan: false,
				can_subscribe: true,
				can_cancel: false,
				renewal_price_minor: 0,
				usage_cycle_end: null
			},
			{ status: 'trialing', payment_provider: null, current_period_end: null, credit_balance: 0 },
			TRIAL_PLAN
		)
	},
	{
		key: 'trial_exhausted',
		dashboard: true,
		data: overview(
			{
				included_seconds_remaining: 0,
				cycle_seconds_used: 60 * 60,
				trial: { plan_name: 'Trial', included_minutes: 60, used_minutes: 60, remaining_minutes: 0, at_cap: true },
				calls_admitted: false,
				calls_blocked_i18n_key: 'billing_blocked_trial_exhausted',
				autopay_enabled: false,
				can_change_plan: false,
				can_subscribe: true,
				can_cancel: false,
				renewal_price_minor: 0,
				usage_cycle_end: null
			},
			{ status: 'trialing', payment_provider: null, current_period_end: null, credit_balance: 0 },
			TRIAL_PLAN
		)
	},
	{ key: 'active_card', dashboard: true, data: overview() },
	{ key: 'active_empty_history', data: overview({ recent_payments: [] }) },
	{ key: 'active_negative_balance', data: overview({}, { credit_balance: -125050 }) },
	{
		key: 'active_card_cancel_pending',
		data: overview({ can_resume: true, can_cancel: false }, { cancel_at_period_end: true, cancelled_at: iso(-1) })
	},
	{
		key: 'active_spend_cap',
		dashboard: true,
		data: overview(
			{ cycle_billed_minor: 100000, calls_admitted: false, calls_blocked_i18n_key: 'billing_blocked_spend_cap' },
			{ spend_cap: 100000 }
		)
	},
	{
		key: 'active_bundle_exhausted_zero_balance',
		dashboard: true,
		data: overview(
			{
				included_seconds_remaining: 0,
				cycle_seconds_used: 3000 * 60,
				calls_admitted: false,
				calls_blocked_i18n_key: 'billing_blocked_bundle_exhausted'
			},
			{ credit_balance: 0 }
		)
	},
	{ key: 'active_balance_low_with_rental', data: overview({ monthly_burn_minor: 21000 }, { credit_balance: 15000 }) },
	{
		key: 'active_scheduled_downgrade',
		dashboard: true,
		data: overview({ scheduled_change: SCHEDULED_DOWNGRADE })
	},
	{
		key: 'active_scheduled_downgrade_cancel_pending',
		data: overview(
			{ scheduled_change: SCHEDULED_DOWNGRADE, can_resume: true, can_cancel: false },
			{ cancel_at_period_end: true, cancelled_at: iso(-1) }
		)
	},
	{
		key: 'active_scheduled_downgrade_wire',
		data: overview(
			{ scheduled_change: SCHEDULED_DOWNGRADE, autopay_enabled: false },
			{ payment_provider: 'tochka_business' }
		)
	},
	{
		key: 'active_scheduled_downgrade_no_card',
		data: overview({ scheduled_change: SCHEDULED_DOWNGRADE, autopay_enabled: false })
	},
	{
		key: 'active_renewal_payment_pending',
		dashboard: true,
		data: overview({ pending_renewal: true })
	},
	{
		key: 'active_wire',
		data: overview({ autopay_enabled: false, card_provider: 'cloudpayments' }, { payment_provider: 'tochka_business' })
	},
	{
		key: 'active_wire_unpaid_blocked',
		dashboard: true,
		data: overview(
			{ autopay_enabled: false, calls_admitted: false, calls_blocked_i18n_key: 'billing_blocked_unpaid' },
			{ payment_provider: 'tochka_business', current_period_start: iso(-45), current_period_end: iso(-15) }
		)
	},
	{
		key: 'active_payment_pending_hold',
		data: overview(
			{ calls_admitted: false, calls_blocked_i18n_key: 'billing_blocked_payment_pending', can_change_plan: false },
			{ current_period_start: iso(-31), current_period_end: iso(-1) }
		)
	},
	{
		key: 'active_card_no_token',
		data: overview({ autopay_enabled: false })
	},
	{
		key: 'past_due_card_grace',
		dashboard: true,
		data: overview(
			{ can_change_plan: false, can_subscribe: true, can_cancel: true },
			{ status: 'past_due', current_period_start: iso(-32), current_period_end: iso(-2) }
		)
	},
	{
		key: 'past_due_card_blocked',
		data: overview(
			{
				access_terminates_at: iso(45),
				calls_admitted: false,
				calls_blocked_i18n_key: 'billing_blocked_unpaid',
				can_change_plan: false,
				can_subscribe: true,
				can_cancel: true
			},
			{ status: 'past_due', current_period_start: iso(-40), current_period_end: iso(-10) }
		)
	},
	{
		key: 'past_due_wire_blocked',
		data: overview(
			{
				autopay_enabled: false,
				calls_admitted: false,
				calls_blocked_i18n_key: 'billing_blocked_unpaid',
				can_change_plan: false,
				can_subscribe: true,
				can_cancel: true
			},
			{
				status: 'past_due',
				payment_provider: 'tochka_business',
				current_period_start: iso(-40),
				current_period_end: iso(-10)
			}
		)
	},
	{
		key: 'cancelled_with_balance',
		dashboard: true,
		data: overview(
			{
				calls_admitted: false,
				calls_blocked_i18n_key: 'billing_blocked_cancelled',
				can_change_plan: false,
				can_subscribe: true,
				can_cancel: false,
				autopay_enabled: false,
				included_seconds_remaining: 0
			},
			{ status: 'cancelled', cancelled_at: iso(-3), current_period_start: iso(-33), current_period_end: iso(-3) }
		)
	},
	{
		key: 'no_subscription',
		dashboard: true,
		data: {
			...overview({
				calls_admitted: false,
				calls_blocked_i18n_key: 'billing_blocked_no_subscription',
				can_change_plan: false,
				can_subscribe: true,
				can_cancel: false,
				included_seconds_remaining: 0,
				cycle_seconds_used: 0,
				monthly_burn_minor: 0
			}),
			subscription: null
		}
	},
	{
		key: 'active_reconciliation_payment',
		data: (() => {
			const data = overview();
			data.recent_payments[0] = { ...data.recent_payments[0], reconciliation_required: true, received_amount: 1500000 };
			return data;
		})()
	}
];

async function stub(page, data) {
	await page.unrouteAll({ behavior: 'ignoreErrors' });
	if (data === null) return;
	await page.route('**/api/billing/overview', (route) => route.fulfill({ json: data }));
	await page.route('**/api/billing/trial', (route) =>
		route.fulfill({ contentType: 'application/json', body: JSON.stringify(data.trial) })
	);
	await page.route('**/api/phone-numbers/balance-runway', (route) => {
		const balance = data.subscription?.credit_balance ?? 0;
		const burn = data.monthly_burn_minor ?? 0;
		const months = burn > 0 ? balance / burn : null;
		return route.fulfill({
			json: {
				balance_minor: balance,
				monthly_burn_minor: burn,
				months_remaining: months,
				days_remaining: months === null ? null : Math.floor(months * 30)
			}
		});
	});
}

async function capture(page, path, viewport, file) {
	const errors = [];
	const onConsole = (m) => m.type() === 'error' && errors.push(m.text().slice(0, 120));
	const onPageError = (e) => errors.push(String(e).slice(0, 120));
	page.on('console', onConsole);
	page.on('pageerror', onPageError);
	await page.setViewportSize(viewport);
	await page.goto(`${BASE}${path}`, { waitUntil: 'networkidle' });
	await page.waitForTimeout(900);
	const found = await page.evaluate(() => {
		const visible = (el) => {
			const r = el.getBoundingClientRect();
			return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden';
		};
		const root = document.querySelector('main') ?? document.body;
		const controls = [...root.querySelectorAll('button, a[href]')]
			.filter(visible)
			.map((b) => ({
				text: (b.getAttribute('aria-label') || b.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 60),
				disabled: b.hasAttribute('disabled') || b.getAttribute('aria-disabled') === 'true'
			}))
			.filter((c) => c.text);
		const notices = [...root.querySelectorAll('[role="alert"], [role="status"], [data-slot="notice-banner"]')]
			.filter(visible)
			.map((n) => n.textContent.trim().replace(/\s+/g, ' ').slice(0, 240));
		const headings = [...root.querySelectorAll('h1, h2, h3, h4')]
			.filter(visible)
			.map((h) => h.textContent.trim().replace(/\s+/g, ' ').slice(0, 80));
		const leaves = [...root.querySelectorAll('*')].filter(
			(el) => visible(el) && el.children.length === 0 && (el.textContent || '').trim()
		);
		const clipped = leaves
			.filter((el) => el.clientWidth > 4 && !el.closest('.sr-only'))
			.filter((el) => el.scrollWidth > el.clientWidth + 1)
			.map((el) => el.textContent.trim().slice(0, 50));
		return {
			controls,
			notices,
			headings,
			clipped,
			overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
			text: root.innerText.replace(/\s+/g, ' ').slice(0, 8000)
		};
	});
	await page.screenshot({ path: file, fullPage: true });
	page.off('console', onConsole);
	page.off('pageerror', onPageError);
	return { ...found, errors };
}

mkdirSync(OUT, { recursive: true });
const browser = await chromium.launch(process.env.AUDIT_CHROME ? { executablePath: process.env.AUDIT_CHROME } : {});
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
const page = await context.newPage();
await page.goto(`${BASE}/login`, { waitUntil: 'networkidle' });
await page.fill('input[type="email"]', EMAIL);
await page.fill('input[type="password"]', PASSWORD);
await page.click('button[type="submit"]');
for (let i = 0; i < 40 && !page.url().includes('/dashboard'); i += 1) await page.waitForTimeout(250);
if (!page.url().includes('/dashboard')) {
	console.error(`login failed as ${EMAIL}`);
	process.exit(1);
}

const report = {};
const failures = [];
for (const cell of CELLS) {
	await stub(page, cell.data);
	const entry = {};
	for (const theme of ['light', 'dark']) {
		await page.emulateMedia({ colorScheme: theme });
		for (const width of [390, 768, 1440]) {
			const key = `${theme}.${width}`;
			const result = await capture(
				page,
				'/dashboard/settings?tab=billing',
				{ width, height: 1000 },
				`${OUT}/${cell.key}.${key}.png`
			);
			const actualTheme = await page.evaluate(() =>
				document.documentElement.classList.contains('dark') ? 'dark' : 'light'
			);
			entry[key] = result;
			if (result.overflow > 0 || result.errors.length || actualTheme !== theme) failures.push(`${cell.key}.${key}`);
		}
	}
	entry.dashboard = await capture(
		page,
		'/dashboard',
		{ width: 1440, height: 1000 },
		`${OUT}/${cell.key}.dashboard.png`
	);
	if (entry.dashboard.overflow > 0 || entry.dashboard.errors.length) failures.push(`${cell.key}.dashboard`);
	if (cell.data && !cell.data.trial && entry.dashboard.text.includes('Пробные минуты'))
		failures.push(`${cell.key}.dashboard.trial-branch`);
	report[cell.key] = entry;
	console.log(`${cell.key}: ${entry['light.1440'].controls.map((c) => c.text + (c.disabled ? '⊘' : '')).join(' | ')}`);
}
writeFileSync(`${OUT}/report.json`, JSON.stringify(report, null, 1));
await browser.close();
if (failures.length) {
	console.error(`Failed states: ${failures.join(', ')}`);
	process.exitCode = 1;
}
