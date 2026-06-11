<script lang="ts">
	import * as m from '$lib/i18n/messages-dashboard';
	import type { AnalyticsSummary } from '$lib/api/generated';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { SectionEmpty } from '$lib/components/ui/empty-state';
	import { Spinner } from '$lib/components/ui/spinner';
	import { StatCard } from '$lib/components/ui/stat-card';
	import { CircleCheck, Clock, CreditCard, Phone } from 'lucide-svelte';
	import { formatCostMinor, formatDuration } from '$lib/utils';

	interface Props {
		usageSummary: AnalyticsSummary | null;
		isLoading: boolean;
	}

	let { usageSummary, isLoading }: Props = $props();
</script>

{#if isLoading}
	<Card>
		<CardContent>
			<div class="flex items-center justify-center py-12">
				<Spinner size="lg" />
			</div>
		</CardContent>
	</Card>
{:else if usageSummary}
	<div class="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
		<StatCard title={m.settings_totalcalls()} icon={Phone}>
			{#snippet value()}{usageSummary?.total_calls ?? 0}{/snippet}
		</StatCard>

		<StatCard title={m.settings_totalduration()} icon={Clock}>
			{#snippet value()}{formatDuration(usageSummary?.total_duration ?? 0)}{/snippet}
		</StatCard>

		<StatCard title={m.settings_successrate()} icon={CircleCheck}>
			{#snippet value()}{Math.round(usageSummary?.success_rate ?? 0)}%{/snippet}
		</StatCard>

		<StatCard title={m.settings_totalcost()} icon={CreditCard}>
			{#snippet value()}{formatCostMinor(usageSummary?.total_cost, usageSummary?.currency)}{/snippet}
		</StatCard>
	</div>

	<!-- Usage Details -->
	<Card>
		<CardHeader>
			<CardTitle>{m.settings_usagedetails()}</CardTitle>
			<CardDescription>{m.settings_usageoverviewdesc()}</CardDescription>
		</CardHeader>
		<CardContent>
			<div class="grid gap-4 md:grid-cols-2">
				<div class="flex items-center justify-between py-2">
					<span class="text-muted-foreground">{m.settings_completedcalls()}</span>
					<span class="font-medium">{usageSummary.completed_calls}</span>
				</div>
				<div class="flex items-center justify-between py-2">
					<span class="text-muted-foreground">{m.settings_errorcalls()}</span>
					<span class="font-medium">{usageSummary.error_calls}</span>
				</div>
				<div class="flex items-center justify-between py-2">
					<span class="text-muted-foreground">{m.settings_avgduration()}</span>
					<span class="font-medium">{formatDuration(Math.round(usageSummary.avg_duration))}</span>
				</div>
				<div class="flex items-center justify-between py-2">
					<span class="text-muted-foreground">{m.settings_avgcost()}</span>
					<span class="font-medium">{formatCostMinor(usageSummary.avg_cost, usageSummary.currency)}</span>
				</div>
			</div>
		</CardContent>
	</Card>
{:else}
	<Card>
		<CardHeader>
			<CardTitle>{m.settings_usageoverview()}</CardTitle>
		</CardHeader>
		<CardContent>
			<SectionEmpty icon={CreditCard} title={m.settings_nousagedata()} description={m.settings_nousagedatadesc()} />
		</CardContent>
	</Card>
{/if}
