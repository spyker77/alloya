<script lang="ts">
	import { onMount } from 'svelte';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	import { callCostLabel } from '#lib/i18n/lookups-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { getAnalyticsSummary, getBillingOverview, getCallsAnalytics } from '#lib/api/generated/index.js';
	import type { PhoneNumberResponse, PhoneNumberStatusEnum } from '#lib/api/generated/index.js';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { PageHeader } from '#lib/components/ui/page-header/index.js';
	import { SectionEmpty } from '#lib/components/ui/empty-state/index.js';
	import { StatusBadge } from '#lib/components/ui/status-badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import DashboardPageMeta from '#lib/components/DashboardPageMeta.svelte';
	import { CallChart } from '#lib/components/ui/chart/index.js';
	import { SentimentBreakdown } from '#lib/components/ui/sentiment-breakdown/index.js';
	import { StatCard } from '#lib/components/ui/stat-card/index.js';
	import { RunwayCard } from '#lib/components/ui/runway-card/index.js';
	import {
		callCounterparty,
		deriveRunway,
		formatDate,
		formatDuration,
		formatDurationLong,
		formatNumber,
		todayLocalISO
	} from '#lib/utils/index.js';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { trial } from '#lib/stores/trial.svelte.js';
	import { plural } from '#lib/i18n/plural.js';
	import {
		CallDirection,
		PERIOD_DAYS,
		PERIOD_GRANULARITY,
		PhoneNumberStatus,
		WorkspaceRole,
		type DashboardPeriod
	} from '#lib/constants.js';
	import { NoticeBanner } from '#lib/components/ui/notice-banner/index.js';
	import { SegmentedControl } from '#lib/components/ui/segmented-control/index.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { TitleFlourish } from '#lib/utils/title-flourish.svelte.js';
	import { liveWebSocket } from '#lib/stores/websocket.svelte.js';
	import { ArrowRight, Phone, CircleCheck, Clock, Users, Send, Inbox, TriangleAlert } from '@lucide/svelte';

	let { data } = $props();

	let requestedPeriod: DashboardPeriod;
	const periodFetch = createResource(
		async (signal) => {
			const requested = requestedPeriod;
			const endDate = todayLocalISO();
			const startDate = todayLocalISO(PERIOD_DAYS[requested]);
			const [summaryRes, callsRes] = await Promise.all([
				getAnalyticsSummary({
					query: { start_date: startDate, end_date: endDate },
					signal,
					throwOnError: true
				}),
				getCallsAnalytics({
					query: { start_date: startDate, end_date: endDate, granularity: PERIOD_GRANULARITY[requested] },
					signal,
					throwOnError: true
				})
			]);
			return { period: requested, summary: summaryRes, chart: callsRes };
		},
		{ onError: () => m.errors_loadingdata(), toast: true }
	);

	const period = $derived(periodFetch.data?.period ?? data.initialPeriod);
	const summary = $derived(periodFetch.data?.summary ?? data.summary);
	const callsData = $derived(periodFetch.data?.chart ?? data.callsData);
	let totalAssistants = $derived(data.totalAssistants);
	let recentCalls = $derived(data.recentCalls);
	const showFirstStep = $derived(
		recentCalls.length === 0 && auth.activeRole !== null && auth.activeRole !== WorkspaceRole.VIEWER
	);

	// svelte-ignore state_referenced_locally
	let phoneNumbers = $state<PhoneNumberResponse[]>(data.phoneNumbers);
	let activePhoneCount = $derived(phoneNumbers.filter((p) => p.status === PhoneNumberStatus.ACTIVE).length);
	let suspendedPhoneCount = $derived(phoneNumbers.filter((p) => p.status === PhoneNumberStatus.SUSPENDED).length);

	let localHour = $state<number | null>(null);
	let isReturningToday = $state(false);
	let celebrateFirstCall = $state(false);

	const firstName = $derived((auth.state.user?.name ?? '').trim().split(/\s+/)[0] ?? '');

	function timeGreetingWord(hour: number | null): string | null {
		if (hour === null || (hour >= 12 && hour < 18)) return m.dashboard_greeting_day();
		if (hour >= 5 && hour < 12) return m.dashboard_greeting_morning();
		if (hour >= 18 && hour < 23) return m.dashboard_greeting_evening();
		return null;
	}

	const greeting = $derived.by(() => {
		if (celebrateFirstCall)
			return firstName
				? m.dashboard_greeting_firstcall_named({ name: firstName })
				: m.dashboard_greeting_firstcall_plain();
		if (totalAssistants === 0 && recentCalls.length === 0)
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

	const summaryLine = $derived.by(() => {
		if (showFirstStep) return totalAssistants === 0 ? m.dashboard_summary_firsthire() : m.dashboard_summary_firsttest();
		const answered = summary?.completed_calls ?? 0;
		if (answered <= 0) return m.dashboard_summary_empty();
		const calls = `${formatNumber(answered)} ${plural(answered, { one: 'звонок', few: 'звонка', many: 'звонков', other: 'звонков' })}`;
		const minutes = Math.max(1, Math.round((summary?.total_duration ?? 0) / 60)); // whole minutes — seconds are noise in a headline
		return m.dashboard_summary_active({ calls, duration: formatDurationLong(minutes * 60) });
	});

	const flourish = new TitleFlourish();
	let flourishStarted = $state(false);
	let greetingHeight = $state(0);
	const displayTitle = $derived(flourishStarted ? flourish.text : greeting);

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
			flourishSeen = sessionStorage.getItem('alloya:dash:flourished') === '1';
			sessionStorage.setItem('alloya:dash:flourished', '1');
		} catch {}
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
			periodFetch.reset();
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

	async function changePeriod(next: DashboardPeriod) {
		if (next === period && !periodFetch.isLoading) return;
		requestedPeriod = next;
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
			cycleSecondsUsed: billingOverview.data?.cycle_seconds_used ?? 0,
			includedSecondsRemaining: billingOverview.data?.included_seconds_remaining ?? 0,
			includedSecondsTotal: billingOverview.data?.included_seconds_total ?? 0,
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
	<PageHeader title={m.dashboard_title()} description={summaryLine} actionLayout="stack" class="flex-wrap">
		{#snippet titleContent()}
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
			{#if showFirstStep}
				{#if totalAssistants === 0}
					<Button href="/dashboard/assistants/new">{m.assistants_hire()}</Button>
				{:else if data.onlyAssistantId}
					<Button href="/dashboard/assistants/{data.onlyAssistantId}">{m.assistants_profile()}</Button>
				{:else}
					<Button href="/dashboard/assistants">{m.dashboard_chooseassistant()}</Button>
				{/if}
			{/if}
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

	<RunwayCard {runway} pending={runwayPending} blocked={callsBlocked} blockedKey={callsBlockedKey} />

	<div class="grid gap-4 @xl:grid-cols-2 @4xl:grid-cols-3" aria-busy={periodFetch.isLoading}>
		<StatCard title={m.dashboard_totalcalls()} icon={Phone}>
			{#snippet value()}{summary?.total_calls ?? 0}{/snippet}
			{#snippet subtitle()}<p class="text-muted-foreground text-xs">{periodLabel}</p>{/snippet}
		</StatCard>

		<StatCard title={m.dashboard_completed_share()} icon={CircleCheck}>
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
				<SectionEmpty icon={Phone} title={m.dashboard_nocallsyet()} />
			{:else}
				<div class="space-y-3">
					{#each recentCalls as call (call.id)}
						<a
							href="/dashboard/calls/{call.id}"
							class="row-interactive flex items-center justify-between gap-3 rounded-lg border p-3"
						>
							<div class="flex min-w-0 items-center gap-3">
								<div class="bg-muted flex h-9 w-9 shrink-0 items-center justify-center rounded-full">
									{#if call.direction === CallDirection.OUTGOING}
										<Send class="text-success-700 h-4 w-4" />
									{:else}
										<Inbox class="text-info-700 h-4 w-4" />
									{/if}
								</div>
								<div class="min-w-0">
									<p class="text-sm font-medium wrap-anywhere">{callCounterparty(call)}</p>
									<p class="text-muted-foreground text-xs">
										<span class="whitespace-nowrap">{formatDate(call.created_at, 'short')}</span>
										{#if typeof call.duration === 'number'}
											<span class="whitespace-nowrap">
												<span class="sr-only">, </span><span aria-hidden="true">·</span>
												<span class="tabular-nums">{formatDuration(call.duration)}</span>
											</span>
										{/if}
										{#if typeof call.billed_cost === 'number'}
											<span class="whitespace-nowrap">
												<span class="sr-only">, </span><span aria-hidden="true">·</span>
												<span class="tabular-nums">{callCostLabel(call.billed_cost, call.currency)}</span>
											</span>
										{/if}
									</p>
								</div>
							</div>
							<div class="shrink-0">
								<StatusBadge kind="call" status={call.status} />
							</div>
						</a>
					{/each}
				</div>
			{/if}
		</CardContent>
	</Card>
</div>
