import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount, type Component, type ComponentProps } from 'svelte';
import type {
	BillingOverviewResponse,
	BillingPlanResponse,
	LegalEntityProfileResponse,
	PartnerStatsResponse,
	PaymentResponse,
	PlanChangePreviewResponse,
	SubscriptionWithPlanResponse
} from '#lib/api/generated/index.js';
import * as api from '#lib/api/generated/index.js';
import {
	deriveRunway,
	formatCostMinor,
	formatDate,
	formatDateShort,
	formatNumber,
	formatPriceMinor
} from '#lib/utils/index.js';
import { RunwayCard } from '#lib/components/ui/runway-card/index.js';
import * as m from '#lib/i18n/messages-dashboard.js';
import * as mShared from '#lib/i18n/messages-shared.js';
import CurrentPlanCard from '#lib/components/settings/billing/CurrentPlanCard.svelte';
import BillingTab from '#lib/components/settings/BillingTab.svelte';
import BillingStatusBanner from '#lib/components/settings/billing/BillingStatusBanner.svelte';
import PaymentHistoryCard from '#lib/components/settings/billing/PaymentHistoryCard.svelte';
import ChangePlanDialog from '#lib/components/settings/billing/ChangePlanDialog.svelte';
import PlanPickerList from '#lib/components/settings/billing/PlanPickerList.svelte';
import PricingTierCards from '#lib/components/website/PricingTierCards.svelte';
import PartnerTrackCards from '#lib/components/website/PartnerTrackCards.svelte';
import PartnerEarningsProjector from '#lib/components/website/PartnerEarningsProjector.svelte';
import PartnerTab from '#lib/components/settings/PartnerTab.svelte';
import BalanceCard from '#lib/components/settings/billing/BalanceCard.svelte';
import TopupDialog from '#lib/components/settings/billing/TopupDialog.svelte';
import LegalEntityProfileCard from '#lib/components/settings/billing/LegalEntityProfileCard.svelte';
import PhoneNumbers from '#lib/components/phone-numbers/PhoneNumbers.svelte';
import { createMockPhoneNumber } from '../../../setup';
import { toast } from 'svelte-sonner';
import { downloadCsv } from '#lib/utils/csv.js';
import { ApiValidationError } from '#lib/api/client.js';
import { liveWebSocket } from '#lib/stores/websocket.svelte.js';

vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/dashboard/settings') } }));
const region = vi.hoisted(() => ({ COUNTRY_CODE: 'RU', DEFAULT_CURRENCY: 'RUB' }));
vi.mock('#lib/region.js', () => ({ REGION: region }));
const fixtureAuth = vi.hoisted(() => ({ activeRole: 'owner' }));
vi.mock('#lib/stores/auth.svelte.js', () => ({ auth: fixtureAuth }));
vi.mock('#lib/utils/csv.js', () => ({ downloadCsv: vi.fn() }));
vi.mock('svelte-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock('#lib/api/generated/index.js', async (original) => ({
	...(await original<typeof api>()),
	listPlans: vi.fn(),
	previewChangePlan: vi.fn(),
	changePlan: vi.fn(),
	getPartnerStats: vi.fn(),
	balanceRunway: vi.fn(),
	setSpendCap: vi.fn(),
	topupBalance: vi.fn(),
	subscribe: vi.fn(),
	getLegalEntityProfile: vi.fn(),
	upsertLegalEntityProfile: vi.fn(),
	getBillingOverview: vi.fn(),
	checkPaymentStatus: vi.fn()
}));

const DATE = '2026-09-06T12:00:00Z';
const plan: BillingPlanResponse = {
	id: 'archived-plan',
	name: 'Дерево',
	slug: 'tree-v1',
	tier: 'tree',
	description: null,
	monthly_price: 2_990_037,
	currency: 'RUB',
	included_minutes: 3000,
	price_per_extra_minute: 1200,
	is_active: false
};
const subscription: SubscriptionWithPlanResponse = {
	id: 'subscription',
	workspace_id: 'workspace',
	plan_id: plan.id,
	plan,
	status: 'active',
	payment_provider: 'cloudpayments',
	billing_anchor_day: 6,
	current_period_start: DATE,
	current_period_end: '2027-10-06T12:00:00Z',
	cancel_at_period_end: false,
	cancelled_at: null,
	spend_cap: 10000,
	credit_balance: 500000,
	created_at: DATE,
	updated_at: DATE
};
const cardProps: ComponentProps<typeof CurrentPlanCard> = {
	subscription,
	plan,
	trialSummary: null,
	runway: null,
	canChangePlan: true,
	canCancelScheduledChange: true,
	canSubscribe: false,
	wireInvoiceTermDays: 14,
	canCancel: true,
	canResume: false,
	scheduledChange: null,
	usageCycleEnd: '2026-10-06T12:00:00Z',
	isLoading: false,
	isResuming: false,
	isCancellingScheduled: false,
	renewalPriceMinor: 2_990_037,
	renewalCreditMinor: 100_049,
	autopayEnabled: true,
	onCancelClick: vi.fn(),
	onResumeClick: vi.fn(),
	onCancelScheduledClick: vi.fn(),
	onChangePlanClick: vi.fn()
};

const mounted: Record<string, unknown>[] = [];
function show<Props extends object>(component: Component<Props>, props: NoInfer<Props>) {
	const target = document.createElement('div');
	document.body.append(target);
	mounted.push(mount(component, { target, props, intro: false }));
	flushSync();
	return target;
}

beforeEach(() => {
	fixtureAuth.activeRole = 'owner';
	region.COUNTRY_CODE = 'RU';
	region.DEFAULT_CURRENCY = 'RUB';
	vi.useFakeTimers({ toFake: ['Date'] });
	vi.setSystemTime(new Date(DATE));
	vi.stubGlobal(
		'ResizeObserver',
		class {
			observe() {}
			unobserve() {}
			disconnect() {}
		}
	);
	vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
});

afterEach(async () => {
	for (const component of mounted.splice(0)) await unmount(component);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
	vi.useRealTimers();
});

describe('current contract and recovery actions', () => {
	it('shows the server retry time without promising a charge after cancellation', () => {
		const retryAt = '2026-09-07T11:15:00Z';
		const target = show(CurrentPlanCard, {
			...cardProps,
			subscription: { ...subscription, next_retry_at: retryAt }
		});
		expect(target.textContent).toContain(m.billing_next_retry({ date: formatDate(retryAt) }));
		const cancelled = show(CurrentPlanCard, {
			...cardProps,
			subscription: { ...subscription, next_retry_at: retryAt, cancel_at_period_end: true }
		});
		expect(cancelled.textContent).not.toContain(m.billing_next_retry({ date: formatDate(retryAt) }));
	});
	it('keeps the empty-state pricing CTA in the application with the internal-navigation icon', () => {
		const target = show(CurrentPlanCard, { ...cardProps, subscription: null, plan: null });
		const link = target.querySelector<HTMLAnchorElement>('a[href="/pricing"]');
		expect(link).not.toBeNull();
		expect(link!.hasAttribute('target')).toBe(false);
		expect(link!.querySelector('.lucide-arrow-right')).not.toBeNull();
		expect(link!.querySelector('.lucide-external-link')).toBeNull();
	});
	it.each(['RUB', 'BYN', 'KZT'] as const)('preserves minor units in the %s renewal split', (currency) => {
		const regionalPlan = { ...plan, currency };
		const target = show(CurrentPlanCard, {
			...cardProps,
			plan: regionalPlan,
			subscription: { ...subscription, plan: regionalPlan }
		});
		expect(target.textContent).toContain(formatCostMinor(100_049, currency, 2));
		expect(target.textContent).toContain(formatCostMinor(2_889_988, currency, 2));
		expect(target.textContent).not.toContain('Ожидает оплаты');
	});

	it('lets a past-due customer cancel when the server permits it', () => {
		const cancel = vi.fn();
		const target = show(CurrentPlanCard, {
			...cardProps,
			subscription: { ...subscription, status: 'past_due' },
			onCancelClick: cancel
		});
		const button = [...target.querySelectorAll('button')].find((b) =>
			b.textContent?.includes(m.settings_cancelsubscription())
		);
		expect(button).toBeDefined();
		button!.click();
		expect(cancel).toHaveBeenCalledOnce();
	});

	it('honours the action projection rather than reconstructing eligibility from active status', () => {
		const target = show(CurrentPlanCard, { ...cardProps, canChangePlan: false, canCancel: false });
		expect(target.querySelector('[data-testid="plan-action"]')).toBeNull();
		expect(target.textContent).not.toContain(m.settings_cancelsubscription());
	});
	it.each(['active', 'trialing', 'past_due', 'cancelled'] as const)(
		'offers permitted checkout for %s without requiring proration eligibility',
		(status) => {
			const choosePlan = vi.fn();
			const target = show(CurrentPlanCard, {
				...cardProps,
				subscription: { ...subscription, status },
				canChangePlan: false,
				canSubscribe: true,
				onChangePlanClick: choosePlan
			});
			const action = target.querySelector<HTMLButtonElement>('[data-testid="plan-action"]');
			expect(action).not.toBeNull();
			action!.click();
			expect(choosePlan).toHaveBeenCalledOnce();
		}
	);

	it('names the scheduled plan and its start date, and offers to keep the current one', () => {
		const cancelScheduled = vi.fn();
		const target = show(CurrentPlanCard, {
			...cardProps,
			scheduledChange: {
				plan: { ...plan, id: 'sprout-next', tier: 'sprout', monthly_price: 990000 },
				applies_at: subscription.current_period_end!
			},
			onCancelScheduledClick: cancelScheduled
		});
		const note = target.querySelector('[data-testid="scheduled-plan-change-note"]');
		expect(note).not.toBeNull();
		expect(note!.textContent).toContain(formatDateShort(subscription.current_period_end!, true));
		expect(note!.textContent!.replace(/\u00a0/g, ' ')).toContain('9 900 \u20bd');
		expect(target.textContent).not.toContain(
			m.settings_renews_on({ date: formatDateShort(subscription.current_period_end!, true) })
		);
		note!.querySelector('button')!.click();
		expect(cancelScheduled).toHaveBeenCalledOnce();
	});

	it.each(['active', 'past_due'] as const)(
		'keeps an unpaid selection cancellable after %s coverage expires',
		(status) => {
			const cancelScheduled = vi.fn();
			const target = show(CurrentPlanCard, {
				...cardProps,
				canChangePlan: false,
				canCancelScheduledChange: true,
				subscription: { ...subscription, status, current_period_end: '2026-09-05T12:00:00Z' },
				scheduledChange: { plan: { ...plan, monthly_price: 990000 }, applies_at: '2026-09-05T12:00:00Z' },
				onCancelScheduledClick: cancelScheduled
			});
			const button = target.querySelector<HTMLButtonElement>('[data-testid="scheduled-plan-change-note"] button');
			expect(button).not.toBeNull();
			button!.click();
			expect(cancelScheduled).toHaveBeenCalledOnce();
		}
	);

	it.each([false, true])(
		'shows funded terms without a tariff-cancel control when renewal cancellation is %s',
		(cancelling) => {
			const target = show(CurrentPlanCard, {
				...cardProps,
				canChangePlan: false,
				subscription: {
					...subscription,
					current_period_start: '2026-09-07T12:00:00Z',
					cancel_at_period_end: cancelling
				},
				canCancelScheduledChange: false,
				scheduledChange: {
					plan: { ...plan, id: 'sprout-next', name: 'Росток', tier: 'sprout', monthly_price: 990000 },
					applies_at: subscription.current_period_end!
				}
			});
			const note = target.querySelector('[data-testid="scheduled-plan-change-note"]');
			expect(note?.textContent).toContain('Росток');
			expect(note?.querySelector('button')).toBeNull();
			expect(target.textContent).toContain(m.settings_changeplan_prepaid());
			if (cancelling) {
				expect(target.textContent).toContain(
					m.settings_subscription_ends_on({ date: formatDateShort(subscription.current_period_end!, true) })
				);
				expect(target.textContent).not.toContain(
					m.settings_period_ends_on({ date: formatDateShort(subscription.current_period_end!, true) })
				);
			}
		}
	);

	it.each([
		{ status: 'active', cancelling: false, cycleEnd: subscription.current_period_end!, refreshes: true },
		{ status: 'active', cancelling: true, cycleEnd: subscription.current_period_end!, refreshes: false },
		{ status: 'active', cancelling: true, cycleEnd: cardProps.usageCycleEnd!, refreshes: true },
		{ status: 'cancelled', cancelling: false, cycleEnd: cardProps.usageCycleEnd!, refreshes: false }
	] as const)(
		'only promises minutes through funded cancellation: %j',
		({ status, cancelling, cycleEnd, refreshes }) => {
			const target = show(CurrentPlanCard, {
				...cardProps,
				subscription: { ...subscription, status, cancel_at_period_end: cancelling },
				usageCycleEnd: cycleEnd,
				runway: deriveRunway({
					subscription,
					trial: null,
					cycleSecondsUsed: 60,
					includedSecondsRemaining: 120,
					monthlyBurnMinor: 0
				})
			});
			const notice = m.billing_usage_cycle_ends_on({ date: formatDateShort(cycleEnd, true) });
			expect(target.textContent?.includes(notice)).toBe(refreshes);
		}
	);

	it('never calls a cancelled future period an upcoming renewal', () => {
		const target = show(CurrentPlanCard, {
			...cardProps,
			subscription: { ...subscription, status: 'cancelled' },
			canCancel: false
		});
		expect(target.textContent).not.toContain(
			m.settings_renews_on({ date: formatDateShort(subscription.current_period_end!, true) })
		);
		expect(target.textContent).toContain(
			m.settings_period_ends_on({ date: formatDateShort(subscription.current_period_end!, true) })
		);
		expect(target.textContent).not.toContain(
			m.billing_renewal_split({
				balance: formatCostMinor(100_049, 'RUB', 2),
				card: formatCostMinor(2_889_988, 'RUB', 2)
			})
		);
	});
});

describe('billing overview readiness', () => {
	const overview: BillingOverviewResponse = {
		subscription,
		included_seconds_remaining: 174540,
		included_seconds_total: 600000,
		recent_payments: [],
		card_provider: 'cloudpayments',
		wire_invoice_term_days: 14,
		access_terminates_at: null,
		calls_admitted: true,
		can_change_plan: true,
		can_cancel_scheduled_change: false,
		can_subscribe: false,
		can_topup: true,
		scheduled_change: null,
		can_cancel: true,
		can_resume: false,
		cancel_is_immediate: false,
		numbers_released_by_cancel: 0,
		usage_cycle_end: '2026-10-06T12:00:00Z'
	};

	beforeEach(() => {
		vi.mocked(api.getLegalEntityProfile).mockResolvedValue(null);
		vi.mocked(api.balanceRunway).mockResolvedValue({
			balance_minor: subscription.credit_balance,
			monthly_burn_minor: 0,
			months_remaining: null,
			days_remaining: null
		});
	});

	const payment: PaymentResponse = {
		id: 'pending-payment',
		workspace_id: subscription.workspace_id,
		subscription_id: subscription.id,
		plan_id: null,
		amount: 10000,
		received_amount: null,
		refunded_amount: 0,
		wallet_credit_minor: 0,
		reconciliation_required: false,
		currency: 'RUB',
		status: 'pending',
		description: null,
		payment_provider: 'cloudpayments',
		provider_transaction_id: 'hosted-order',
		paid_at: null,
		created_at: DATE,
		recovery: { state: 'awaiting_confirmation', can_check_status: true, action: null, action_url: null }
	};

	it.each([false, true])(
		'exposes the old blocker once and recovers it without a new checkout (recent=%s)',
		async (alreadyRecent) => {
			const blocker = { ...payment, created_at: '2026-09-01T12:00:00Z' };
			const recent: PaymentResponse[] = Array.from({ length: 10 }, (_, index) => ({
				...payment,
				id: `settled-${index}`,
				status: 'failed',
				recovery: { state: 'failed', can_check_status: false, action: null, action_url: null }
			}));
			if (alreadyRecent) recent[9] = blocker;
			vi.mocked(api.getBillingOverview).mockResolvedValue({
				...overview,
				can_topup: false,
				blocking_payment: blocker,
				recent_payments: recent
			});
			const target = show(BillingTab, {});
			await vi.waitFor(() => expect(target.querySelector('#billing-payment-history')).not.toBeNull());
			expect(target.querySelector('[data-testid="billing-status-banner-cta"]')?.getAttribute('href')).toBe(
				'#billing-payment-history'
			);
			expect(target.querySelector('[data-testid="billing-topup-button"]')).toBeNull();
			const rows = target.querySelectorAll('#billing-payment-history tbody tr');
			expect(rows).toHaveLength(alreadyRecent ? 10 : 11);
			expect(rows[0].textContent).toContain(m.settings_payment_check());
			const checkButtons = [...target.querySelectorAll<HTMLButtonElement>('#billing-payment-history button')].filter(
				(button) => button.textContent?.trim() === m.settings_payment_check()
			);
			expect(checkButtons).toHaveLength(2);
			const settled: PaymentResponse = {
				...blocker,
				status: 'failed',
				recovery: { state: 'declined', can_check_status: false, action: null, action_url: null }
			};
			vi.mocked(api.checkPaymentStatus).mockResolvedValue(settled);
			vi.mocked(api.getBillingOverview).mockResolvedValue({
				...overview,
				blocking_payment: null,
				recent_payments: [settled, ...recent.filter((entry) => entry.id !== blocker.id)].slice(0, 10)
			});
			checkButtons[0].click();
			await vi.waitFor(() => expect(target.querySelector('[data-testid="billing-topup-button"]')).not.toBeNull());
			expect(api.checkPaymentStatus).toHaveBeenCalledExactlyOnceWith({
				path: { payment_id: blocker.id },
				throwOnError: true
			});
			expect(target.querySelector('[data-kind="payment_recovery"]')).toBeNull();
			expect(api.subscribe).not.toHaveBeenCalled();
			expect(api.topupBalance).not.toHaveBeenCalled();
		}
	);

	it('refreshes webhook-only payment and retry facts while visible, without contacting the bank', async () => {
		vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
		const pending = {
			...payment,
			payment_provider: 'tochka_business' as const,
			recovery: { ...payment.recovery!, can_check_status: false }
		};
		vi.mocked(api.getBillingOverview).mockResolvedValue({ ...overview, recent_payments: [pending] });
		const target = show(BillingTab, {});
		await vi.waitFor(() => expect(target.textContent).toContain(m.settings_payment_confirmation()));
		const retryAt = '2026-09-07T11:15:00Z';
		vi.mocked(api.getBillingOverview).mockResolvedValue({
			...overview,
			subscription: { ...subscription, next_retry_at: retryAt },
			recent_payments: [
				{
					...pending,
					status: 'succeeded',
					recovery: { state: 'paid', can_check_status: false, action: null, action_url: null }
				}
			]
		});
		await vi.advanceTimersByTimeAsync(30_000);
		await vi.waitFor(() => expect(target.textContent).toContain(m.settings_payment_paid()));
		expect(target.textContent).toContain(m.billing_next_retry({ date: formatDate(retryAt) }));
		expect(api.getBillingOverview).toHaveBeenCalledTimes(2);
		expect(api.checkPaymentStatus).not.toHaveBeenCalled();
		expect(api.subscribe).not.toHaveBeenCalled();
		expect(api.topupBalance).not.toHaveBeenCalled();
	});

	it('pauses hidden refreshes, coalesces return events, and aborts and unsubscribes on unmount', async () => {
		vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
		const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
		let reconnect!: () => void;
		const unsubscribe = vi.fn();
		vi.spyOn(liveWebSocket, 'on').mockImplementation((_event, handler) => {
			reconnect = () => handler({ type: 'reconnected', timestamp: DATE } as never);
			return unsubscribe;
		});
		vi.mocked(api.getBillingOverview).mockResolvedValue(overview);
		const target = show(BillingTab, {});
		await vi.waitFor(() => expect(target.querySelector('#spend-cap-input')).not.toBeNull());
		visibility.mockReturnValue('hidden');
		document.dispatchEvent(new Event('visibilitychange'));
		await vi.advanceTimersByTimeAsync(90_000);
		window.dispatchEvent(new Event('focus'));
		reconnect();
		expect(api.getBillingOverview).toHaveBeenCalledTimes(1);
		let resolve!: (value: BillingOverviewResponse) => void;
		vi.mocked(api.getBillingOverview).mockReturnValueOnce(
			new Promise((done) => {
				resolve = done;
			})
		);
		visibility.mockReturnValue('visible');
		document.dispatchEvent(new Event('visibilitychange'));
		for (const event of ['focus', 'pageshow', 'online']) window.dispatchEvent(new Event(event));
		reconnect();
		await vi.advanceTimersByTimeAsync(30_000);
		expect(api.getBillingOverview).toHaveBeenCalledTimes(2);
		const signal = vi.mocked(api.getBillingOverview).mock.calls[1][0]!.signal!;
		expect(signal.aborted).toBe(false);
		await unmount(mounted.pop()!);
		expect(signal.aborted).toBe(true);
		expect(unsubscribe).toHaveBeenCalledOnce();
		resolve(overview);
		await vi.advanceTimersByTimeAsync(60_000);
		for (const event of ['focus', 'pageshow', 'online']) window.dispatchEvent(new Event(event));
		document.dispatchEvent(new Event('visibilitychange'));
		expect(api.getBillingOverview).toHaveBeenCalledTimes(2);
	});

	it('does not reuse a pre-check overview and withholds stale payment actions if the fresh read fails', async () => {
		vi.mocked(api.getBillingOverview).mockResolvedValue({ ...overview, recent_payments: [payment] });
		const target = show(BillingTab, {});
		await vi.waitFor(() => expect(target.textContent).toContain(m.settings_payment_check()));
		let resolveOld!: (value: BillingOverviewResponse) => void;
		vi.mocked(api.getBillingOverview).mockReturnValueOnce(
			new Promise((resolve) => {
				resolveOld = resolve;
			})
		);
		window.dispatchEvent(new Event('focus'));
		const settled: PaymentResponse = {
			...payment,
			status: 'succeeded',
			recovery: { state: 'paid', can_check_status: false, action: null, action_url: null }
		};
		vi.mocked(api.checkPaymentStatus).mockResolvedValue(settled);
		[...target.querySelectorAll<HTMLButtonElement>('button')]
			.find((button) => button.textContent?.trim() === m.settings_payment_check())!
			.click();
		await vi.waitFor(() => expect(api.checkPaymentStatus).toHaveBeenCalledOnce());
		window.dispatchEvent(new Event('online'));
		expect(api.getBillingOverview).toHaveBeenCalledTimes(2);
		vi.mocked(api.getBillingOverview).mockRejectedValueOnce(new Error('DB read unavailable'));
		resolveOld({ ...overview, recent_payments: [payment] });
		await vi.waitFor(() => expect(target.textContent).toContain(mShared.common_retry()));
		expect(api.getBillingOverview).toHaveBeenCalledTimes(3);
		expect(target.textContent).not.toContain(m.settings_payment_check());
		expect(target.querySelector('[data-testid="billing-balance-card"]')).toBeNull();
		vi.mocked(api.getBillingOverview).mockResolvedValue({ ...overview, recent_payments: [settled] });
		[...target.querySelectorAll<HTMLButtonElement>('button')]
			.find((button) => button.textContent?.trim() === mShared.common_retry())!
			.click();
		await vi.waitFor(() => expect(target.textContent).toContain(m.settings_payment_paid()));
		expect(api.checkPaymentStatus).toHaveBeenCalledTimes(1);
		expect(api.subscribe).not.toHaveBeenCalled();
		expect(api.topupBalance).not.toHaveBeenCalled();
	});

	it('checks the existing attempt, reloads settled facts, and never creates a new payment', async () => {
		vi.mocked(api.getBillingOverview).mockResolvedValue({ ...overview, recent_payments: [payment] });
		let resolveCheck!: (payment: PaymentResponse) => void;
		vi.mocked(api.checkPaymentStatus).mockReturnValueOnce(
			new Promise((resolve) => {
				resolveCheck = resolve;
			})
		);
		const target = show(BillingTab, {});
		await vi.waitFor(() => expect(target.textContent).toContain(m.settings_payment_check()));
		[...target.querySelectorAll<HTMLButtonElement>('button')]
			.find((button) => button.textContent?.trim() === m.settings_payment_check())!
			.click();
		flushSync();
		expect(api.checkPaymentStatus).toHaveBeenCalledWith({ path: { payment_id: payment.id }, throwOnError: true });
		expect(target.textContent).toContain(m.settings_payment_checking());
		const settled: PaymentResponse = {
			...payment,
			status: 'succeeded',
			received_amount: payment.amount,
			recovery: { state: 'paid', can_check_status: false, action: null, action_url: null }
		};
		vi.mocked(api.getBillingOverview).mockResolvedValue({ ...overview, recent_payments: [settled] });
		resolveCheck(settled);
		await vi.waitFor(() => expect(target.textContent).toContain(m.settings_payment_paid()));
		expect(target.textContent).toContain(m.settings_payment_checked());
		expect(target.textContent).not.toContain(m.settings_payment_check());
		expect(api.subscribe).not.toHaveBeenCalled();
		expect(api.topupBalance).not.toHaveBeenCalled();
	});

	it('withholds financial facts and controls until the overview resolves, then enables a real cap edit', async () => {
		let resolve!: (value: BillingOverviewResponse) => void;
		vi.mocked(api.getBillingOverview).mockReturnValueOnce(
			new Promise((done) => {
				resolve = done;
			})
		);
		vi.mocked(api.getBillingOverview).mockResolvedValue(overview);
		vi.mocked(api.setSpendCap).mockResolvedValue(subscription);
		const target = show(BillingTab, {});
		expect(target.querySelector('[aria-label="' + mShared.aria_loading() + '"]')).not.toBeNull();
		expect(target.querySelector('[data-testid="billing-balance-card"]')).toBeNull();
		expect(target.querySelector('[role="switch"]')).toBeNull();
		expect(target.textContent).not.toContain(formatCostMinor(0, 'RUB', 2));
		expect(api.balanceRunway).not.toHaveBeenCalled();
		expect(api.getLegalEntityProfile).not.toHaveBeenCalled();
		resolve(overview);
		await vi.waitFor(() => expect(target.querySelector('#spend-cap-input')).not.toBeNull());
		expect(target.textContent).toContain(formatCostMinor(subscription.credit_balance, 'RUB', 2));
		const input = target.querySelector<HTMLInputElement>('#spend-cap-input')!;
		input.value = '100.49';
		input.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		[...target.querySelectorAll('button')]
			.find((button) => button.textContent?.trim() === m.billing_spend_cap_save())!
			.click();
		await vi.waitFor(() =>
			expect(api.setSpendCap).toHaveBeenCalledWith({ body: { spend_cap: 10049 }, throwOnError: true })
		);
	});

	it('tells a customer whose paid time is over that cancelling stops calls now and releases suspended numbers too', async () => {
		vi.mocked(api.getBillingOverview).mockResolvedValue({
			...overview,
			subscription: { ...subscription, status: 'past_due', current_period_end: '2026-09-05T12:00:00Z' },
			monthly_burn_minor: 0,
			cancel_is_immediate: true,
			numbers_released_by_cancel: 2
		});
		const target = show(BillingTab, {});
		await vi.waitFor(() =>
			expect(
				[...target.querySelectorAll('button')].find(
					(button) => button.textContent?.trim() === m.settings_cancelsubscription()
				)
			).toBeDefined()
		);
		[...target.querySelectorAll('button')]
			.find((button) => button.textContent?.trim() === m.settings_cancelsubscription())!
			.click();
		await vi.waitFor(() => expect(document.querySelector('[role="dialog"]')).not.toBeNull());
		const shown = document.querySelector('[role="dialog"]')!.textContent;

		expect(shown).toContain(m.settings_cancel_immediate_desc());
		expect(shown).toContain(m.settings_cancel_releases_numbers());
	});

	it('keeps a failed overview non-actionable and recovers through retry', async () => {
		vi.mocked(api.getBillingOverview).mockRejectedValueOnce(new Error('offline')).mockResolvedValue(overview);
		const target = show(BillingTab, {});
		await vi.waitFor(() => expect(target.textContent).toContain(mShared.common_retry()));
		expect(target.querySelector('[data-testid="billing-balance-card"]')).toBeNull();
		expect(target.querySelector('[role="switch"]')).toBeNull();
		expect(api.setSpendCap).not.toHaveBeenCalled();
		[...target.querySelectorAll('button')]
			.find((button) => button.textContent?.trim() === mShared.common_retry())!
			.click();
		await vi.waitFor(() => expect(target.querySelector('#spend-cap-input')).not.toBeNull());
		expect(api.getBillingOverview).toHaveBeenCalledTimes(2);
	});

	it('offers no spend-cap edit or wallet mutation when the resolved overview has no subscription', async () => {
		vi.mocked(api.getBillingOverview).mockResolvedValue({
			...overview,
			subscription: null,
			included_seconds_remaining: 0,
			can_subscribe: true,
			can_topup: false,
			can_change_plan: false,
			can_cancel: false
		});
		const target = show(BillingTab, {});
		await vi.waitFor(() => expect(target.querySelector('[data-testid="billing-balance-card"]')).not.toBeNull());
		expect(target.querySelector('#billing-spend-cap')).toBeNull();
		expect(target.querySelector('#spend-cap-input')).toBeNull();
		expect(target.querySelector('[data-testid="billing-topup-button"]')).toBeNull();
		expect(api.balanceRunway).not.toHaveBeenCalled();
		expect(api.setSpendCap).not.toHaveBeenCalled();
		expect(api.topupBalance).not.toHaveBeenCalled();
	});

	it('passes the resolved regional payment provider through the real billing tab', async () => {
		region.COUNTRY_CODE = 'BY';
		region.DEFAULT_CURRENCY = 'BYN';
		vi.mocked(api.getBillingOverview).mockResolvedValue({
			...overview,
			card_provider: 'bepaid',
			wire_invoice_term_days: 14,
			access_terminates_at: null,
			subscription: { ...subscription, payment_provider: 'bepaid', plan: { ...plan, currency: 'BYN' } }
		});
		vi.mocked(api.topupBalance).mockResolvedValue({ redirect_url: null, payment_id: 'topup', checkout_token: null });
		const target = show(BillingTab, {});
		await vi.waitFor(() => expect(target.querySelector('[data-testid="billing-topup-button"]')).not.toBeNull());
		target.querySelector<HTMLButtonElement>('[data-testid="billing-topup-button"]')!.click();
		await vi.waitFor(() => expect(document.querySelector('#topup-custom')).not.toBeNull());
		const input = document.querySelector<HTMLInputElement>('#topup-custom')!;
		input.value = '1234.56';
		input.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		document.querySelector<HTMLButtonElement>('[data-testid="billing-topup-submit"]')!.click();
		await vi.waitFor(() =>
			expect(api.topupBalance).toHaveBeenCalledWith(
				expect.objectContaining({
					body: expect.objectContaining({ amount: 123456, payment_provider: 'bepaid' })
				})
			)
		);
	});

	it.each([
		{ name: 'expired active', status: 'active', seconds: 0, admitted: false, blockedKey: 'billing_blocked_unpaid' },
		{ name: 'expired active with wallet', status: 'active', seconds: 0, admitted: true, blockedKey: null },
		{ name: 'active grace or hold', status: 'active', seconds: 174540, admitted: true, blockedKey: null },
		{ name: 'past-due grace', status: 'past_due', seconds: 174540, admitted: true, blockedKey: null },
		{
			name: 'spend-cap stop',
			status: 'active',
			seconds: 174540,
			admitted: false,
			blockedKey: 'billing_blocked_spend_cap'
		}
	] as const)(
		'renders the server allowance, independently of admission, for $name',
		async ({ status, seconds, admitted, blockedKey }) => {
			const walletOnly = seconds === 0 && admitted;
			const projected: BillingOverviewResponse = {
				...overview,
				subscription: {
					...subscription,
					status,
					current_period_end: '2026-09-01T12:00:00Z',
					credit_balance: walletOnly ? 500000 : 0
				},
				cycle_seconds_used: 5460,
				included_seconds_remaining: seconds,
				calls_admitted: admitted,
				calls_blocked_i18n_key: blockedKey
			};
			vi.mocked(api.getBillingOverview).mockResolvedValue(projected);
			const target = show(BillingTab, {});
			await vi.waitFor(() => expect(target.textContent).toContain(m.settings_plan_remaining()));
			const allowanceLabel = [...target.querySelectorAll('p')].find(
				(node) => node.textContent === m.settings_plan_remaining()
			)!;
			expect(allowanceLabel.nextElementSibling?.textContent?.trim()).toBe(formatNumber(seconds / 60));
			expect(allowanceLabel.parentElement?.textContent).toContain('Минуты обновятся');
			expect(allowanceLabel.parentElement?.textContent).not.toContain('Продление');

			const runway = deriveRunway({
				trial: null,
				subscription: projected.subscription,
				cycleSecondsUsed: projected.cycle_seconds_used!,
				includedSecondsRemaining: projected.included_seconds_remaining,
				monthlyBurnMinor: 0
			});
			const dashboard = show(RunwayCard, { runway, pending: false, blocked: !admitted, blockedKey });
			if (seconds > 0) {
				expect(dashboard.textContent).toContain(formatNumber(seconds / 60));
				expect(dashboard.textContent).not.toContain(m.dashboard_runway_past_due_balance());
			} else {
				expect(dashboard.textContent).toContain(m.dashboard_runway_title_balance());
				expect(dashboard.textContent).not.toContain(formatNumber(2909));
				expect(dashboard.textContent).not.toMatch(/израсходован|исчерпан/);
				if (walletOnly) {
					expect(dashboard.textContent).toContain(formatCostMinor(500000, plan.currency, 2));
					expect(dashboard.textContent).toContain('Звонки оплачиваются с баланса');
				}
			}
			expect(dashboard.querySelector('[data-testid="dashboard-runway-card"]')?.getAttribute('data-tone')).toBe(
				!admitted ? 'error' : status === 'past_due' ? 'warning' : 'muted'
			);
		}
	);
});

describe('admission banners', () => {
	const overview: BillingOverviewResponse = {
		subscription,
		included_seconds_remaining: 174540,
		included_seconds_total: 600000,
		recent_payments: [],
		card_provider: 'cloudpayments',
		wire_invoice_term_days: 14,
		access_terminates_at: null,
		calls_admitted: true,
		can_change_plan: true,
		can_cancel_scheduled_change: false,
		can_subscribe: false,
		can_topup: true,
		scheduled_change: null,
		can_cancel: true,
		can_resume: false,
		cancel_is_immediate: false,
		numbers_released_by_cancel: 0,
		usage_cycle_end: '2026-10-06T12:00:00Z'
	};
	it('describes admitted grace as available even with an empty wallet', () => {
		const target = show(BillingStatusBanner, {
			overview: { ...overview, subscription: { ...subscription, status: 'past_due', credit_balance: 0 } },
			runway: null,
			onTopupClick: vi.fn(),
			onResubscribeClick: vi.fn()
		});
		expect(target.querySelector('[data-kind="grace"]')).not.toBeNull();
		expect(target.textContent).toContain('Звонки пока работают');
		expect(target.textContent).not.toContain('остановлены');
	});
	it('uses the real anniversary date for a cap stop and does not ask for payment', () => {
		const target = show(BillingStatusBanner, {
			overview: { ...overview, calls_admitted: false, calls_blocked_i18n_key: 'billing_blocked_spend_cap' },
			runway: null,
			onTopupClick: vi.fn(),
			onResubscribeClick: vi.fn()
		});
		expect(target.textContent).toContain(formatDateShort(overview.usage_cycle_end!, true));
		expect(target.querySelector('a')?.getAttribute('href')).toBe('#billing-spend-cap');
		expect(target.textContent).not.toContain(m.settings_pay_subscription());
	});
	it('withholds another purchase while an unresolved bank payment is blocking calls', () => {
		const target = show(BillingStatusBanner, {
			overview: {
				...overview,
				calls_admitted: false,
				can_change_plan: false,
				can_subscribe: false,
				calls_blocked_i18n_key: 'billing_blocked_payment_pending'
			},
			runway: null,
			onTopupClick: vi.fn(),
			onResubscribeClick: vi.fn()
		});
		expect(target.querySelector('[data-kind="payment_pending"]')).not.toBeNull();
		expect(target.querySelector('[data-testid="billing-status-banner-cta"]')).toBeNull();
	});
});

describe('payment history', () => {
	const payment: PaymentResponse = {
		id: 'topup',
		amount: 123456,
		received_amount: 123456,
		refunded_amount: 20001,
		wallet_credit_minor: 123456,
		reconciliation_required: false,
		currency: 'BYN',
		status: 'succeeded',
		description: null,
		payment_provider: 'bepaid',
		provider_transaction_id: 'transaction',
		paid_at: DATE,
		workspace_id: 'workspace',
		subscription_id: 'subscription',
		plan_id: null,
		created_at: DATE
	};
	it('renders a linked top-up and refund exactly on desktop and mobile', () => {
		const target = show(PaymentHistoryCard, { recentPayments: [payment], isLoading: false });
		expect(target.textContent).not.toContain(m.settings_paymentpurpose_subscription());
		expect(target.querySelector('[data-testid="payment-reconciliation"]')).toBeNull();
		expect(target.textContent?.split(m.settings_paymentpurpose_topup())).toHaveLength(3);
		expect(target.textContent?.split(formatCostMinor(123456, 'BYN', 2))).toHaveLength(3);
		expect(
			target.textContent?.split(m.settings_payment_refunded({ amount: formatCostMinor(20001, 'BYN', 2) }))
		).toHaveLength(3);
	});
	it.each(['authentication_required', 'awaiting_confirmation'] as const)(
		'shows %s on both layouts without offering another payment',
		(state) => {
			const onCheckStatus = vi.fn();
			const target = show(PaymentHistoryCard, {
				recentPayments: [
					{
						...payment,
						status: 'pending',
						recovery: {
							state,
							can_check_status: true,
							action: null,
							action_url: null
						}
					}
				],
				isLoading: false,
				onCheckStatus
			});
			const label =
				state === 'authentication_required' ? m.settings_payment_authentication() : m.settings_payment_confirmation();
			expect(target.textContent?.split(label)).toHaveLength(3);
			expect(target.querySelectorAll('a')).toHaveLength(0);
			const checks = [...target.querySelectorAll<HTMLButtonElement>('button')].filter(
				(button) => button.textContent?.trim() === m.settings_payment_check()
			);
			expect(checks).toHaveLength(2);
			checks[0].click();
			expect(onCheckStatus).toHaveBeenCalledExactlyOnceWith(payment.id);
		}
	);
	it('reopens only the server-provided invoice for that attempt', () => {
		const invoiceUrl = 'https://business.tbank.ru/invoice/existing';
		const target = show(PaymentHistoryCard, {
			recentPayments: [
				{
					...payment,
					payment_provider: 'tbank_business',
					status: 'pending',
					recovery: {
						state: 'awaiting_payment',
						can_check_status: true,
						action: 'open_invoice',
						action_url: invoiceUrl
					}
				}
			],
			isLoading: false
		});
		const links = [...target.querySelectorAll<HTMLAnchorElement>('a')];
		expect(links).toHaveLength(2);
		for (const link of links) {
			expect(link.href).toBe(invoiceUrl);
			expect(link.textContent).toContain(m.settings_payment_invoice());
			expect(link.rel).toContain('noopener');
		}
	});
	it('gives mobile recovery a full-width row independent of the amount and date', () => {
		const target = show(PaymentHistoryCard, {
			recentPayments: (['declined', 'processing', 'authentication_required'] as const).map((state, index) => ({
				...payment,
				id: `mobile-${index}`,
				description: `mobile-${index}`,
				recovery: {
					state,
					can_check_status: true,
					action: null,
					action_url: null
				}
			})),
			isLoading: false,
			onCheckStatus: vi.fn()
		});
		for (const purpose of target.querySelectorAll('.md\\:hidden [title]')) {
			const recoveryRow = purpose.parentElement!;
			const layout = recoveryRow.parentElement!;
			expect(layout.classList.contains('grid')).toBe(true);
			expect(layout.classList.contains('min-w-0')).toBe(true);
			expect(recoveryRow.classList.contains('min-w-0')).toBe(true);
			expect(recoveryRow.classList.contains('items-end')).toBe(false);
			expect(layout.firstElementChild?.textContent).toContain(formatCostMinor(payment.amount, 'BYN', 2));
			expect(layout.firstElementChild?.textContent).toContain(formatDate(DATE));
			expect(recoveryRow.querySelector('button')?.textContent).toContain(m.settings_payment_check());
		}
		expect(target.querySelectorAll('.md\\:hidden [title]')).toHaveLength(3);
		expect(target.querySelectorAll('tbody tr')).toHaveLength(3);
	});
	it('sorts partial payments by the actual received amount shown', () => {
		const target = show(PaymentHistoryCard, {
			recentPayments: [
				{ ...payment, received_amount: 10000, refunded_amount: 0 },
				{
					...payment,
					id: 'plan-payment',
					plan_id: plan.id,
					subscription_id: null,
					amount: 50000,
					received_amount: 50000,
					refunded_amount: 0
				}
			],
			isLoading: false
		});
		const amountButton = [...target.querySelectorAll('th button')].find((b) =>
			b.textContent?.includes(m.settings_paymentamount())
		);
		amountButton!.dispatchEvent(new MouseEvent('click', { bubbles: true }));
		flushSync();
		const rows = [...target.querySelectorAll('tbody tr')];
		expect(rows[0].textContent).toContain(m.settings_paymentpurpose_topup());
		expect(rows[0].textContent).toContain(m.settings_payment_requested({ amount: formatCostMinor(123456, 'BYN', 2) }));
		expect(rows[1].textContent).toContain(m.settings_paymentpurpose_subscription());
	});
	it('shows a subscription receipt with a separate partial wallet allocation on both layouts', () => {
		const target = show(PaymentHistoryCard, {
			recentPayments: [
				{
					...payment,
					plan_id: plan.id,
					amount: 100000,
					received_amount: 123456,
					refunded_amount: 0,
					wallet_credit_minor: 23456
				}
			],
			isLoading: false
		});
		expect(target.textContent?.split(m.settings_paymentpurpose_subscription())).toHaveLength(3);
		expect(
			target.textContent?.split(m.settings_payment_balance_credit({ amount: formatCostMinor(23456, 'BYN', 2) }))
		).toHaveLength(3);
		expect(target.textContent?.split(formatCostMinor(123456, 'BYN', 2))).toHaveLength(3);
		expect(target.textContent).not.toContain(m.settings_paymentpurpose_topup());
	});
	it.each(['pending', 'failed'] as const)(
		'labels the request rather than inventing received cash for a %s payment under review',
		(status) => {
			const target = show(PaymentHistoryCard, {
				recentPayments: [
					{
						...payment,
						status,
						received_amount: null,
						refunded_amount: 0,
						wallet_credit_minor: 0,
						reconciliation_required: true
					}
				],
				isLoading: false
			});
			const notices = [...target.querySelectorAll('[data-testid="payment-reconciliation"]')];
			expect(notices).toHaveLength(2);
			for (const notice of notices) {
				expect(notice.parentElement?.querySelector(':scope > p')?.textContent?.trim()).toBe(
					m.settings_payment_requested({ amount: formatCostMinor(payment.amount, 'BYN', 2) })
				);
				expect(notice.parentElement?.textContent).not.toContain('Зачислено на баланс');
			}
		}
	);
	it.each([0, 23456])(
		'shows bank reconciliation without inventing wallet credit beyond %i minor units',
		(walletCredit) => {
			const target = show(PaymentHistoryCard, {
				recentPayments: [
					{
						...payment,
						plan_id: plan.id,
						amount: 100000,
						received_amount: 123456,
						refunded_amount: 0,
						wallet_credit_minor: walletCredit,
						reconciliation_required: true
					}
				],
				isLoading: false
			});
			const notices = [...target.querySelectorAll('[data-testid="payment-reconciliation"]')];
			expect(notices).toHaveLength(2);
			for (const notice of notices) {
				expect(notice.textContent).toContain('Проверяем банковский платёж');
				expect(notice.textContent).toContain(
					'Поступление по этому платежу требует ручной сверки. Если есть вопросы, напишите в поддержку.'
				);
				expect(notice.parentElement?.querySelector(':scope > p')?.textContent?.trim()).toBe(
					formatCostMinor(123456, 'BYN', 2)
				);
				if (walletCredit > 0) {
					expect(notice.parentElement?.textContent).toContain(
						m.settings_payment_balance_credit({ amount: formatCostMinor(walletCredit, 'BYN', 2) })
					);
				} else {
					expect(notice.parentElement?.textContent).not.toContain('Зачислено на баланс');
				}
			}
		}
	);
});

describe('archived tariff change', () => {
	it('shows archived status and old/new minute terms before consenting to a same-name tariff', async () => {
		const current = show(CurrentPlanCard, cardProps);
		expect(current.textContent).toContain(m.settings_plan_archived());
		const replacement = {
			...plan,
			id: 'tree-new',
			monthly_price: 1990000,
			included_minutes: 1000,
			price_per_extra_minute: 2200,
			is_active: true
		};
		vi.mocked(api.listPlans).mockResolvedValue([replacement]);
		vi.mocked(api.previewChangePlan).mockResolvedValue({
			direction: 'downgrade',
			applies_at: '2027-10-06T12:00:00Z',
			net_charge: 0,
			net_credit: 0,
			credit_for_remaining: 0,
			new_prorated_cost: 0,
			requires_topup: false,
			shortfall: 0,
			currency: 'RUB'
		});
		show(ChangePlanDialog, {
			open: true,
			currentPlan: plan,
			scheduledChange: null,
			subscriptionStatus: 'active',
			cancelAtPeriodEnd: false,
			canChangePlan: true,
			cardProvider: 'cloudpayments',
			onChanged: vi.fn()
		});
		await vi.waitFor(() => expect(document.querySelector('[role="dialog"] .surface')).not.toBeNull());
		expect(document.querySelector('[data-testid="archived-plan-notice"]')?.textContent).toContain(
			m.settings_changeplan_archived_notice()
		);
		[...document.querySelectorAll<HTMLButtonElement>('[role="dialog"] .surface button')]
			.find((button) => button.textContent?.trim() === m.settings_changeplan_select())!
			.click();
		await vi.waitFor(() => expect(document.querySelector('[data-testid="plan-change-scheduled"]')).not.toBeNull());
		const confirmation = document.querySelector('[role="dialog"]')!;
		for (const terms of [plan, replacement]) {
			expect(confirmation.textContent).toContain(
				m.settings_plan_terms({
					minutes: formatNumber(terms.included_minutes),
					rate: formatPriceMinor(terms.price_per_extra_minute, terms.currency)
				})
			);
		}
		expect(confirmation.textContent).toContain(m.settings_changeplan_archived_notice());
		expect(api.changePlan).not.toHaveBeenCalled();
		expect(api.subscribe).not.toHaveBeenCalled();
	});

	it('selects invoice tariffs with native radios without changing the subscription', async () => {
		vi.mocked(api.listPlans).mockResolvedValue([
			{ ...plan, id: 'one', is_active: true },
			{ ...plan, id: 'two', is_active: true }
		]);
		const target = show(PlanPickerList, { open: true, selectedPlanId: 'one' });
		await vi.waitFor(() => expect(target.querySelectorAll('input[type="radio"]')).toHaveLength(2));
		const radios = [...target.querySelectorAll<HTMLInputElement>('input[type="radio"]')];
		expect(radios.map((radio) => radio.checked)).toEqual([true, false]);
		expect(radios[0].name).toBe(radios[1].name);
		expect(radios[0].labels?.[0].textContent).toContain(plan.name);
		radios[1].click();
		flushSync();
		expect(radios.map((radio) => radio.checked)).toEqual([false, true]);
		expect(api.changePlan).not.toHaveBeenCalled();
		expect(api.subscribe).not.toHaveBeenCalled();
	});

	it('reserves coloured card outlines for the current contract, not website emphasis', async () => {
		const website = show(PricingTierCards, {});
		const cards = [...website.querySelectorAll('.surface')];
		expect(cards).toHaveLength(3);
		for (const card of cards) {
			expect(card.classList.contains('border-surface-border')).toBe(true);
			expect(card.classList.contains('border-primary/40')).toBe(false);
		}
		const actions = [...website.querySelectorAll('a[href="/register"]')];
		expect(actions).toHaveLength(3);
		expect(actions.map((action) => action.classList.contains('btn-default'))).toEqual([false, true, false]);
		const tracks = show(PartnerTrackCards, {});
		const projector = show(PartnerEarningsProjector, {});
		for (const target of [tracks, projector]) {
			const headings = [...target.querySelectorAll('h3')];
			expect(headings).toHaveLength(3);
			for (const heading of headings) {
				const card = heading.closest('.border');
				expect(card?.classList.contains('border-surface-border')).toBe(true);
				expect(card?.classList.contains('border-primary/40')).toBe(false);
			}
		}
		expect(projector.querySelectorAll('p.text-primary')).toHaveLength(1);

		vi.mocked(api.listPlans).mockResolvedValue([plan, { ...plan, id: 'sale-plan', tier: 'sprout', is_active: true }]);
		show(ChangePlanDialog, {
			open: true,
			currentPlan: plan,
			scheduledChange: null,
			subscriptionStatus: 'active',
			cancelAtPeriodEnd: false,
			canChangePlan: true,
			cardProvider: 'cloudpayments',
			onChanged: vi.fn()
		});
		await vi.waitFor(() => expect(document.querySelectorAll('[role="dialog"] .surface')).toHaveLength(2));
		const [current, available] = document.querySelectorAll('[role="dialog"] .surface');
		expect(current.classList.contains('border-primary/40')).toBe(true);
		expect(current.textContent).toContain(m.settings_changeplan_current());
		expect(
			[...current.querySelectorAll('button')].find(
				(button) => button.textContent?.trim() === m.settings_changeplan_current()
			)?.disabled
		).toBe(true);
		expect(available.classList.contains('border-surface-border')).toBe(true);
	});

	it.each(['RUB', 'BYN', 'KZT'] as const)(
		'shows the exact %s monthly price before choosing a tariff',
		async (currency) => {
			vi.mocked(api.listPlans).mockResolvedValue([{ ...plan, currency, id: 'sale-plan', is_active: true }]);
			show(ChangePlanDialog, {
				open: true,
				currentPlan: null,
				scheduledChange: null,
				subscriptionStatus: 'trialing',
				cancelAtPeriodEnd: false,
				canChangePlan: false,
				cardProvider: 'cloudpayments',
				onChanged: vi.fn()
			});
			await vi.waitFor(() => expect(document.body.textContent).toContain(m.settings_changeplan_select()));
			expect(document.body.textContent).toContain(formatCostMinor(plan.monthly_price, currency, 2));
			[...document.querySelectorAll<HTMLButtonElement>('button')]
				.find((button) => button.textContent?.trim() === m.settings_changeplan_select())!
				.click();
			flushSync();
		}
	);

	it('keeps confirmation disabled when the preview fails', async () => {
		vi.mocked(api.listPlans).mockResolvedValue([{ ...plan, id: 'sale-plan', is_active: true }]);
		vi.mocked(api.previewChangePlan).mockRejectedValue(new Error('quote unavailable'));
		show(ChangePlanDialog, {
			open: true,
			currentPlan: plan,
			scheduledChange: null,
			subscriptionStatus: 'active',
			cancelAtPeriodEnd: false,
			canChangePlan: true,
			cardProvider: 'cloudpayments',
			onChanged: vi.fn()
		});
		await vi.waitFor(() => expect(document.body.textContent).toContain(m.settings_changeplan_select()));
		[...document.querySelectorAll<HTMLButtonElement>('button')]
			.find((button) => button.textContent?.trim() === m.settings_changeplan_select())!
			.click();
		await vi.waitFor(() => expect(document.body.textContent).toContain(m.settings_changeplan_preview_failed()));
		const confirm = [...document.querySelectorAll<HTMLButtonElement>('button')].find(
			(button) => button.textContent?.trim() === mShared.common_confirm()
		)!;
		expect(confirm.disabled).toBe(true);
		confirm.click();
		expect(api.changePlan).not.toHaveBeenCalled();
		expect(toast.error).toHaveBeenCalledOnce();
	});

	it.each(['older-first', 'newer-first'])(
		'discards an older quote after selecting the same tariff again: %s',
		async (order) => {
			const pending: ((quote: PlanChangePreviewResponse) => void)[] = [];
			vi.mocked(api.listPlans).mockResolvedValue([{ ...plan, id: 'sale-plan', is_active: true }]);
			vi.mocked(api.previewChangePlan).mockImplementation(() => new Promise((resolve) => pending.push(resolve)));
			show(ChangePlanDialog, {
				open: true,
				currentPlan: plan,
				scheduledChange: null,
				subscriptionStatus: 'active',
				cancelAtPeriodEnd: false,
				canChangePlan: true,
				cardProvider: 'cloudpayments',
				onChanged: vi.fn()
			});
			await vi.waitFor(() => expect(document.body.textContent).toContain(m.settings_changeplan_select()));
			[...document.querySelectorAll<HTMLButtonElement>('button')]
				.find((button) => button.textContent?.trim() === m.settings_changeplan_select())!
				.click();
			await vi.waitFor(() => expect(pending).toHaveLength(1));
			[...document.querySelectorAll<HTMLButtonElement>('button')]
				.find((button) => button.textContent?.trim() === mShared.common_cancel())!
				.click();
			flushSync();
			[...document.querySelectorAll<HTMLButtonElement>('button')]
				.find((button) => button.textContent?.trim() === m.settings_changeplan_select())!
				.click();
			await vi.waitFor(() => expect(pending).toHaveLength(2));
			const quote: PlanChangePreviewResponse = {
				direction: 'upgrade',
				applies_at: null,
				net_charge: 55555,
				net_credit: 0,
				credit_for_remaining: 100000,
				new_prorated_cost: 155555,
				requires_topup: true,
				shortfall: 55555,
				currency: 'RUB'
			};
			const oldQuote = { ...quote, net_charge: 10001, new_prorated_cost: 110001, requires_topup: false, shortfall: 0 };
			if (order === 'older-first') {
				pending[0](oldQuote);
				await Promise.resolve();
				await Promise.resolve();
				flushSync();
				expect(document.querySelector('[data-testid="plan-change-quote"]')).toBeNull();
				expect(document.body.textContent).toContain(m.settings_changeplan_preview_loading());
				expect(
					[...document.querySelectorAll<HTMLButtonElement>('button')].find(
						(button) => button.textContent?.trim() === mShared.common_confirm()
					)?.disabled
				).toBe(true);
			}
			pending[1](quote);
			await vi.waitFor(() =>
				expect(document.querySelector('[data-testid="plan-change-quote"]')?.textContent).toContain(
					formatCostMinor(55555, 'RUB', 2)
				)
			);
			if (order === 'newer-first') pending[0](oldQuote);
			await Promise.resolve();
			await Promise.resolve();
			flushSync();
			expect(document.querySelector('[data-testid="plan-change-quote"]')?.textContent).toContain(
				formatCostMinor(55555, 'RUB', 2)
			);
			expect(
				[...document.querySelectorAll<HTMLButtonElement>('button')].find(
					(button) => button.textContent?.trim() === mShared.common_confirm()
				)?.disabled
			).toBe(true);
		}
	);

	it('tells a downgrading customer the current plan runs to the end of the paid period', async () => {
		const cheaper = {
			...plan,
			id: 'sprout-current',
			tier: 'sprout',
			is_active: true,
			monthly_price: 990000
		};
		vi.mocked(api.listPlans).mockResolvedValue([cheaper]);
		vi.mocked(api.previewChangePlan).mockResolvedValue({
			direction: 'downgrade',
			applies_at: '2027-10-06T12:00:00Z',
			net_charge: 0,
			net_credit: 100049,
			credit_for_remaining: 595049,
			new_prorated_cost: 495000,
			requires_topup: false,
			shortfall: 0,
			currency: 'RUB'
		});
		show(ChangePlanDialog, {
			open: true,
			currentPlan: plan,
			scheduledChange: null,
			subscriptionStatus: 'active',
			cancelAtPeriodEnd: false,
			canChangePlan: true,
			cardProvider: 'cloudpayments',
			onChanged: vi.fn()
		});
		await vi.waitFor(() => expect(document.body.textContent).toContain(m.settings_changeplan_select()));
		[...document.querySelectorAll<HTMLButtonElement>('button')]
			.find((button) => button.textContent?.trim() === m.settings_changeplan_select())!
			.click();
		await vi.waitFor(() => expect(document.querySelector('[data-testid="plan-change-scheduled"]')).not.toBeNull());
		expect(document.querySelector('[data-testid="plan-change-quote"]')).toBeNull();
		expect(document.body.textContent).toContain(
			m.settings_changeplan_preview_scheduled({ date: formatDateShort('2027-10-06T12:00:00Z', true) })
		);
		expect(document.body.textContent).not.toContain('зачислится на общий баланс');
		expect(
			[...document.querySelectorAll<HTMLButtonElement>('button')].find(
				(button) => button.textContent?.trim() === mShared.common_confirm()
			)?.disabled
		).toBe(false);
	});
	it.each(['active', 'past_due'] as const)(
		'checks out an expired %s subscription without requesting a proration quote',
		async (status) => {
			const salePlan = { ...plan, id: 'sale-plan', is_active: true };
			vi.mocked(api.listPlans).mockResolvedValue([salePlan]);
			vi.mocked(api.subscribe).mockResolvedValue({ redirect_url: null, payment_id: 'purchase', checkout_token: null });
			show(ChangePlanDialog, {
				open: true,
				currentPlan: plan,
				scheduledChange: null,
				subscriptionStatus: status,
				cancelAtPeriodEnd: false,
				canChangePlan: false,
				cardProvider: 'cloudpayments',
				onChanged: vi.fn()
			});
			await vi.waitFor(() => expect(document.body.textContent).toContain(m.settings_changeplan_select()));
			[...document.querySelectorAll('button')]
				.find((b) => b.textContent?.trim() === m.settings_changeplan_select())!
				.click();
			flushSync();
			const confirm = [...document.querySelectorAll('button')].find((b) =>
				b.textContent?.includes(m.settings_changeplan_pay({ amount: formatCostMinor(plan.monthly_price, 'RUB', 2) }))
			);
			expect(confirm).toBeDefined();
			confirm!.click();
			await vi.waitFor(() =>
				expect(api.subscribe).toHaveBeenCalledWith(
					expect.objectContaining({
						body: expect.objectContaining({ plan_id: salePlan.id })
					})
				)
			);
			expect(api.previewChangePlan).not.toHaveBeenCalled();
		}
	);
	it('quotes the prorated upgrade, the credit for the unused period and the exact shortfall', async () => {
		const salePlan = { ...plan, id: 'sale-plan', is_active: true, monthly_price: 3_990_000 };
		vi.mocked(api.listPlans).mockResolvedValue([salePlan]);
		vi.mocked(api.previewChangePlan).mockResolvedValue({
			direction: 'upgrade',
			applies_at: null,
			net_charge: 39_799_951,
			net_credit: 0,
			credit_for_remaining: 100049,
			new_prorated_cost: 39_900_000,
			requires_topup: true,
			shortfall: 39_299_951,
			currency: 'RUB'
		});
		show(ChangePlanDialog, {
			open: true,
			currentPlan: plan,
			scheduledChange: null,
			subscriptionStatus: 'active',
			cancelAtPeriodEnd: false,
			canChangePlan: true,
			cardProvider: 'cloudpayments',
			onChanged: vi.fn()
		});
		await vi.waitFor(() => expect(document.body.textContent).toContain(m.settings_changeplan_select()));
		const select = [...document.querySelectorAll('button')].find(
			(b) => b.textContent?.trim() === m.settings_changeplan_select()
		);
		select!.click();
		flushSync();
		await vi.waitFor(() => expect(document.querySelector('[data-testid="plan-change-quote"]')).not.toBeNull());
		expect(document.body.textContent).toContain(
			`${formatCostMinor(plan.monthly_price, 'RUB', 2)}${m.settings_permonth()}`
		);
		expect(document.body.textContent).toContain(formatCostMinor(100049, 'RUB', 2));
		expect(document.body.textContent).toContain(formatCostMinor(39_799_951, 'RUB', 2));
		expect(document.body.textContent).toContain(formatCostMinor(39_299_951, 'RUB', 2));
		expect(
			[...document.querySelectorAll('button')].find((b) => b.textContent?.trim() === mShared.common_confirm())?.disabled
		).toBe(true);
	});
});

describe('partner statements', () => {
	it('keeps every mobile commission, status and CSV reachable and shares sorting with desktop', async () => {
		const customers = Array.from({ length: 18 }, (_, index) => ({
			label: index === 0 ? 'Сеть семейных стоматологических клиник с очень длинным названием' : 'Клиника ' + index,
			share: 0.15,
			month_spend: 100000 + index * 2000,
			commission: 15000 + index * 300
		}));
		const stats: PartnerStatsResponse = {
			referral_code: 'mobile-audit',
			accrued: [
				{
					currency: 'RUB',
					tier: 'consultant',
					base_share: 0.1,
					active_mrr: 4500000,
					next_threshold: 10000000,
					retain_threshold: null,
					protected_until: null,
					gross_commission: customers.reduce((sum, customer) => sum + customer.commission, 0),
					bonus_expires_at: null,
					customers,
					unresolved_refunds: 0
				}
			],
			statements: Array.from({ length: 18 }, (_, index) => {
				const period = new Date(Date.UTC(2026, 8 - index, 1)).toISOString();
				return {
					period_start: period,
					period_key: period.slice(0, 7),
					currency: 'RUB',
					tier: 'consultant',
					gross_commission: 10000 + index,
					carry_in_minor: -1000,
					payable_minor: 9000 + index,
					status: index % 2 ? 'paid' : 'confirmed',
					paid_at: index % 2 ? DATE : null,
					paid_amount: index % 2 ? 9000 + index : null,
					customers
				};
			})
		};
		vi.mocked(api.getPartnerStats).mockResolvedValue(stats);
		const target = show(PartnerTab, {});
		await vi.waitFor(() => expect(target.querySelectorAll('[data-testid="partner-customer-card"]')).toHaveLength(18));
		const customerCards = () => [...target.querySelectorAll('[data-testid="partner-customer-card"]')];
		const statementCards = () => [...target.querySelectorAll('[data-testid="partner-statement-card"]')];
		expect(statementCards()).toHaveLength(18);
		for (let index = 0; index < 18; index++) {
			expect(customerCards()[index].textContent).toContain(formatCostMinor(customers[index].commission, 'RUB', 2));
			expect(statementCards()[index].textContent).toContain(
				formatCostMinor(stats.statements[index].payable_minor, 'RUB', 2)
			);
			expect(statementCards()[index].textContent).toContain(
				index % 2 ? m.partner_status_paid() : m.partner_status_confirmed()
			);
			const download = statementCards()[index].querySelector('button');
			expect(download?.getAttribute('aria-label')).toBe(m.partner_downloadcsv());
			expect(download?.textContent?.trim()).toBe('');
		}
		const sortControls = [...target.querySelectorAll<HTMLElement>('button[aria-haspopup="listbox"]')];
		expect(new Set(sortControls.map((control) => control.id)).size).toBe(2);
		for (const control of sortControls) expect(target.querySelector('label[for="' + control.id + '"]')).not.toBeNull();
		sortControls[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
		await vi.waitFor(() => expect(document.querySelector('[role="option"]')).not.toBeNull());
		[...document.querySelectorAll<HTMLElement>('[role="option"]')]
			.find((option) => option.textContent?.trim() === m.partner_col_commission() + ' ↓')!
			.dispatchEvent(new MouseEvent('pointerup', { bubbles: true, cancelable: true }));
		await vi.waitFor(() => expect(customerCards()[0].textContent).toContain(customers[17].label));
		expect(target.querySelector('tbody tr')?.textContent).toContain(customers[17].label);
		const periodSort = [...target.querySelectorAll<HTMLButtonElement>('th button')].find((button) =>
			button.textContent?.includes(m.partner_col_period())
		)!;
		periodSort.click();
		flushSync();
		expect(periodSort.closest('th')?.getAttribute('aria-sort')).toBe('descending');
		expect(statementCards()[0].textContent).toContain(formatCostMinor(9000, 'RUB', 2));
		periodSort.click();
		flushSync();
		expect(periodSort.closest('th')?.getAttribute('aria-sort')).toBe('ascending');
		expect(statementCards()[0].textContent).toContain(formatCostMinor(9017, 'RUB', 2));
		statementCards()[0].querySelector<HTMLButtonElement>('button')!.click();
		expect(downloadCsv).toHaveBeenLastCalledWith(
			'alloya-partner-statement-' + stats.statements[17].period_key + '-RUB.csv',
			expect.any(Array),
			expect.arrayContaining([[customers[0].label, '15%', '1000.00', '150.00']])
		);
	});
	it('exports the business month and sorts the displayed payable amount', async () => {
		vi.mocked(api.getPartnerStats).mockResolvedValue({
			referral_code: 'audit',
			accrued: [],
			statements: [
				{
					period_start: '2026-08-31T21:00:00Z',
					period_key: '2026-09',
					currency: 'RUB',
					tier: 'consultant',
					gross_commission: 10000,
					carry_in_minor: -8999,
					payable_minor: 1001,
					status: 'confirmed',
					paid_at: null,
					paid_amount: null,
					customers: []
				},
				{
					period_start: '2026-07-31T21:00:00Z',
					period_key: '2026-08',
					currency: 'RUB',
					tier: 'consultant',
					gross_commission: 5002,
					carry_in_minor: 0,
					payable_minor: 5002,
					status: 'confirmed',
					paid_at: null,
					paid_amount: null,
					customers: []
				}
			]
		});
		const target = show(PartnerTab, {});
		await vi.waitFor(() => expect(target.querySelectorAll('tbody tr')).toHaveLength(2));
		expect(target.textContent).toContain('сентябрь');
		const sort = [...target.querySelectorAll<HTMLButtonElement>('th button')].find((b) =>
			b.textContent?.includes(m.partner_col_payable())
		);
		sort!.click();
		flushSync();
		expect(target.querySelector('tbody tr')?.textContent).toContain(formatCostMinor(5002, 'RUB', 2));
		[...target.querySelectorAll('button')].find((b) => b.textContent?.includes(m.partner_downloadcsv()))!.click();
		expect(vi.mocked(downloadCsv).mock.calls[0][2][0]).toEqual([
			'2026-09',
			'RUB',
			'100.00',
			'-89.99',
			'10.01',
			m.partner_status_confirmed(),
			''
		]);
	});
});

describe('wallet and amount entry', () => {
	const profile: LegalEntityProfileResponse = {
		id: 'legal-profile',
		legal_form: 'ru_llc',
		entity_name:
			'Общество с ограниченной ответственностью «Семейная стоматология и диагностический центр на Академической»',
		tax_id: '7701234567',
		tax_id_kind: 'inn_ru_org',
		kpp: '770101001',
		ogrn: '1234567890123',
		legal_address: 'Москва, улица Академика Королёва, дом 123, корпус 4, помещение 567',
		contact_email: 'financial.department.long-address@example.invalid',
		contact_name: 'Александра Константиновна',
		contact_phone: '+74951234567',
		status: 'draft',
		invoice_requested_at: null,
		invoice_number: null,
		invoiced_at: null,
		invoice_pdf_url: null,
		invoice_cabinet_url: null,
		created_at: DATE,
		updated_at: DATE
	};

	it.each([
		['paid', 'Счёт оплачен. Текущее состояние подписки показано выше.'],
		[
			'invoiced',
			'Счёт выставлен для оплаты с расчётного счёта. Поступления и зачисления на баланс — в истории платежей ниже.'
		]
	] as const)(
		'keeps the historical %s invoice PDF and describes its status without promising active service',
		async (status, message) => {
			const pdfUrl = `https://documents.example.invalid/invoices/2025-${status}.pdf`;
			vi.mocked(api.getLegalEntityProfile).mockResolvedValue({
				...profile,
				status,
				invoice_number: `2025-${status}`,
				invoice_requested_at: '2025-01-01T12:00:00Z',
				invoiced_at: '2025-01-02T12:00:00Z',
				invoice_pdf_url: pdfUrl
			});
			const target = show(LegalEntityProfileCard, { canSubscribe: false });
			await vi.waitFor(() =>
				expect(target.querySelector<HTMLAnchorElement>('a[href="' + pdfUrl + '"]')).not.toBeNull()
			);
			const link = target.querySelector<HTMLAnchorElement>('a[href="' + pdfUrl + '"]')!;
			expect(link.textContent).toContain('Скачать PDF-счёт');
			expect(link.target).toBe('_blank');
			expect(link.relList.contains('noopener')).toBe(true);
			expect(link.parentElement?.textContent).toContain(`№ 2025-${status}`);
			expect(link.parentElement?.textContent).toContain(message);
			expect(link.parentElement?.textContent).not.toMatch(/подписка (активна|активирована)/i);
			expect(api.upsertLegalEntityProfile).not.toHaveBeenCalled();
		}
	);

	it('loads long owner requisites into editable values and renders server field errors', async () => {
		vi.mocked(api.getLegalEntityProfile).mockResolvedValue(profile);
		vi.mocked(api.upsertLegalEntityProfile).mockRejectedValueOnce(
			new ApiValidationError('Invalid fields', {
				tax_id: 'Проверьте ИНН организации',
				contact_email: 'Укажите почту для получения документов'
			})
		);
		const target = show(LegalEntityProfileCard, { canSubscribe: false });
		await vi.waitFor(() =>
			expect([...target.querySelectorAll<HTMLInputElement>('input')].map((input) => input.value)).toContain(
				profile.entity_name
			)
		);
		const inputs = [...target.querySelectorAll<HTMLInputElement>('input')];
		expect(inputs.map((input) => input.value)).toContain(profile.contact_email);
		expect(inputs.find((input) => input.value === profile.entity_name)?.disabled).toBe(false);
		target.querySelector('form')!.dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
		await vi.waitFor(() => expect(target.textContent).toContain('Проверьте ИНН организации'));
		expect(target.textContent).toContain('Укажите почту для получения документов');
		expect(api.upsertLegalEntityProfile).toHaveBeenCalledWith(
			expect.objectContaining({
				body: expect.objectContaining({
					entity_name: profile.entity_name,
					legal_form: 'ru_llc',
					contact_email: profile.contact_email
				})
			})
		);
		expect(target.querySelectorAll('[aria-invalid="true"]').length).toBeGreaterThanOrEqual(2);
	});

	it('does not fetch or edit legal requisites for a member', () => {
		fixtureAuth.activeRole = 'member';
		const target = show(LegalEntityProfileCard, { canSubscribe: false });
		expect(target.textContent).toContain(m.settings_legal_requires_owner());
		expect(target.querySelector('input')).toBeNull();
		expect(api.getLegalEntityProfile).not.toHaveBeenCalled();
	});
	it.each([
		['RU', true, true],
		['RU', false, false],
		['BY', true, false],
		['KZ', true, false]
	] as const)(
		'gates Russian purchase rails for %s with checkout permission %s',
		async (country, canSubscribe, visible) => {
			region.COUNTRY_CODE = country;
			vi.mocked(api.getLegalEntityProfile).mockResolvedValue(null);
			const target = show(LegalEntityProfileCard, { canSubscribe });
			await vi.waitFor(() => expect(api.getLegalEntityProfile).toHaveBeenCalled());
			const buttons = [...target.querySelectorAll('button')];
			expect(buttons.some((b) => b.textContent?.includes(m.settings_legal_request_invoice()))).toBe(visible);
			expect(buttons.some((b) => b.textContent?.includes(m.settings_sbp_button_label()))).toBe(visible);
		}
	);
	it('calls the runway rental-only and preserves fractional spend caps', async () => {
		vi.mocked(api.balanceRunway).mockResolvedValue({
			balance_minor: 500000,
			monthly_burn_minor: 21000,
			months_remaining: 23.8,
			days_remaining: 714
		});
		vi.mocked(api.setSpendCap).mockResolvedValue(subscription);
		const target = show(BalanceCard, {
			subscription,
			canTopup: true,
			rentalAtRisk: false,
			onReload: vi.fn(),
			onTopupClick: vi.fn()
		});
		await vi.waitFor(() => expect(target.textContent).toContain('714'));
		expect(target.textContent).toContain('Оценка только для аренды номеров');
		expect(target.textContent).toContain('продление подписки тоже расходуют этот баланс');
		const input = target.querySelector<HTMLInputElement>('#spend-cap-input')!;
		input.value = '100.49';
		input.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		[...target.querySelectorAll('button')].find((b) => b.textContent?.trim() === m.billing_spend_cap_save())!.click();
		await vi.waitFor(() =>
			expect(api.setSpendCap).toHaveBeenCalledWith({ body: { spend_cap: 10049 }, throwOnError: true })
		);
	});

	it.each([
		['RUB', '₽'],
		['BYN', 'р.'],
		['KZT', '₸']
	] as const)('quotes and submits fractional %s top-ups with currency label %s', async (currency, symbol) => {
		region.COUNTRY_CODE = currency === 'BYN' ? 'BY' : currency === 'KZT' ? 'KZ' : 'RU';
		region.DEFAULT_CURRENCY = currency;
		const provider = currency === 'BYN' ? 'bepaid' : 'cloudpayments';
		vi.mocked(api.topupBalance).mockResolvedValue({
			redirect_url: null,
			payment_id: 'payment',
			checkout_token: null
		});
		show(TopupDialog, { open: true, cardProvider: provider, currency, onReload: vi.fn() });
		await vi.waitFor(() => expect(document.querySelector('#topup-custom')).not.toBeNull());
		expect(document.querySelector('label[for="topup-custom"]')?.textContent).toBe(
			m.billing_topup_custom() + ' (' + symbol + ')'
		);
		if (currency !== 'RUB') expect(document.body.textContent).not.toContain(m.billing_topup_method_sbp());
		const input = document.querySelector<HTMLInputElement>('#topup-custom')!;
		input.value = '1234.56';
		input.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		document.querySelector<HTMLButtonElement>('[data-testid="billing-topup-submit"]')!.click();
		await vi.waitFor(() =>
			expect(api.topupBalance).toHaveBeenCalledWith(
				expect.objectContaining({ body: expect.objectContaining({ amount: 123456, payment_provider: provider }) })
			)
		);
		expect(toast.error).not.toHaveBeenCalledWith(mShared.common_saved());
	});
});

describe('phone rental lifecycle', () => {
	it('keeps complete suspended mobile identifiers and allows forwarding actions to wrap', () => {
		const phone = createMockPhoneNumber({
			source: 'byoc_forwarding',
			status: 'suspended',
			marketed_number: '+74951234567',
			phone_number: '+74950000001',
			monthly_fee_minor: 15537
		});
		const target = show(PhoneNumbers, { initialPhoneNumbers: [phone], initialAssistants: [] });
		const card = target.querySelector('[data-testid="phone-mobile-card"]')!;
		const identifier = [...card.querySelectorAll('p')].find(
			(paragraph) => paragraph.textContent === phone.marketed_number
		)!;
		expect(identifier.classList.contains('truncate')).toBe(false);
		expect(identifier.parentElement?.parentElement?.classList.contains('flex-wrap')).toBe(true);
		expect(card.textContent).toContain(phone.phone_number);
		const actions = card.querySelector('[data-testid="phone-mobile-actions"]')!;
		expect(actions.classList.contains('flex-wrap')).toBe(true);
		expect(actions.textContent).toContain(m.settings_phonefwd_showcode());
		expect(actions.querySelector('button[aria-label="' + mShared.common_edit() + '"]')).not.toBeNull();
		expect(actions.querySelector('button[aria-label="' + m.settings_phonebyoc_rotate_password() + '"]')).toBeNull();
	});
	it('shows rented and forwarding costs, charge dates and suspension deadlines on both layouts, but no fictional BYOC fee', () => {
		const numbers = [
			createMockPhoneNumber({
				id: 'rented',
				source: 'provider_rented',
				monthly_fee_minor: 21049,
				next_charged_at: '2026-10-06T12:00:00Z'
			}),
			createMockPhoneNumber({
				id: 'forwarded',
				source: 'byoc_forwarding',
				monthly_fee_minor: 15537,
				status: 'suspended',
				suspended_until: '2026-10-15T12:00:00Z'
			}),
			createMockPhoneNumber({ id: 'own-trunk', source: 'byoc_sip', monthly_fee_minor: 99999 })
		];
		const target = show(PhoneNumbers, { initialPhoneNumbers: numbers, initialAssistants: [] });
		expect(target.querySelectorAll('[data-testid="phone-rental-details"]')).toHaveLength(4);
		expect(target.textContent?.split(formatCostMinor(21049, 'RUB', 2))).toHaveLength(3);
		expect(target.textContent?.split(formatCostMinor(15537, 'RUB', 2))).toHaveLength(3);
		expect(target.textContent).not.toContain(formatCostMinor(99999, 'RUB', 2));
		expect(target.textContent?.match(/Пополните баланс до/g)).toHaveLength(2);
		expect(target.textContent?.match(/Следующее списание/g)).toHaveLength(2);
		const rotations = target.querySelectorAll<HTMLButtonElement>(
			'button[aria-label="' + m.settings_phonebyoc_rotate_password() + '"]'
		);
		expect(rotations).toHaveLength(2);
		for (const rotation of rotations) {
			expect(rotation.textContent?.trim()).toBe('');
			expect(rotation.disabled).toBe(false);
			expect([...rotation.classList]).toEqual(expect.arrayContaining(['h-9', 'w-9', 'pointer-coarse:h-11']));
		}
	});
});
