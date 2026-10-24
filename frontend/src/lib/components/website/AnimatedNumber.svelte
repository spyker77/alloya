<script lang="ts">
	import { countUp } from '#lib/utils/count-up.svelte.js';

	let { value, format }: { value: number; format: (value: number) => string } = $props();
	const animated = countUp(() => value);
</script>

<span aria-hidden="true">{format(animated.value)}</span><span class="sr-only">{format(value)}</span>
