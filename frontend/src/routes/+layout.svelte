<script lang="ts">
	import '../app.css';
	import { page } from '$app/state';
	import { auth } from '$lib/stores/auth.svelte';
	import { push } from '$lib/stores/push.svelte';
	import { MetrikaGoal, reachGoal } from '$lib/utils/metrika';
	import { theme } from '$lib/stores/theme.svelte';
	import { Toaster } from 'svelte-sonner';

	let { children } = $props();

	$effect(() => {
		void push.init();
		if (page.url.searchParams.get('source') === 'push') reachGoal(MetrikaGoal.PushOpened);
	});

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
