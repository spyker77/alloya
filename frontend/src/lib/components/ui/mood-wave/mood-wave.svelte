<script lang="ts">
	import * as m from '#lib/i18n/messages-dashboard.js';
	import { callSentimentLabel } from '#lib/i18n/lookups-dashboard.js';
	import { Tooltip } from '#lib/components/ui/tooltip/index.js';
	import { cn } from '#lib/utils/index.js';
	import type { MoodPointResponse as MoodPoint } from '#lib/api/generated/index.js';

	interface Props {
		points: MoodPoint[];
		sentiment?: string | null;
		progress?: number;
		timeFractions?: number[];
		endFraction?: number;
		step?: number;
		onseek?: (fraction: number) => void;
		class?: string;
	}

	let {
		points,
		sentiment = null,
		progress = -1,
		timeFractions,
		endFraction = 1,
		step = 0.05,
		onseek,
		class: className
	}: Props = $props();

	const id = $props.id();
	const HEIGHT = 40;
	const PADDING_Y = 4;
	const SVG_WIDTH = 400;
	let hoverFraction = $state<number | null>(null);
	let tooltipOpen = $state(false);

	const coords = $derived(
		points.map((point, index) => ({
			...point,
			x: (timeFractions?.[index] ?? (points.length === 1 ? 0.5 : index / (points.length - 1))) * SVG_WIDTH,
			y: HEIGHT / 2 - point.score * (HEIGHT / 2 - PADDING_Y)
		}))
	);
	const endX = $derived(Math.max(0, Math.min(1, endFraction)) * SVG_WIDTH);
	const last = $derived(coords.at(-1));
	const curvePath = $derived.by(() => {
		if (!coords.length) return '';
		let path = `M 0,${coords[0].y} L ${coords[0].x},${coords[0].y}`;
		for (let i = 1; i < coords.length; i++) {
			const previous = coords[i - 1];
			const current = coords[i];
			const middle = (previous.x + current.x) / 2;
			path += ` C ${middle},${previous.y} ${middle},${current.y} ${current.x},${current.y}`;
		}
		return `${path} L ${Math.max(endX, last!.x)},${last!.y}`;
	});
	const areaPath = $derived(
		curvePath && last ? `${curvePath} L ${Math.max(endX, last.x)},${HEIGHT / 2} L 0,${HEIGHT / 2} Z` : ''
	);
	const playheadX = $derived(progress >= 0 && progress <= 1 ? progress * SVG_WIDTH : -1);
	const inspectionX = $derived((hoverFraction ?? Math.max(0, progress)) * SVG_WIDTH);
	const inspected = $derived.by(() => {
		if (!coords.length || inspectionX > Math.max(endX, last!.x)) return undefined;
		if (inspectionX >= last!.x) return last;
		return coords.reduce((nearest, point) =>
			Math.abs(point.x - inspectionX) < Math.abs(nearest.x - inspectionX) ? point : nearest
		);
	});

	function describeScore(score: number): string {
		if (score >= 0.5) return m.calls_details_moodaria_verypositive();
		if (score >= 0.15) return m.calls_details_moodaria_positive();
		if (score > -0.15) return m.calls_details_moodaria_neutral();
		if (score > -0.5) return m.calls_details_moodaria_negative();
		return m.calls_details_moodaria_verynegative();
	}

	const inspectionText = $derived(
		inspected
			? m.calls_details_mood_point({ mood: describeScore(inspected.score), turn: inspected.caller_turn_index + 1 })
			: m.calls_details_mood_unassessed()
	);
	const ariaDescription = $derived.by(() => {
		if (!points.length) return m.calls_details_mood_unassessed();
		const parts = [
			m.calls_details_moodaria_prefix({ count: points.length }),
			m.calls_details_moodaria_startedat({ mood: describeScore(points[0].score) }),
			m.calls_details_moodaria_endedat({ mood: describeScore(points[points.length - 1].score) })
		];
		const minimum = points.reduce((a, b) => (a.score <= b.score ? a : b));
		const maximum = points.reduce((a, b) => (a.score >= b.score ? a : b));
		if (maximum.score !== minimum.score) {
			parts.push(
				m.calls_details_moodaria_peakat({ mood: describeScore(maximum.score), turn: maximum.caller_turn_index + 1 })
			);
			parts.push(
				m.calls_details_moodaria_lowat({ mood: describeScore(minimum.score), turn: minimum.caller_turn_index + 1 })
			);
		}
		return parts.join(' ');
	});

	function pointerFraction(event: MouseEvent): number {
		const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
		return Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
	}

	function handleClick(event: MouseEvent) {
		hoverFraction = pointerFraction(event);
		if ('pointerType' in event && event.pointerType === 'touch') tooltipOpen = !tooltipOpen;
		onseek?.(hoverFraction);
	}

	function handleKeydown(event: KeyboardEvent) {
		if (!onseek) return;
		const current = Math.max(0, progress);
		const target =
			event.key === 'Home'
				? 0
				: event.key === 'End'
					? 1
					: event.key === 'ArrowRight' || event.key === 'ArrowUp'
						? Math.min(1, current + step)
						: event.key === 'ArrowLeft' || event.key === 'ArrowDown'
							? Math.max(0, current - step)
							: null;
		if (target === null) return;
		event.preventDefault();
		hoverFraction = null;
		onseek(target);
	}
</script>

<div class={cn('w-full', className)}>
	<Tooltip content={inspectionText} bind:open={tooltipOpen} disableCloseOnTriggerClick ignoreNonKeyboardFocus>
		{#snippet trigger({ props })}
			<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
			<div
				{...props}
				role={onseek ? 'slider' : 'img'}
				aria-label={m.calls_details_mood() + (sentiment ? ` — ${callSentimentLabel(sentiment)}` : '')}
				aria-describedby={`${id}-description`}
				aria-valuemin={onseek ? 0 : undefined}
				aria-valuemax={onseek ? 100 : undefined}
				aria-valuenow={onseek ? Math.round(Math.max(0, progress) * 100) : undefined}
				aria-valuetext={onseek ? inspectionText : undefined}
				tabindex="0"
				class={cn(
					'focus-visible:ring-ring rounded-sm focus-visible:ring-2 focus-visible:outline-none',
					onseek ? 'cursor-pointer' : 'cursor-help'
				)}
				onpointermove={(event) => {
					if (typeof props.onpointermove === 'function') props.onpointermove(event);
					hoverFraction = pointerFraction(event);
				}}
				onpointerleave={(event) => {
					if (typeof props.onpointerleave === 'function') props.onpointerleave(event);
					hoverFraction = null;
				}}
				onblur={(event) => {
					if (typeof props.onblur === 'function') props.onblur(event);
					hoverFraction = null;
				}}
				onclick={(event) => {
					if (typeof props.onclick === 'function') props.onclick(event);
					handleClick(event);
				}}
				onkeydown={(event) => {
					if (typeof props.onkeydown === 'function') props.onkeydown(event);
					handleKeydown(event);
				}}
			>
				<span id={`${id}-description`} class="sr-only">{ariaDescription}</span>
				<svg
					viewBox="0 0 {SVG_WIDTH} {HEIGHT}"
					preserveAspectRatio="none"
					class="h-10 w-full pointer-coarse:h-11"
					aria-hidden="true"
				>
					<line
						x1="0"
						y1={HEIGHT / 2}
						x2={SVG_WIDTH}
						y2={HEIGHT / 2}
						class="stroke-muted-foreground/20"
						stroke-width="0.5"
					/>
					{#if areaPath}<path d={areaPath} class="fill-primary/10" />{/if}
					{#if curvePath}<path
							d={curvePath}
							fill="none"
							class="stroke-primary"
							stroke-width="1.5"
							stroke-linecap="round"
						/>{/if}
					{#if endX < SVG_WIDTH}
						<line
							x1={endX}
							x2={endX}
							y1={PADDING_Y}
							y2={HEIGHT - PADDING_Y}
							class="stroke-muted-foreground/30"
							stroke-width="1"
							stroke-dasharray="2,3"
						/>
					{/if}
					{#if tooltipOpen && inspected}
						<circle cx={inspected.x} cy={inspected.y} r="2.5" class="fill-primary" />
					{/if}
					{#if playheadX >= 0}
						<line
							x1={playheadX}
							x2={playheadX}
							y1={PADDING_Y}
							y2={HEIGHT - PADDING_Y}
							class="stroke-primary/50"
							stroke-width="1"
							stroke-dasharray="2,2"
						/>
					{/if}
				</svg>
			</div>
		{/snippet}
	</Tooltip>
</div>
