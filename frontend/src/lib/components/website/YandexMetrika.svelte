<script lang="ts">
	import { onMount } from 'svelte';
	import { afterNavigate } from '$app/navigation';
	import { env } from '$env/dynamic/public';

	const counterId = env.PUBLIC_YANDEX_METRIKA_ID;
	const id = Number(counterId);
	const enabled = Boolean(counterId) && Number.isFinite(id);

	/* eslint-disable @typescript-eslint/no-explicit-any */
	onMount(() => {
		if (!enabled) return;

		const w = window as any;
		w.ym =
			w.ym ||
			function (...args: unknown[]) {
				(w.ym.a = w.ym.a || []).push(args);
			};
		w.ym.l = Number(new Date());
		const script = document.createElement('script');
		script.async = true;
		script.src = 'https://mc.yandex.ru/metrika/tag.js';
		document.head.appendChild(script);
		w.ym(id, 'init', { ssr: true, clickmap: true, trackLinks: true, accurateTrackBounce: true, webvisor: false });
	});

	afterNavigate((nav) => {
		if (!enabled || nav.type === 'enter') return;
		const ym = (window as any).ym;
		if (typeof ym === 'function') ym(id, 'hit', location.href);
	});
	/* eslint-enable @typescript-eslint/no-explicit-any */
</script>
