<script lang="ts">
	import { getLocale } from '$lib/i18n/runtime';
	import { DatePicker } from 'bits-ui';
	import { CalendarDateTime, getLocalTimeZone, today } from '@internationalized/date';
	import type { DateValue } from '@internationalized/date';
	import { cn } from '$lib/utils';
	import { inputVariants } from '$lib/components/ui/control-variants';
	import { CalendarIcon, ChevronLeft, ChevronRight } from 'lucide-svelte';

	interface Props {
		value?: string;
		placeholder?: string;
		disabled?: boolean;
		id?: string;
		invalid?: boolean;
		'aria-describedby'?: string;
		onchange?: (value: string) => void;
		class?: string;
	}

	let {
		value = $bindable(''),
		placeholder = '',
		disabled = false,
		id,
		invalid = false,
		'aria-describedby': ariaDescribedby,
		onchange,
		class: className
	}: Props = $props();

	const currentLocale = $derived(getLocale());
	const tz = getLocalTimeZone();

	// Minimum date: today (can't schedule in the past)
	const minValue = $derived.by(() => {
		const t = today(tz);
		return new CalendarDateTime(t.year, t.month, t.day, 0, 0);
	});

	// Stored UTC instant → the viewer's LOCAL wall-clock for display (local getters, not UTC).
	// Handles "2026-02-15T09:00", "2026-02-15T09:00:00Z", "2026-02-15T09:00:00+00:00".
	function parseValue(iso: string): CalendarDateTime | undefined {
		if (!iso) return undefined;
		try {
			const d = new Date(iso);
			if (isNaN(d.getTime())) return undefined;
			return new CalendarDateTime(d.getFullYear(), d.getMonth() + 1, d.getDate(), d.getHours(), d.getMinutes());
		} catch {
			return undefined;
		}
	}

	// The viewer's LOCAL wall-clock pick → a real UTC instant (offset applied via Date), so the backend gets an
	// aware instant — never a bare local time mislabelled 'Z'. new Date(y,m,d,…) interprets the parts as local.
	function toISOString(date: DateValue): string {
		if (!date) return '';
		const d = date as CalendarDateTime;
		return new Date(d.year, d.month - 1, d.day, d.hour, d.minute).toISOString();
	}

	const dateValue = $derived(parseValue(value));

	function handleValueChange(newValue: DateValue | undefined) {
		if (!newValue) {
			value = '';
			onchange?.('');
			return;
		}
		const iso = toISOString(newValue);
		value = iso;
		onchange?.(iso);
	}

	// Format the display value using Intl for locale-aware rendering
	const displayValue = $derived.by(() => {
		if (!dateValue) return '';
		try {
			const date = new Date(dateValue.year, dateValue.month - 1, dateValue.day, dateValue.hour, dateValue.minute);
			return new Intl.DateTimeFormat(currentLocale, {
				year: 'numeric',
				month: 'short',
				day: 'numeric',
				hour: '2-digit',
				minute: '2-digit'
			}).format(date);
		} catch {
			return value;
		}
	});

	const weekStartsOn: 0 | 1 = 1;
</script>

<DatePicker.Root
	value={dateValue}
	onValueChange={handleValueChange}
	{disabled}
	granularity="minute"
	locale={currentLocale}
	weekdayFormat="short"
	fixedWeeks={true}
	{weekStartsOn}
	{minValue}
	closeOnDateSelect={false}
>
	<DatePicker.Trigger
		{id}
		aria-invalid={invalid || undefined}
		aria-describedby={ariaDescribedby}
		class={cn(
			inputVariants({ invalid }),
			'text-foreground cursor-pointer items-center justify-between transition-colors',
			className
		)}
	>
		<span class={cn('truncate', !displayValue && 'text-muted-foreground')}>
			{displayValue || placeholder}
		</span>
		<CalendarIcon class="text-muted-foreground h-4 w-4 shrink-0" />
	</DatePicker.Trigger>

	<DatePicker.Portal>
		<DatePicker.Content
			class="glass text-popover-foreground border-border shadow-soft-lg z-(--z-floating) rounded-xl border p-4"
			sideOffset={4}
		>
			<DatePicker.Calendar>
				{#snippet children({ months, weekdays })}
					<DatePicker.Header class="flex items-center justify-between pb-3">
						<DatePicker.PrevButton
							data-pressable
							class="hover:bg-muted inline-flex h-8 w-8 cursor-pointer items-center justify-center rounded-md transition-colors"
						>
							<ChevronLeft class="h-4 w-4" />
						</DatePicker.PrevButton>
						<DatePicker.Heading class="text-sm font-medium" />
						<DatePicker.NextButton
							data-pressable
							class="hover:bg-muted inline-flex h-8 w-8 cursor-pointer items-center justify-center rounded-md transition-colors"
						>
							<ChevronRight class="h-4 w-4" />
						</DatePicker.NextButton>
					</DatePicker.Header>

					{#each months as month (month.value)}
						<DatePicker.Grid class="w-full border-collapse space-y-1 select-none">
							<DatePicker.GridHead>
								<DatePicker.GridRow class="flex w-full">
									{#each weekdays as day (day)}
										<DatePicker.HeadCell class="text-muted-foreground w-9 text-center text-xs font-medium">
											{day.slice(0, 2)}
										</DatePicker.HeadCell>
									{/each}
								</DatePicker.GridRow>
							</DatePicker.GridHead>
							<DatePicker.GridBody>
								{#each month.weeks as weekDates (weekDates)}
									<DatePicker.GridRow class="flex w-full">
										{#each weekDates as date (date)}
											<DatePicker.Cell {date} month={month.value} class="relative p-0 text-center text-sm">
												<DatePicker.Day
													class={cn(
														'duration-fast relative inline-flex h-9 w-9 cursor-pointer items-center justify-center rounded-md border border-transparent bg-transparent text-sm font-normal transition-colors',
														'hover:bg-muted',
														'data-[selected]:bg-primary data-[selected]:text-primary-foreground data-[selected]:font-medium',
														'data-[disabled]:text-muted-foreground/30 data-[disabled]:pointer-events-none',
														'data-[outside-month]:text-muted-foreground/30 data-[outside-month]:pointer-events-none',
														'data-[unavailable]:text-muted-foreground data-[unavailable]:line-through'
													)}
												>
													<div
														class={cn(
															'bg-primary absolute top-[5px] hidden h-1 w-1 rounded-full',
															'data-[today]:block'
														)}
														data-today={(() => {
															try {
																const t = today(tz);
																return date.day === t.day && date.month === t.month && date.year === t.year
																	? ''
																	: undefined;
															} catch {
																return undefined;
															}
														})()}
													></div>
													{date.day}
												</DatePicker.Day>
											</DatePicker.Cell>
										{/each}
									</DatePicker.GridRow>
								{/each}
							</DatePicker.GridBody>
						</DatePicker.Grid>
					{/each}
				{/snippet}
			</DatePicker.Calendar>

			<!-- Time picker -->
			<div class="border-border mt-3 flex items-center gap-2 border-t pt-3">
				<DatePicker.Input
					class="border-input bg-background flex flex-1 items-center rounded-md border px-2 py-1.5 text-sm"
				>
					{#snippet children({ segments })}
						{#each segments as { part, value: segValue }, i (part + i)}
							{#if part === 'literal'}
								<DatePicker.Segment {part} class="text-muted-foreground px-0.5">
									{segValue}
								</DatePicker.Segment>
							{:else}
								<DatePicker.Segment
									{part}
									class={cn(
										'rounded-sm px-1 py-0.5 tabular-nums',
										'hover:bg-muted focus:bg-muted focus:text-foreground',
										'aria-[valuetext=Empty]:text-muted-foreground',
										'focus-visible:ring-0 focus-visible:outline-none'
									)}
								>
									{segValue}
								</DatePicker.Segment>
							{/if}
						{/each}
					{/snippet}
				</DatePicker.Input>
			</div>
		</DatePicker.Content>
	</DatePicker.Portal>
</DatePicker.Root>
