<!--
  Canvas-based interactive waveform.
  Bars animate continuously and respond to pointer proximity: the bar closest
  to the cursor peaks highest, with falloff on either side. Falls back to a
  still, evenly-spaced pattern when the user prefers reduced motion.
-->
<script lang="ts">
	import { cn } from '$lib/utils';
	import { onMount } from 'svelte';

	interface Props {
		class?: string;
		barCount?: number;
	}

	let { class: className, barCount = 96 }: Props = $props();

	let canvas: HTMLCanvasElement | undefined = $state();
	let wrapper: HTMLDivElement | undefined = $state();

	onMount(() => {
		if (!canvas || !wrapper) return;

		const ctx = canvas.getContext('2d');
		if (!ctx) return;

		const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
		const dpr = Math.min(window.devicePixelRatio || 1, 2);

		// Pointer state, normalised to [0, 1] across the canvas width.
		let pointerX = 0.5;
		let pointerActive = false;
		// Smoothed pointer position; lags behind real pointer for a liquid feel.
		let smoothedX = 0.5;

		// Persistent per-bar phase offsets so each bar oscillates independently.
		const phases = new Float32Array(barCount);
		for (let i = 0; i < barCount; i++) phases[i] = Math.random() * Math.PI * 2;

		let width = 0;
		let height = 0;

		const resize = () => {
			if (!canvas || !wrapper) return;
			const rect = wrapper.getBoundingClientRect();
			width = rect.width;
			height = rect.height;
			canvas.width = Math.round(width * dpr);
			canvas.height = Math.round(height * dpr);
			canvas.style.width = `${width}px`;
			canvas.style.height = `${height}px`;
			ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
		};

		resize();
		const resizeObserver = new ResizeObserver(resize);
		resizeObserver.observe(wrapper);

		const handlePointerMove = (e: PointerEvent) => {
			const rect = wrapper!.getBoundingClientRect();
			pointerX = (e.clientX - rect.left) / rect.width;
			pointerActive = true;
		};
		const handlePointerLeave = () => {
			pointerActive = false;
		};

		window.addEventListener('pointermove', handlePointerMove, { passive: true });
		window.addEventListener('pointerleave', handlePointerLeave, { passive: true });

		// Read brand colours from CSS variables at runtime so we stay in lock-step
		// with light/dark theme changes.
		const readThemeColors = () => {
			const styles = getComputedStyle(document.documentElement);
			return {
				primary: styles.getPropertyValue('--color-primary').trim() || 'hsl(292 80% 46%)',
				accent: styles.getPropertyValue('--color-accent').trim() || 'hsl(270 55% 40%)'
			};
		};
		let colors = readThemeColors();
		const themeObserver = new MutationObserver(() => {
			colors = readThemeColors();
		});
		themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });

		let rafId = 0;
		const start = performance.now();

		const draw = (now: number) => {
			rafId = requestAnimationFrame(draw);
			const t = (now - start) / 1000;

			// Low-pass filter pointer position so the bulge glides rather than snaps.
			const target = pointerActive ? pointerX : 0.5;
			smoothedX += (target - smoothedX) * 0.12;

			ctx.clearRect(0, 0, width, height);

			const gap = width / barCount;
			const barWidth = Math.max(2, gap * 0.42);
			const centerY = height / 2;
			const maxAmp = height * 0.38;
			const baseAmp = height * 0.06;
			// Bars within this radius of the pointer react; falloff is gaussian-ish.
			const influenceRadius = 0.22;

			for (let i = 0; i < barCount; i++) {
				const x = i * gap + gap / 2;
				const pos = i / (barCount - 1); // 0 → 1 left-to-right

				// Ambient oscillation: slow sine per bar plus a drifting wave.
				const ambient = reduceMotion
					? 0.45
					: 0.5 + 0.5 * Math.sin(t * 2.1 + phases[i] + pos * 8 + Math.sin(t * 0.7 + pos * 4) * 0.8);

				// Pointer proximity bulge.
				const d = Math.abs(pos - smoothedX);
				const bulge = Math.exp(-(d * d) / (influenceRadius * influenceRadius));

				// Edge fade so bars taper at the container edges.
				const edge = Math.sin(pos * Math.PI);

				const amp = (baseAmp + ambient * maxAmp * 0.55 + bulge * maxAmp * 0.7) * edge;

				// Horizontal gradient primary → accent across the bar's height.
				const grad = ctx.createLinearGradient(x, centerY - amp, x, centerY + amp);
				const mix = pos; // 0 = primary, 1 = accent
				grad.addColorStop(0, colors.primary);
				grad.addColorStop(1, colors.accent);

				ctx.fillStyle = grad;
				ctx.globalAlpha = 0.35 + bulge * 0.5 + edge * 0.15;
				ctx.beginPath();
				// Rounded pill: tall rect with fully-rounded caps.
				const top = centerY - amp;
				const h = amp * 2;
				const r = barWidth / 2;
				ctx.moveTo(x - r + r, top);
				ctx.arcTo(x + r, top, x + r, top + r, r);
				ctx.arcTo(x + r, top + h, x + r - r, top + h, r);
				ctx.arcTo(x - r, top + h, x - r, top + h - r, r);
				ctx.arcTo(x - r, top, x - r + r, top, r);
				ctx.closePath();
				ctx.fill();
				// Just the used value — reset alpha for next iteration is automatic.
				void mix;
			}
			ctx.globalAlpha = 1;
		};

		// Pause RAF when the tab is hidden OR the canvas is scrolled out of view.
		let tabVisible = !document.hidden;
		let inViewport = false;

		const maybeStart = () => {
			if (tabVisible && inViewport && !rafId) {
				rafId = requestAnimationFrame(draw);
			}
		};
		const stopRaf = () => {
			if (rafId) {
				cancelAnimationFrame(rafId);
				rafId = 0;
			}
		};

		const handleVisibility = () => {
			tabVisible = !document.hidden;
			if (tabVisible) maybeStart();
			else stopRaf();
		};
		document.addEventListener('visibilitychange', handleVisibility);

		const intersectionObserver = new IntersectionObserver(
			(entries) => {
				inViewport = entries[0].isIntersecting;
				if (inViewport) maybeStart();
				else stopRaf();
			},
			// Generous root-margin so the canvas resumes a beat before it scrolls
			// back into view, hiding the start-up flicker.
			{ rootMargin: '100px' }
		);
		intersectionObserver.observe(wrapper);

		return () => {
			stopRaf();
			document.removeEventListener('visibilitychange', handleVisibility);
			intersectionObserver.disconnect();
			resizeObserver.disconnect();
			themeObserver.disconnect();
			window.removeEventListener('pointermove', handlePointerMove);
			window.removeEventListener('pointerleave', handlePointerLeave);
		};
	});
</script>

<div bind:this={wrapper} class={cn('pointer-events-none relative select-none', className)} aria-hidden="true">
	<canvas
		bind:this={canvas}
		class="block h-full w-full [mask-image:linear-gradient(to_right,transparent,black_12%,black_88%,transparent)]"
	></canvas>
</div>
