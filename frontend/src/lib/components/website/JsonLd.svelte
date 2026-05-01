<script lang="ts">
	// `value` must be compile-time data — never user input.
	interface Props {
		value: unknown;
	}

	let { value }: Props = $props();
</script>

<svelte:head>
	<!-- eslint-disable-next-line svelte/no-at-html-tags, @typescript-eslint/no-unused-expressions -->
	{@html '<script type="application/ld+json">' + JSON.stringify(value) + '</script>'}
</svelte:head>
