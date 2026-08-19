<script lang="ts">
	import { onMount } from 'svelte';
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	import { callCostLabel } from '$lib/i18n/lookups-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { getAnalyticsSummary, getBillingOverview, getCallsAnalytics } from '$lib/api/generated';
	import type {
		AnalyticsCallsResponse,
		AnalyticsSummary,
		PhoneNumberResponse,
		PhoneNumberStatusEnum
	} from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { PageHeader } from '$lib/components/ui/page-header';
	import { StatusBadge } from '$lib/components/ui/status-badge';
	import { Button } from '$lib/components/ui/button';
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { CallChart } from '$lib/components/ui/chart';
	import { SentimentBreakdown } from '$lib/components/ui/sentiment-breakdown';
	import { StatCard } from '$lib/components/ui/stat-card';
	import { RunwayCard } from '$lib/components/ui/runway-card';
	import {
		deriveRunway,
		formatDate,
		todayLocalISO,
		formatDuration,
		formatDurationLong,
		formatNumber
	} from '$lib/utils';
	import { auth } from '$lib/stores/auth.svelte';
	import { trial } from '$lib/stores/trial.svelte';
	import { plural } from '$lib/i18n/plural';
	import { CallDirection, PERIOD_DAYS, PERIOD_GRANULARITY, WorkspaceRole, type DashboardPeriod } from '$lib/constants';
	import { NoticeBanner } from '$lib/components/ui/notice-banner';
	import { SegmentedControl } from '$lib/components/ui/segmented-control';
	import { createResource } from '$lib/utils/resource.svelte';
	import { TitleFlourish } from '$lib/utils/title-flourish.svelte';
	import { liveWebSocket } from '$lib/stores/websocket.svelte';
	import { ArrowRight, Phone, CircleCheck, Clock, Users, Send, Inbox, TriangleAlert } from 'lucide-svelte';

	let { data } = $props();

	// Server load supplies the initial values; subsequent updates come from the
	// period switcher (`changePeriod`) and the live WebSocket — not from `data`.
	// svelte-ignore state_referenced_locally
	let period = $state<DashboardPeriod>(data.initialPeriod);
	// svelte-ignore state_referenced_locally
	let summary = $state<AnalyticsSummary | null>(data.summary);
	// svelte-ignore state_referenced_locally
	let callsData = $state<AnalyticsCallsResponse | null>(data.callsData);
	let totalAssistants = $derived(data.totalAssistants);
	let recentCalls = $derived(data.recentCalls);

	// svelte-ignore state_referenced_locally
	let phoneNumbers = $state<PhoneNumberResponse[]>(data.phoneNumbers);
	let activePhoneCount = $derived(phoneNumbers.filter((p) => p.status === 'active').length);
	let suspendedPhoneCount = $derived(phoneNumbers.filter((p) => p.status === 'suspended').length);

	// Situational greeting. Everything below is resolved client-side (viewer's local hour, not the workspace
	// timezone; localStorage for the "returning" + one-time "first call" signals), so SSR and the first client
	// render agree on the neutral time-of-day line and there's no hydration flip.
	let localHour = $state<number | null>(null);
	let isReturningToday = $state(false); // visited again the same calendar day
	let celebrateFirstCall = $state(false); // the workspace's first-ever answered call, shown once

	const firstName = $derived((auth.state.user?.name ?? '').trim().split(/\s+/)[0] ?? '');

	// morning/day/evening → a nominative greeting word; null = late night (no natural nominative night greeting in RU).
	function timeGreetingWord(hour: number | null): string | null {
		if (hour === null || (hour >= 12 && hour < 18)) return m.dashboard_greeting_day();
		if (hour >= 5 && hour < 12) return m.dashboard_greeting_morning();
		if (hour >= 18 && hour < 23) return m.dashboard_greeting_evening();
		return null;
	}

	// Priority: milestone > onboarding > returning-today > time-of-day. Each line is tied to a real state, so the
	// variety comes from the situation (and stays true), not from random cleverness.
	const greeting = $derived.by(() => {
		if (celebrateFirstCall)
			return firstName
				? m.dashboard_greeting_firstcall_named({ name: firstName })
				: m.dashboard_greeting_firstcall_plain();
		if (totalAssistants === 0)
			return firstName ? m.dashboard_greeting_newuser_named({ name: firstName }) : m.dashboard_greeting_newuser_plain();
		if (isReturningToday)
			return firstName
				? m.dashboard_greeting_returning_named({ name: firstName })
				: m.dashboard_greeting_returning_plain();
		const word = timeGreetingWord(localHour);
		if (word === null)
			return firstName
				? m.dashboard_greeting_latenight_named({ name: firstName })
				: m.dashboard_greeting_latenight_plain();
		return firstName
			? m.dashboard_greeting_named({ greeting: word, name: firstName })
			: m.dashboard_greeting_plain({ greeting: word });
	});

	// Outcome-framed subtitle from real metrics (reacts to the period selector); onboarding + warm zero-states.
	const summaryLine = $derived.by(() => {
		if (totalAssistants === 0) return m.dashboard_summary_newuser();
		const answered = summary?.completed_calls ?? 0;
		if (answered <= 0) return m.dashboard_summary_empty();
		const calls = `${formatNumber(answered)} ${plural(answered, { one: 'звонок', few: 'звонка', many: 'звонков', other: 'звонков' })}`;
		const minutes = Math.max(1, Math.round((summary?.total_duration ?? 0) / 60)); // whole minutes — seconds are noise in a headline
		return m.dashboard_summary_active({ calls, duration: formatDurationLong(minutes * 60) });
	});

	const flourish = new TitleFlourish();
	let flourishStarted = $state(false);
	let greetingHeight = $state(0); // measured wrapped-greeting height, so the header settles to the title without a jump
	const displayTitle = $derived(flourishStarted ? flourish.text : greeting); // live greeting until flourish begins on mount

	onMount(() => {
		localHour = new Date().getHours();
		let flourishSeen = false;
		try {
			const today = new Date().toDateString();
			isReturningToday = localStorage.getItem('alloya:dash:lastVisit') === today;
			localStorage.setItem('alloya:dash:lastVisit', today);
			if ((summary?.total_calls ?? 0) === 1) {
				celebrateFirstCall = localStorage.getItem('alloya:dash:firstCall') !== '1';
			}
			if ((summary?.total_calls ?? 0) > 0) localStorage.setItem('alloya:dash:firstCall', '1');
			flourishSeen = sessionStorage.getItem('alloya:dash:flourished') === '1'; // play once per tab session, not every in-session nav
			sessionStorage.setItem('alloya:dash:flourished', '1');
		} catch {
			// storage disabled (private mode) — greeting just falls back to the time-of-day line, no harm
		}
		if (flourishSeen) flourish.settle(m.dashboard_title());
		else flourish.begin(greeting, m.dashboard_title());
		flourishStarted = true;

		const offPhoneStatus = liveWebSocket.on('phone_status_changed', (event) => {
			phoneNumbers = phoneNumbers.map((p) =>
				p.id === event.phone_id ? { ...p, status: event.status as PhoneNumberStatusEnum } : p
			);
		});

		return () => {
			flourish.stop();
			offPhoneStatus();
		};
	});

	const periodSegments = $derived([
		{ id: 'week', label: m.dashboard_period_week() },
		{ id: 'month', label: m.dashboard_period_month() },
		{ id: 'quarter', label: m.dashboard_period_quarter() },
		{ id: 'year', label: m.dashboard_period_year() }
	]);

	const periodLabel = $derived(
		period === 'week'
			? m.dashboard_period_week_label()
			: period === 'month'
				? m.dashboard_period_month_label()
				: period === 'quarter'
					? m.dashboard_period_quarter_label()
					: m.dashboard_period_year_label()
	);

	const periodFetch = createResource(
		async () => {
			const requested = period;
			const endDate = todayLocalISO();
			const startDate = todayLocalISO(PERIOD_DAYS[requested]);
			const [summaryRes, callsRes] = await Promise.all([
				getAnalyticsSummary({
					query: { start_date: startDate, end_date: endDate },
					throwOnError: true
				}),
				getCallsAnalytics({
					query: { start_date: startDate, end_date: endDate, granularity: PERIOD_GRANULARITY[requested] },
					throwOnError: true
				})
			]);
			if (requested !== period) return;
			summary = summaryRes;
			callsData = callsRes;
		},
		{ onError: () => m.errors_loadingdata() }
	);

	$effect(() => {
		if (periodFetch.error) toast.error(periodFetch.error);
	});

	async function changePeriod(next: DashboardPeriod) {
		if (next === period) return;
		period = next;
		await periodFetch.run();
	}

	const successPct = $derived(formatNumber(summary?.success_rate ?? 0, 1));

	const billingOverview = createResource(() => getBillingOverview({ throwOnError: true }));
	let billingRequested = false;
	$effect(() => {
		if (billingRequested || auth.activeRole !== WorkspaceRole.OWNER) return;
		billingRequested = true;
		void billingOverview.run();
	});

	const runway = $derived(
		deriveRunway({
			trial: trial.state.summary,
			subscription: billingOverview.data?.subscription ?? null,
			periodSecondsUsed: billingOverview.data?.period_seconds_used ?? 0,
			monthlyBurnMinor: billingOverview.data?.monthly_burn_minor ?? 0
		})
	);

	const callsBlocked = $derived(billingOverview.data?.calls_admitted === false);
	const callsBlockedKey = $derived(billingOverview.data?.calls_blocked_i18n_key ?? null);

	const billingSettled = $derived(billingOverview.data !== null || billingOverview.error !== '');
	const trialSettled = $derived(trial.state.lastFetchedAt !== null || trial.state.error !== null);
	const runwayPending = $derived(auth.activeRole === WorkspaceRole.OWNER && (!billingSettled || !trialSettled));
</script>

<DashboardPageMeta title={m.dashboard_title()} />

<div class="space-y-6">
	<!-- Page-level period selector drives all data below — stat cards, KPI row, and chart stay in sync. -->
	<PageHeader title={m.dashboard_title()} description={summaryLine}>
		{#snippet titleContent()}
			<!-- Sizer measures the wrapped greeting height; min-block-size transitions it down to the title height at the
			     end so a 2-line mobile greeting settles smoothly to «Сводка» instead of jumping the page in one frame. -->
			<span
				class="duration-slow grid transition-[min-block-size] ease-out"
				style:min-block-size="{flourish.running ? greetingHeight : 0}px"
			>
				{#if flourish.running}
					<span bind:clientHeight={greetingHeight} class="invisible col-start-1 row-start-1" aria-hidden="true"
						>{greeting}</span
					>
				{/if}
				<span class="col-start-1 row-start-1"
					>{displayTitle}{#if flourish.caret}<span
							class="bg-primary/70 animate-caret-blink ml-1 inline-block h-[0.8em] w-[3px] translate-y-[0.06em] rounded-full"
							aria-hidden="true"
						></span>{/if}</span
				>
			</span>
		{/snippet}
		{#snippet actions()}
			<SegmentedControl
				segments={periodSegments}
				value={period}
				onchange={(id) => changePeriod(id as DashboardPeriod)}
				disabled={periodFetch.isPending}
				class="w-full sm:w-auto"
			/>
		{/snippet}
	</PageHeader>

	{#if suspendedPhoneCount > 0}
		<NoticeBanner
			variant="warning"
			icon={TriangleAlert}
			title={m.dashboard_suspendedphones_title({ count: suspendedPhoneCount })}
		>
			{m.dashboard_suspendedphones_description()}
			{#snippet actions()}
				<Button size="sm" variant="outline" href="/dashboard/numbers">
					{m.dashboard_suspendedphones_view()}
				</Button>
				<Button size="sm" href="/dashboard/settings?tab=billing">
					{m.dashboard_suspendedphones_topup()}
				</Button>
			{/snippet}
		</NoticeBanner>
	{/if}

	<!-- Runway first: how much is left to spend before the service stops -->
	<RunwayCard {runway} pending={runwayPending} blocked={callsBlocked} blockedKey={callsBlockedKey} />

	<!-- Period-aware primary stats -->
	<div class="grid gap-4 @xl:grid-cols-2 @4xl:grid-cols-3">
		<StatCard title={m.dashboard_totalcalls()} icon={Phone}>
			{#snippet value()}{summary?.total_calls ?? 0}{/snippet}
			{#snippet subtitle()}<p class="text-muted-foreground text-xs">{periodLabel}</p>{/snippet}
		</StatCard>

		<StatCard title={m.dashboard_successrate()} icon={CircleCheck}>
			{#snippet value()}{successPct}%{/snippet}
			{#snippet subtitle()}<p class="text-muted-foreground text-xs">
					{m.dashboard_completed_count({ count: summary?.completed_calls ?? 0 })}, {m.dashboard_error_count({
						count: summary?.error_calls ?? 0
					})}
				</p>{/snippet}
		</StatCard>

		<StatCard title={m.dashboard_totalduration()} icon={Clock}>
			{#snippet value()}{formatDuration(summary?.total_duration ?? 0)}{/snippet}
			{#snippet subtitle()}<p class="text-muted-foreground text-xs">
					{m.dashboard_avgpercall({ value: formatDuration(summary?.avg_duration ?? 0) })}
				</p>{/snippet}
		</StatCard>
	</div>

	<!-- KPI row: things that don't change with period (current state) -->
	<div class="grid gap-4 @2xl:grid-cols-2">
		<StatCard title={m.dashboard_totalassistants()} icon={Users}>
			{#snippet value()}{totalAssistants}{/snippet}
			{#snippet subtitle()}<a
					href="/dashboard/assistants"
					data-sveltekit-preload-data="hover"
					class="text-muted-foreground hover:text-primary inline-flex items-center gap-1 text-xs transition-colors"
					>{m.dashboard_manageassistants()}<ArrowRight class="h-3 w-3" /></a
				>{/snippet}
		</StatCard>

		<StatCard title={m.dashboard_activephones()} icon={Phone}>
			{#snippet value()}{activePhoneCount}{/snippet}
			{#snippet subtitle()}<a
					href="/dashboard/numbers"
					data-sveltekit-preload-data="hover"
					class="text-muted-foreground hover:text-primary inline-flex items-center gap-1 text-xs transition-colors"
					>{m.dashboard_managephones()}<ArrowRight class="h-3 w-3" /></a
				>{/snippet}
		</StatCard>
	</div>

	<!-- Chart + Sentiment for the same period -->
	<div
		class={periodFetch.isPending
			? 'pointer-events-none grid gap-4 opacity-50 transition-opacity @4xl:grid-cols-3'
			: 'grid gap-4 transition-opacity @4xl:grid-cols-3'}
	>
		<Card class="@4xl:col-span-2">
			<CardHeader>
				<CardTitle>{m.dashboard_callactivity()}</CardTitle>
				<CardDescription>{m.dashboard_callactivitydesc()}</CardDescription>
			</CardHeader>
			<CardContent>
				<CallChart data={callsData?.items ?? []} granularity={PERIOD_GRANULARITY[period]} />
			</CardContent>
		</Card>

		{#if summary?.sentiment}
			<SentimentBreakdown sentiment={summary.sentiment} />
		{/if}
	</div>

	<!-- Recent calls (live, period-agnostic) -->
	<Card>
		<CardHeader class="flex flex-row items-center justify-between">
			<div>
				<CardTitle>{m.dashboard_recentcalls()}</CardTitle>
				<CardDescription>{m.dashboard_recentcallsdesc()}</CardDescription>
			</div>
			<Button variant="outline" href="/dashboard/calls" data-sveltekit-preload-data="hover">{m.common_viewall()}</Button
			>
		</CardHeader>
		<CardContent>
			{#if recentCalls.length === 0}
				<div class="py-8 text-center">
					<div class="bg-primary/10 mx-auto mb-4 flex h-16 w-16 items-center justify-center rounded-full">
						<Phone class="text-primary h-8 w-8" />
					</div>
					<h3 class="text-foreground text-lg font-semibold">{m.dashboard_nocallsyet()}</h3>
					<p class="text-muted-foreground mx-auto mt-1 max-w-sm">
						{m.dashboard_nocallsdescription()}
					</p>
					<div class="mt-4 flex justify-center gap-3">
						<Button variant="outline" href="/dashboard/assistants">{m.dashboard_createfirstassistant()}</Button>
						<Button href="/dashboard/calls">{m.dashboard_makefirstcall()}</Button>
					</div>
				</div>
			{:else}
				<div class="space-y-3">
					{#each recentCalls as call (call.id)}
						<a
							href="/dashboard/calls/{call.id}"
							class="row-interactive flex items-center justify-between rounded-lg border p-3"
						>
							<div class="flex items-center gap-3">
								<div class="bg-muted flex h-9 w-9 items-center justify-center rounded-full">
									{#if call.direction === CallDirection.OUTGOING}
										<Send class="text-success-700 h-4 w-4" />
									{:else}
										<Inbox class="text-info-700 h-4 w-4" />
									{/if}
								</div>
								<div>
									<p class="text-sm font-medium">{call.called_number}</p>
									<p class="text-muted-foreground text-xs">
										{formatDate(call.created_at, 'short')}
									</p>
								</div>
							</div>
							<div class="flex items-center gap-3">
								<span class="text-muted-foreground text-xs">
									{call.duration ? formatDuration(call.duration) : '-'}
								</span>
								{#if typeof call.billed_cost === 'number'}
									<span class="text-muted-foreground text-xs">{callCostLabel(call.billed_cost, call.currency)}</span>
								{/if}
								<StatusBadge kind="call" status={call.status} />
							</div>
						</a>
					{/each}
				</div>
			{/if}
		</CardContent>
	</Card>
</div>
