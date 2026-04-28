<script lang="ts">
	import { onMount } from 'svelte';
	import * as m from '$lib/i18n/messages';
	import { callStatusLabel } from '$lib/i18n/lookups.js';
	import { getAnalyticsSummary, getCallsAnalytics } from '$lib/api/generated';
	import type {
		AnalyticsCallsResponse,
		AnalyticsSummary,
		PhoneNumberResponse,
		PhoneNumberStatusEnum
	} from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Badge } from '$lib/components/ui/badge';
	import { Button } from '$lib/components/ui/button';
	import { CallChart } from '$lib/components/ui/chart';
	import { SentimentBreakdown } from '$lib/components/ui/sentiment-breakdown';
	import { StatCard } from '$lib/components/ui/stat-card';
	import { formatCostMinor, formatDate, formatDateISO, formatDuration, formatNumber } from '$lib/utils';
	import {
		getStatusBadgeVariant,
		CallDirection,
		PERIOD_DAYS,
		PERIOD_GRANULARITY,
		type DashboardPeriod
	} from '$lib/constants';
	import { Alert } from '$lib/components/ui/alert';
	import { SegmentedControl } from '$lib/components/ui/segmented-control';
	import { liveWebSocket } from '$lib/stores/websocket.svelte';
	import { Phone, CircleCheck, Clock, CreditCard, Users, CircleAlert, Send, Inbox, AlertTriangle } from 'lucide-svelte';

	let { data } = $props();

	// All period-aware state derives from the single ``period`` selection.
	// Stat cards, KPI row, and the chart all reflect the chosen window.
	// ``data.x`` is read once to seed; subsequent updates come from
	// ``changePeriod`` and the live WS handler, not from loader re-runs.
	/* svelte-ignore state_referenced_locally */
	let period = $state<DashboardPeriod>(data.initialPeriod);
	/* svelte-ignore state_referenced_locally */
	let summary = $state<AnalyticsSummary | null>(data.summary);
	/* svelte-ignore state_referenced_locally */
	let callsData = $state<AnalyticsCallsResponse | null>(data.callsData);
	let totalAssistants = $derived(data.totalAssistants);
	let recentCalls = $derived(data.recentCalls);
	let isFetching = $state(false);
	let error = $state('');

	// Live phone-number state — seeded from the loader, kept in sync via the
	// ``phone_status_changed`` event that ``revive_suspended_phones`` and the
	// renewal cron both publish.
	/* svelte-ignore state_referenced_locally */
	let phoneNumbers = $state<PhoneNumberResponse[]>(data.phoneNumbers);
	let activePhoneCount = $derived(phoneNumbers.filter((p) => p.status === 'active').length);
	let suspendedPhoneCount = $derived(phoneNumbers.filter((p) => p.status === 'suspended').length);

	onMount(() =>
		liveWebSocket.on('phone_status_changed', (event) => {
			phoneNumbers = phoneNumbers.map((p) =>
				p.id === event.phone_id ? { ...p, status: event.status as PhoneNumberStatusEnum } : p
			);
		})
	);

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
		if (next === period || isFetching) return;
		period = next;
		isFetching = true;
		try {
			const endDate = formatDateISO(new Date());
			const startDate = formatDateISO(new Date(Date.now() - PERIOD_DAYS[next] * 24 * 60 * 60 * 1000));
			const [summaryRes, callsRes] = await Promise.all([
				getAnalyticsSummary({
					query: { start_date: startDate, end_date: endDate },
					throwOnError: true
				}),
				getCallsAnalytics({
					query: { start_date: startDate, end_date: endDate, granularity: PERIOD_GRANULARITY[next] },
					throwOnError: true
				})
			]);
			summary = summaryRes;
			callsData = callsRes;
		} catch (err) {
			console.error('Failed to fetch dashboard data:', err);
			toast.error(m.errors_loadingdata());
		} finally {
			isFetching = false;
		}
	}

	const errorRate = $derived(
		(summary?.total_calls ?? 0) > 0 ? Math.round(((summary?.error_calls ?? 0) / (summary?.total_calls ?? 1)) * 100) : 0
	);
	const successPct = $derived(formatNumber(summary?.success_rate ?? 0, 1));
</script>

<div class="space-y-6">
	<!-- Header with page-level period selector. All data below derives from
	     this one control — stat cards, KPI row, and chart all stay in sync. -->
	<div class="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
		<div>
			<h1 class="text-3xl font-bold tracking-tight text-balance">{m.dashboard_title()}</h1>
			<p class="text-muted-foreground text-pretty">{m.dashboard_subtitle()}</p>
		</div>
		<SegmentedControl
			segments={periodSegments}
			value={period}
			onchange={(id) => changePeriod(id as DashboardPeriod)}
			class="w-full sm:w-auto"
		/>
	</div>

	{#if error}
		<Alert variant="error">{error}</Alert>
	{/if}

	{#if suspendedPhoneCount > 0}
		<!-- Auto-revive banner — flips back to ACTIVE the moment the wallet
		     goes positive (see ``revive_suspended_phones`` + the
		     ``phone_status_changed`` WS event), so this banner self-clears. -->
		<Alert variant="warning" icon={AlertTriangle}>
			<div class="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
				<div>
					<p class="text-foreground font-medium">{m.dashboard_suspendedphones_title({ count: suspendedPhoneCount })}</p>
					<p class="text-muted-foreground text-xs">{m.dashboard_suspendedphones_description()}</p>
				</div>
				<div class="flex shrink-0 gap-2">
					<Button size="sm" variant="outline" href="/dashboard/settings?tab=phone-numbers">
						{m.dashboard_suspendedphones_view()}
					</Button>
					<Button size="sm" href="/dashboard/settings?tab=billing">
						{m.dashboard_suspendedphones_topup()}
					</Button>
				</div>
			</div>
		</Alert>
	{/if}

	<!-- Period-aware primary stats -->
	<div class="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
		<StatCard title={m.dashboard_totalcalls()} icon={Phone}>
			{#snippet value()}{summary?.total_calls ?? 0}{/snippet}
			{#snippet subtitle()}<p class="text-muted-foreground text-xs">{periodLabel}</p>{/snippet}
		</StatCard>

		<StatCard title={m.dashboard_successrate()} icon={CircleCheck}>
			{#snippet value()}{successPct}%{/snippet}
			{#snippet subtitle()}<p class="text-muted-foreground text-xs">
					{m.dashboard_completedCount({ count: summary?.completed_calls ?? 0 })}, {m.dashboard_errorCount({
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

		<StatCard title={m.dashboard_totalcost()} icon={CreditCard}>
			{#snippet value()}{formatCostMinor(summary?.total_cost, summary?.currency)}{/snippet}
			{#snippet subtitle()}<p class="text-muted-foreground text-xs">
					{m.dashboard_avgpercall({ value: formatCostMinor(summary?.avg_cost, summary?.currency) })}
				</p>{/snippet}
		</StatCard>
	</div>

	<!-- KPI row: things that don't change with period (current state) -->
	<div class="grid gap-4 md:grid-cols-3">
		<StatCard title={m.dashboard_totalassistants()} icon={Users}>
			{#snippet value()}{totalAssistants}{/snippet}
			{#snippet subtitle()}<a
					href="/dashboard/assistants"
					data-sveltekit-preload-data="hover"
					class="text-muted-foreground hover:text-primary block text-xs transition-colors"
					>{m.dashboard_manageassistants()}</a
				>{/snippet}
		</StatCard>

		<StatCard title={m.dashboard_activephones()} icon={Phone}>
			{#snippet value()}{activePhoneCount}{/snippet}
			{#snippet subtitle()}<a
					href="/dashboard/settings?tab=phone-numbers"
					data-sveltekit-preload-data="hover"
					class="text-muted-foreground hover:text-primary block text-xs transition-colors"
					>{m.dashboard_managephones()}</a
				>{/snippet}
		</StatCard>

		<StatCard title={m.dashboard_errorrate()} icon={CircleAlert}>
			{#snippet value()}<span class={errorRate > 0 ? 'text-error' : ''}>{errorRate}%</span>{/snippet}
			{#snippet subtitle()}<p class="text-muted-foreground text-xs">
					{m.dashboard_failedcalls({ count: summary?.error_calls ?? 0 })}
				</p>{/snippet}
		</StatCard>
	</div>

	<!-- Chart + Sentiment for the same period -->
	<div class="grid gap-4 lg:grid-cols-3">
		<Card class="lg:col-span-2">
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
										<Send class="text-success h-4 w-4" />
									{:else}
										<Inbox class="text-info h-4 w-4" />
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
								{#if call.billed_cost}
									<span class="text-muted-foreground text-xs">{formatCostMinor(call.billed_cost, call.currency)}</span>
								{/if}
								<Badge variant={getStatusBadgeVariant(call.status)}>{callStatusLabel(call.status)}</Badge>
							</div>
						</a>
					{/each}
				</div>
			{/if}
		</CardContent>
	</Card>
</div>
