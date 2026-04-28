<script lang="ts">
	import '../app.css';
	import { auth } from '$lib/stores/auth.svelte';
	import { theme } from '$lib/stores/theme.svelte';
	import { Toaster } from 'svelte-sonner';

	let { children } = $props();

	$effect(() => {
		auth.init();
		theme.init();
	});
</script>

<svelte:head>
	<title>аллоя</title>
</svelte:head>

{@render children()}
<Toaster theme={theme.resolved} richColors />
