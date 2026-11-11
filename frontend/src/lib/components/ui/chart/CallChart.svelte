<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { formatChartLabel, formatChartTooltip } from '#lib/utils/index.js';
	import { Tooltip } from '#lib/components/ui/tooltip/index.js';
	import type { ChartGranularity } from '#lib/constants.js';
	import type { AnalyticsCallsItem } from '#lib/api/generated/index.js';

	interface Props {
		data: AnalyticsCallsItem[];
		granularity?: ChartGranularity;
	}

	let { data, granularity = 'day' }: Props = $props();

	let activeTooltip: string | null = $state(null);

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

<div class="w-full [contain:inline-size]">
	{#if data.length === 0}
		<div class="text-muted-foreground py-8 text-center">
			<p>{m.dashboard_nocalldata()}</p>
		</div>
	{:else if totalCalls === 0}
		<div class="text-muted-foreground py-8 text-center">
			<p>{m.dashboard_nocallsinperiod()}</p>
		</div>
	{:else}
		<div class="mb-6 flex items-center justify-end text-sm">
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

		<div class="scrollbar-thin overflow-x-auto">
			<div
				class="relative px-1 py-1 pointer-coarse:min-w-(--plot-width)"
				style:--plot-width="{chartData.length * 44 + 8}px"
			>
				<div
					class="pointer-events-none absolute inset-x-1 top-1 flex flex-col justify-between"
					style:height="{chartHeight}px"
				>
					{#each [0, 1, 2, 3] as n (n)}
						<div class="border-muted-foreground/10 w-full border-t border-dashed"></div>
					{/each}
				</div>

				<div class="relative flex items-end justify-around" style:height="{chartHeight}px">
					{#each chartData as day, i (day.date)}
						{@const barHeightPx = day.calls > 0 ? Math.max((day.calls / maxCount) * chartHeight, 16) : 0}
						{@const otherCount = Math.max(day.calls - day.completed - day.errors, 0)}
						{@const isActive = activeTooltip === day.date}

						<div class="relative flex min-w-0 flex-1 flex-col items-center justify-end">
							<Tooltip
								bind:open={
									() => activeTooltip === day.date,
									(open) => {
										if (open) activeTooltip = day.date;
										else if (activeTooltip === day.date) activeTooltip = null;
									}
								}
								toggleOnTap
								ignoreNonKeyboardFocus
							>
								{#snippet content()}
									<div class="font-semibold">{day.fullDate}</div>
									<div>{m.common_calls_count({ count: day.calls })}</div>
									{#if day.completed > 0}<div class="text-success-700">
											{m.dashboard_completed_count({ count: day.completed })}
										</div>{/if}
									{#if day.errors > 0}<div class="text-error-700">
											{m.dashboard_error_count({ count: day.errors })}
										</div>{/if}
									{#if otherCount > 0}<div>{m.dashboard_chart_other()}: {otherCount}</div>{/if}
								{/snippet}
								{#snippet trigger({ props })}
									<button
										{...props}
										type="button"
										class="focus-visible:ring-ring duration-fast relative flex min-h-4 w-full origin-bottom cursor-pointer touch-manipulation flex-col items-center justify-end rounded-sm transition-opacity hover:opacity-80 focus-visible:ring-2 focus-visible:outline-none pointer-coarse:min-h-11"
										onclick={(event) => {
											if (event.detail === 0) activeTooltip = isActive ? null : day.date;
										}}
										aria-label={m.dashboard_chartbar_aria({
											count: day.calls,
											date: day.fullDate
										})}
										aria-expanded={isActive}
										style:--delay="{i * 60}ms"
									>
										{#if day.calls > 0}
											<div
												class="flex w-1.5 origin-bottom [animation:var(--animate-grow-up)] flex-col gap-0.5 [animation-delay:var(--delay,0ms)] sm:w-2 lg:w-2.5"
												style:height="{barHeightPx}px"
											>
												{#if day.completed > 0}<div
														class="bg-chart-2 rounded-full"
														style:flex-grow={day.completed}
													></div>{/if}
												{#if day.errors > 0}<div
														class="bg-destructive rounded-full"
														style:flex-grow={day.errors}
													></div>{/if}
												{#if otherCount > 0}<div
														class="bg-muted-foreground/50 rounded-full"
														style:flex-grow={otherCount}
													></div>{/if}
											</div>
										{:else}
											<span class="bg-muted-foreground/20 h-1 w-1 rounded-full"></span>
										{/if}
									</button>
								{/snippet}
							</Tooltip>
						</div>
					{/each}
				</div>

				<div class="text-muted-foreground mt-4 flex justify-around text-xs font-medium">
					{#each chartData as day (day.date)}
						<span class="min-w-0 flex-1 text-center whitespace-nowrap" title={day.fullDate}>{day.label}</span>
					{/each}
				</div>
			</div>
		</div>
	{/if}
</div>
