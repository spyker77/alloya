<!--
  Hero ambience: cursor-reactive gradient mesh + cool/warm edge glows.
  Drop as the first child of a positioned hero section; the parent gets
  `--mx` / `--my` (0–1) populated from pointer events for parallax.
-->
<script lang="ts">
	import GradientMesh from './GradientMesh.svelte';

	interface Props {
		mesh?: boolean;
		reactive?: boolean;
	}

	let { mesh = true, reactive = true }: Props = $props();

	let rootEl: HTMLDivElement | undefined = $state();

	$effect(() => {
		if (!rootEl) return;
		const parent = rootEl.parentElement;
		if (!parent) return;

		parent.style.setProperty('--mx', '0.5');
		parent.style.setProperty('--my', '0.5');

		if (!reactive) return;

		let rafId = 0;
		const handleMove = (e: PointerEvent) => {
			if (rafId) return;
			rafId = requestAnimationFrame(() => {
				rafId = 0;
				const rect = parent.getBoundingClientRect();
				parent.style.setProperty('--mx', String((e.clientX - rect.left) / rect.width));
				parent.style.setProperty('--my', String((e.clientY - rect.top) / rect.height));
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

<!-- 100dvh cap + paint containment so scroll past the hero skips repaints. -->
<div
	bind:this={rootEl}
	class="pointer-events-none absolute top-0 right-0 left-0 h-[100dvh] [contain:paint] [contain-intrinsic-size:100dvh] [content-visibility:auto]"
	aria-hidden="true"
>
	{#if mesh}
		<GradientMesh />
	{/if}

	<div
		class="absolute -top-[5%] -left-[20%] h-[110%] w-[65%] [background-image:url('/ambience/glow-cool.svg')] bg-cover bg-no-repeat will-change-transform [transition:transform_800ms_ease-out] motion-reduce:transition-none"
		style:transform="translate3d(calc((var(--mx, 0.5) - 0.5) * 30px), calc((var(--my, 0.5) - 0.5) * 20px), 0)"
	></div>
	<div
		class="absolute -top-[5%] -right-[20%] h-[110%] w-[65%] [background-image:url('/ambience/glow-warm.svg')] bg-cover bg-no-repeat will-change-transform [transition:transform_800ms_ease-out] motion-reduce:transition-none"
		style:transform="translate3d(calc((var(--mx, 0.5) - 0.5) * -30px), calc((var(--my, 0.5) - 0.5) * -20px), 0)"
	></div>
</div>
