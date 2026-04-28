<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { callSentimentLabel } from '$lib/i18n/lookups.js';
	import { cn } from '$lib/utils';
	import type { MoodPointResponse as MoodPoint } from '$lib/api/generated';

	interface Props {
		points: MoodPoint[];
		sentiment?: string | null;
		progress?: number;
		/** Optional time-based x positions (0–1 fractions) for each mood point.
		 *  When provided, the curve is placed by actual audio time
		 *  rather than evenly spaced, so the playhead stays aligned. */
		timeFractions?: number[];
		/** Called with a 0–1 fraction when the user clicks on the mood curve to seek. */
		onseek?: (fraction: number) => void;
		class?: string;
	}

	let { points, sentiment = null, progress = -1, timeFractions, onseek, class: className }: Props = $props();

	/** Convert a click on the SVG to a 0–1 time fraction and fire onseek. */
	function handleClick(e: MouseEvent) {
		if (!onseek) return;
		const svg = e.currentTarget as SVGSVGElement;
		const rect = svg.getBoundingClientRect();
		const fraction = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
		onseek(fraction);
	}

	const HEIGHT = 40;
	const PADDING_Y = 4;

	/** Compute the x position for a mood point within the SVG width.
	 *  Uses time fractions when available, otherwise evenly spaced. */
	function pointX(index: number, total: number, width: number, fracs?: number[]): number {
		if (total === 1) return width / 2;
		if (fracs && fracs.length === total) return fracs[index] * width;
		return (index / (total - 1)) * width;
	}

	/**
	 * Build a smooth SVG path from mood points using monotone cubic interpolation.
	 * The curve is clamped: -1 maps to bottom, 0 to center, +1 to top.
	 */
	function buildPath(pts: MoodPoint[], width: number, fracs?: number[]): string {
		if (pts.length === 0) return '';

		const usable = HEIGHT - PADDING_Y * 2;
		const mid = HEIGHT / 2;

		// Map mood points to SVG coordinates
		const coords = pts.map((p, i) => ({
			x: pointX(i, pts.length, width, fracs),
			y: mid - (p.score * usable) / 2
		}));

		if (coords.length === 1) {
			// Single point — draw a short horizontal line through it
			const y = coords[0].y;
			return `M 0,${y} L ${width},${y}`;
		}

		// Build smooth cubic bezier path using Catmull-Rom → Bezier conversion
		let d = `M ${coords[0].x},${coords[0].y}`;

		for (let i = 0; i < coords.length - 1; i++) {
			const p0 = coords[Math.max(0, i - 1)];
			const p1 = coords[i];
			const p2 = coords[i + 1];
			const p3 = coords[Math.min(coords.length - 1, i + 2)];

			// Tension factor (0.5 = Catmull-Rom)
			const t = 0.35;

			const cp1x = p1.x + ((p2.x - p0.x) * t) / 3;
			const cp1y = p1.y + ((p2.y - p0.y) * t) / 3;
			const cp2x = p2.x - ((p3.x - p1.x) * t) / 3;
			const cp2y = p2.y - ((p3.y - p1.y) * t) / 3;

			d += ` C ${cp1x},${cp1y} ${cp2x},${cp2y} ${p2.x},${p2.y}`;
		}

		return d;
	}

	/**
	 * Build the closed area path for the gradient fill between curve and center line.
	 * Uses the actual first/last x coordinates of the curve so the fill doesn't
	 * extend beyond the curve endpoints (avoiding visible straight-line artifacts).
	 */
	function buildAreaPath(curvePath: string, firstX: number, lastX: number): string {
		if (!curvePath) return '';
		const mid = HEIGHT / 2;
		return `${curvePath} L ${lastX},${mid} L ${firstX},${mid} Z`;
	}

	// Use a wide reference width; SVG viewBox handles responsive scaling
	const SVG_WIDTH = 400;

	const curvePath = $derived(buildPath(points, SVG_WIDTH, timeFractions));
	const areaPath = $derived.by(() => {
		if (!curvePath || points.length === 0) return '';
		const firstX = pointX(0, points.length, SVG_WIDTH, timeFractions);
		const lastX = pointX(points.length - 1, points.length, SVG_WIDTH, timeFractions);
		return buildAreaPath(curvePath, firstX, lastX);
	});

	const playheadX = $derived(progress >= 0 && progress <= 1 ? progress * SVG_WIDTH : -1);

	/**
	 * Generate an accessible text description of the mood trend for screen readers.
	 */
	const ariaDescription = $derived.by(() => {
		if (points.length === 0) return '';
		const first = points[0].score;
		const last = points[points.length - 1].score;
		const min = Math.min(...points.map((p) => p.score));
		const max = Math.max(...points.map((p) => p.score));

		const describeScore = (s: number): string => {
			if (s >= 0.5) return m.calls_details_moodaria_verypositive();
			if (s >= 0.15) return m.calls_details_moodaria_positive();
			if (s > -0.15) return m.calls_details_moodaria_neutral();
			if (s > -0.5) return m.calls_details_moodaria_negative();
			return m.calls_details_moodaria_verynegative();
		};

		const parts: string[] = [
			m.calls_details_moodaria_prefix({ count: points.length }),
			m.calls_details_moodaria_startedat({ mood: describeScore(first) }),
			m.calls_details_moodaria_endedat({ mood: describeScore(last) })
		];
		if (max !== min) {
			const minIdx = points.findIndex((p) => p.score === min);
			const maxIdx = points.findIndex((p) => p.score === max);
			parts.push(m.calls_details_moodaria_peakat({ mood: describeScore(max), turn: maxIdx + 1 }));
			if (minIdx !== maxIdx) {
				parts.push(m.calls_details_moodaria_lowat({ mood: describeScore(min), turn: minIdx + 1 }));
			}
		}
		return parts.join(' ');
	});
	/** Handle keyboard navigation for seek: left/right arrows move by 5%. */
	function handleKeydown(e: KeyboardEvent) {
		if (!onseek) return;
		const step = 0.05;
		const current = progress >= 0 ? progress : 0;
		if (e.key === 'ArrowRight') {
			e.preventDefault();
			onseek(Math.min(1, current + step));
		} else if (e.key === 'ArrowLeft') {
			e.preventDefault();
			onseek(Math.max(0, current - step));
		}
	}
</script>

<div class={cn('w-full', className)}>
	<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
	<svg
		viewBox="0 0 {SVG_WIDTH} {HEIGHT}"
		preserveAspectRatio="none"
		class="h-10 w-full {onseek ? 'cursor-pointer' : ''}"
		role={onseek ? 'slider' : 'img'}
		aria-labelledby="mood-wave-title mood-wave-desc"
		aria-label={onseek ? m.calls_details_mood() : undefined}
		aria-valuemin={onseek ? 0 : undefined}
		aria-valuemax={onseek ? 100 : undefined}
		aria-valuenow={onseek && progress >= 0 ? Math.round(progress * 100) : undefined}
		tabindex={onseek ? 0 : undefined}
		onclick={handleClick}
		onkeydown={onseek ? handleKeydown : undefined}
	>
		<title id="mood-wave-title">{m.calls_details_mood()}{sentiment ? ` — ${callSentimentLabel(sentiment)}` : ''}</title>
		<desc id="mood-wave-desc">{ariaDescription}</desc>
		<!-- Center line (neutral baseline) -->
		<line
			x1="0"
			y1={HEIGHT / 2}
			x2={SVG_WIDTH}
			y2={HEIGHT / 2}
			class="stroke-muted-foreground/20"
			stroke-width="0.5"
			stroke-dasharray="4,4"
		/>

		<!-- Gradient fill between curve and center -->
		{#if areaPath}
			<path d={areaPath} class="fill-primary/10" />
		{/if}

		<!-- The mood curve -->
		{#if curvePath}
			<path d={curvePath} fill="none" class="stroke-primary" stroke-width="1.5" stroke-linecap="round" />
		{/if}

		<!-- Playhead indicator -->
		{#if playheadX >= 0}
			<line
				x1={playheadX}
				y1={PADDING_Y}
				x2={playheadX}
				y2={HEIGHT - PADDING_Y}
				class="stroke-primary/50"
				stroke-width="1"
				stroke-dasharray="2,2"
			/>
		{/if}
	</svg>
</div>
