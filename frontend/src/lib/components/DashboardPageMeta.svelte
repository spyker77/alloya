<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';

	interface Props {
		title: string;
	}
	let { title }: Props = $props();
</script>

<svelte:head>
	<title>{title} · {m.meta_titlesuffix()}</title>
</svelte:head>
