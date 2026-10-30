<script lang="ts">
	import '../app.css';
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import { captureFirstTouch } from '#lib/utils/attribution.js';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { push } from '#lib/stores/push.svelte.js';
	import { MetrikaGoal, reachGoal } from '#lib/utils/metrika.js';
	import { theme } from '#lib/stores/theme.svelte.js';
	import YandexMetrika from '#lib/components/website/YandexMetrika.svelte';
	import { Toaster } from 'svelte-sonner';

	let { children } = $props();

	onMount(() => {
		if (page.route.id?.startsWith('/(website)') || page.route.id?.startsWith('/(auth)')) {
			captureFirstTouch(page.url);
		}
	});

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

<YandexMetrika />
{@render children()}
<Toaster theme={theme.resolved} richColors />
