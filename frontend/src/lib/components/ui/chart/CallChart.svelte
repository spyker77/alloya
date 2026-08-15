<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { formatChartLabel, formatChartTooltip } from '$lib/utils';
	import type { ChartGranularity } from '$lib/constants';
	import type { AnalyticsCallsItem } from '$lib/api/generated';

	interface Props {
		data: AnalyticsCallsItem[];
		granularity?: ChartGranularity;
	}

	let { data, granularity = 'day' }: Props = $props();

	let activeTooltip: string | null = $state(null);

	function toggleTooltip(dateStr: string) {
		activeTooltip = activeTooltip === dateStr ? null : dateStr;
	}

	function closeTooltip() {
		activeTooltip = null;
	}

	function handleKeydown(event: KeyboardEvent) {
		if (event.key === 'Escape' && activeTooltip !== null) {
			event.stopPropagation();
			closeTooltip();
		}
	}

	function tooltipId(date: string): string {
		return `callchart-tooltip-${date}`;
	}

	function pickLabelStride(count: number): number {
		if (count <= 7) return 1;
		if (count <= 14) return 2;
		return Math.ceil(count / 5);
	}

	const chartData = $derived.by(() => {
		const stride = pickLabelStride(data.length);
		return data.map((item, index) => ({
			...item,
			label: index % stride === 0 ? formatChartLabel(item.date, granularity, data.length) : '',
			fullDate: formatChartTooltip(item.date, granularity)
		}));
	});
	const maxCount = $derived(Math.max(...chartData.map((d) => d.calls), 1));
	const totalCalls = $derived(chartData.reduce((acc, d) => acc + d.calls, 0));
	const otherTotal = $derived(chartData.reduce((acc, d) => acc + Math.max(d.calls - d.completed - d.errors, 0), 0));

	const chartHeight = 140;
</script>

<div class="w-full">
	{#if data.length === 0}
		<div class="text-muted-foreground py-8 text-center">
			<p>{m.dashboard_nocalldata()}</p>
		</div>
	{:else if totalCalls === 0}
		<div class="text-muted-foreground py-8 text-center">
			<p>{m.dashboard_nocallsinperiod()}</p>
		</div>
	{:else}
		<!-- Legend -->
		<div class="mb-6 flex items-center justify-between text-sm">
			<span class="text-muted-foreground text-xs font-medium tracking-wide">
				{m.common_calls_count({ count: totalCalls })}
			</span>
			<div class="flex items-center gap-4">
				<div class="flex items-center gap-2">
					<div class="bg-chart-2 h-2 w-2 rounded-full"></div>
					<span class="text-muted-foreground text-xs">{m.dashboard_completed()}</span>
				</div>
				<div class="flex items-center gap-2">
					<div class="bg-destructive h-2 w-2 rounded-full"></div>
					<span class="text-muted-foreground text-xs">{m.dashboard_error()}</span>
				</div>
				{#if otherTotal > 0}
					<div class="flex items-center gap-2">
						<div class="bg-muted-foreground/50 h-2 w-2 rounded-full"></div>
						<span class="text-muted-foreground text-xs">{m.dashboard_chart_other()}</span>
					</div>
				{/if}
			</div>
		</div>

		<!-- Chart area -->
		<!-- svelte-ignore a11y_no_static_element_interactions -->
		<div class="relative" onclick={closeTooltip} onkeydown={handleKeydown}>
			<!-- Horizontal reference lines -->
			<div class="pointer-events-none absolute inset-0 flex flex-col justify-between" style:height="{chartHeight}px">
				{#each [0, 1, 2, 3] as n (n)}
					<div class="border-muted-foreground/10 w-full border-t border-dashed"></div>
				{/each}
			</div>

			<!-- Bars -->
			<div class="relative flex items-end justify-around" style:height="{chartHeight}px">
				{#each chartData as day, i (day.date)}
					{@const barHeightPx = day.calls > 0 ? Math.max((day.calls / maxCount) * chartHeight, 16) : 0}
					{@const completedPx = day.calls > 0 ? (day.completed / day.calls) * barHeightPx : 0}
					{@const errorPx = day.calls > 0 ? (day.errors / day.calls) * barHeightPx : 0}
					{@const otherCount = Math.max(day.calls - day.completed - day.errors, 0)}
					{@const otherPx = Math.max(barHeightPx - completedPx - errorPx, 0)}
					{@const isActive = activeTooltip === day.date}

					<div class="group relative flex min-w-0 flex-1 flex-col items-center justify-end">
						{#if day.calls > 0}
							<button
								type="button"
								class="focus-visible:ring-ring duration-fast relative flex w-full origin-bottom cursor-pointer touch-manipulation flex-col items-center justify-end gap-0.5 rounded-sm transition-transform ease-out hover:scale-110 focus-visible:ring-2 focus-visible:outline-none"
								onclick={(e) => {
									e.stopPropagation();
									toggleTooltip(day.date);
								}}
								aria-label={m.dashboard_chartbar_aria({
									count: day.calls,
									date: day.fullDate
								})}
								aria-describedby={tooltipId(day.date)}
								aria-expanded={isActive}
								style:--delay="{i * 60}ms"
							>
								<!-- Completed segment - pill shape -->
								{#if day.completed > 0}
									<div
										class="bg-chart-2 w-1.5 origin-bottom [animation:var(--animate-grow-up)] rounded-full [animation-delay:var(--delay,0ms)] sm:w-2 lg:w-2.5"
										style:height="{completedPx}px"
									></div>
								{/if}

								<!-- Error segment - pill shape -->
								{#if day.errors > 0}
									<div
										class="bg-destructive w-1.5 origin-bottom [animation:var(--animate-grow-up)] rounded-full [animation-delay:var(--delay,0ms)] sm:w-2 lg:w-2.5"
										style:height="{errorPx}px"
									></div>
								{/if}

								<!-- Everything not completed and not failed: queued, scheduled, cancelled, rejected -->
								{#if otherCount > 0}
									<div
										class="bg-muted-foreground/50 w-1.5 origin-bottom [animation:var(--animate-grow-up)] rounded-full [animation-delay:var(--delay,0ms)] sm:w-2 lg:w-2.5"
										style:height="{otherPx}px"
									></div>
								{/if}
							</button>
						{:else}
							<!-- Empty day indicator -->
							<div class="bg-muted-foreground/20 h-1 w-1 rounded-full"></div>
						{/if}

						<!-- Tooltip -->
						<div
							id={tooltipId(day.date)}
							role="tooltip"
							class="glass border-border duration-fast shadow-soft-lg pointer-events-none absolute -top-16 left-1/2 z-20 -translate-x-1/2 rounded-lg border px-3 py-2 text-xs whitespace-nowrap transition-[opacity,transform]"
							class:opacity-0={!isActive}
							class:translate-y-1={!isActive}
							class:opacity-100={isActive}
							class:translate-y-0={isActive}
							class:group-hover:opacity-100={!activeTooltip}
							class:group-hover:translate-y-0={!activeTooltip}
						>
							<div
								class="glass border-border absolute -bottom-1 left-1/2 h-2 w-2 -translate-x-1/2 rotate-45 border-r border-b"
							></div>
							<div class="font-semibold">
								{m.common_calls_count({ count: day.calls })}
							</div>
							{#if day.completed > 0}
								<div class="text-success-700 mt-0.5">{day.completed} {m.dashboard_completed().toLowerCase()}</div>
							{/if}
							{#if day.errors > 0}
								<div class="text-error-700 mt-0.5">{day.errors} {m.dashboard_error().toLowerCase()}</div>
							{/if}
							{#if otherCount > 0}
								<div class="text-muted-foreground mt-0.5">
									{otherCount}
									{m.dashboard_chart_other().toLowerCase()}
								</div>
							{/if}
						</div>
					</div>
				{/each}
			</div>
		</div>

		<!-- X-axis labels -->
		<div class="text-muted-foreground mt-4 flex justify-around text-xs font-medium">
			{#each chartData as day (day.date)}
				<span class="group relative min-w-0 flex-1 cursor-default text-center whitespace-nowrap">
					{day.label}
					<span
						class="glass border-border duration-fast shadow-soft pointer-events-none absolute -top-8 left-1/2 z-10 -translate-x-1/2 rounded-sm border px-2 py-1 text-xs whitespace-nowrap opacity-0 transition-opacity group-hover:opacity-100"
					>
						{day.fullDate}
					</span>
				</span>
			{/each}
		</div>
	{/if}
</div>
