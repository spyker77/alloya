<script lang="ts">
	import { cn } from '$lib/utils';

	// Three bars bouncing like a live audio meter — the "this voice is speaking now" indicator.
	let { class: className }: { class?: string } = $props();
</script>

<div class={cn('flex h-3.5 items-end gap-[3px]', className)} aria-hidden="true">
	<span class="bar bg-primary w-[3px] rounded-full"></span>
	<span class="bar bg-primary w-[3px] rounded-full" style="animation-delay: 150ms"></span>
	<span class="bar bg-primary w-[3px] rounded-full" style="animation-delay: 300ms"></span>
</div>

<style>
	.bar {
		height: 35%;
		animation: eq 0.7s ease-in-out infinite;
	}
	@keyframes eq {
		0%,
		100% {
			height: 30%;
		}
		50% {
			height: 100%;
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.bar {
			animation: none;
			height: 70%;
		}
	}
</style>
