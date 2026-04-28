<!--
  Self-contained hero background ambience:
  - Cursor-reactive gradient mesh (fuchsia + indigo orbs)
  - Cool-blue edge glow on the left
  - Warm-amber edge glow on the right

  Drop this as the first child of any positioned hero section. It will attach
  pointer listeners to its parent element and set `--mx` / `--my` CSS vars
  (0–1 range) on the parent, which the edge glows then read to parallax.

  Usage:
    <section class="relative overflow-hidden ...">
      <HeroAmbience />
      <div class="content">...</div>
    </section>

  If you want to skip the gradient mesh (e.g. a layout that already paints
  its own background), pass `mesh={false}`.
-->
<script lang="ts">
	import GradientMesh from './GradientMesh.svelte';

	interface Props {
		/** Render the fuchsia+indigo orb mesh inside this ambience. Default true. */
		mesh?: boolean;
		/** Attach pointer listeners to the parent and track cursor. Default true. */
		reactive?: boolean;
	}

	let { mesh = true, reactive = true }: Props = $props();

	let rootEl: HTMLDivElement | undefined = $state();

	$effect(() => {
		if (!rootEl) return;
		const parent = rootEl.parentElement;
		if (!parent) return;

		// Initialise parent CSS vars so edge glows have a sane starting value
		// even when the user never moves the cursor.
		parent.style.setProperty('--mx', '0.5');
		parent.style.setProperty('--my', '0.5');

		if (!reactive) return;

		let rafId = 0;
		const handleMove = (e: PointerEvent) => {
			if (rafId) return;
			rafId = requestAnimationFrame(() => {
				rafId = 0;
				const rect = parent.getBoundingClientRect();
				const mx = (e.clientX - rect.left) / rect.width;
				const my = (e.clientY - rect.top) / rect.height;
				parent.style.setProperty('--mx', String(mx));
				parent.style.setProperty('--my', String(my));
			});
		};
		const handleLeave = () => {
			parent.style.setProperty('--mx', '0.5');
			parent.style.setProperty('--my', '0.5');
		};

		parent.addEventListener('pointermove', handleMove, { passive: true });
		parent.addEventListener('pointerleave', handleLeave, { passive: true });

		return () => {
			parent.removeEventListener('pointermove', handleMove);
			parent.removeEventListener('pointerleave', handleLeave);
			if (rafId) cancelAnimationFrame(rafId);
		};
	});
</script>

<!--
  Wrapper is anchored at the top of the parent and capped at 100dvh so that
  tall hero sections (e.g. pricing with cards below the headline) don't dilute
  the glow by stretching it over 1500+ pixels.
-->
<div bind:this={rootEl} class="pointer-events-none absolute top-0 right-0 left-0 h-[100dvh]" aria-hidden="true">
	{#if mesh}
		<GradientMesh />
	{/if}

	<!-- Edge glows: cool blue (left), warm amber (right) -->
	<div
		class="edge-glow edge-glow-left absolute -top-[5%] -left-[20%] h-[110%] w-[65%] will-change-transform"
		style:transform="translate3d(calc((var(--mx, 0.5) - 0.5) * 30px), calc((var(--my, 0.5) - 0.5) * 20px), 0)"
	></div>
	<div
		class="edge-glow edge-glow-right absolute -top-[5%] -right-[20%] h-[110%] w-[65%] will-change-transform"
		style:transform="translate3d(calc((var(--mx, 0.5) - 0.5) * -30px), calc((var(--my, 0.5) - 0.5) * -20px), 0)"
	></div>
</div>

<style>
	.edge-glow {
		filter: blur(80px);
		transition: transform 800ms ease-out;
	}

	.edge-glow-left {
		background: radial-gradient(
			ellipse 55% 50% at 30% 50%,
			rgba(56, 120, 240, 0.55),
			rgba(56, 120, 240, 0.15) 45%,
			rgba(56, 120, 240, 0) 75%
		);
	}

	.edge-glow-right {
		background: radial-gradient(
			ellipse 55% 50% at 70% 50%,
			rgba(245, 160, 30, 0.45),
			rgba(245, 160, 30, 0.12) 45%,
			rgba(245, 160, 30, 0) 75%
		);
	}

	@media (prefers-reduced-motion: reduce) {
		.edge-glow {
			transition: none;
		}
	}
</style>
