<script lang="ts">
	import { afterNavigate } from '$app/navigation';
	import { page } from '$app/state';
	import { PARAM_LIMITS } from '#lib/utils/attribution.js';
	import { METRIKA_ID as id } from '#lib/utils/metrika.js';

	let initialized = false;

	/* eslint-disable @typescript-eslint/no-explicit-any */
	afterNavigate((nav) => {
		const route = nav.type === 'enter' ? page.route.id : nav.to?.route.id;
		if (!nav.to || nav.to.url.hostname !== 'alloya.ru') return;
		if (!route?.startsWith('/(website)') && !route?.startsWith('/(auth)')) return;
		if (nav.shallow && nav.type === 'goto') return;

		try {
			const w = window as any;
			if (w.ym !== undefined && typeof w.ym !== 'function') return;
			const url = new URL(nav.to.url.pathname, nav.to.url.origin);
			for (const [name, limit] of Object.entries(PARAM_LIMITS)) {
				const value = nav.to.url.searchParams.get(name);
				if (value) url.searchParams.set(name, Array.from(value.toWellFormed()).slice(0, limit).join(''));
			}
			const referrer = nav.from?.url.origin ?? (document.referrer ? new URL(document.referrer).origin : '');
			if (!initialized) {
				w.ym =
					w.ym ||
					function (...args: unknown[]) {
						(w.ym.a = w.ym.a || []).push(args);
					};
				w.ym.l = Date.now();
				const script = document.createElement('script');
				script.async = true;
				script.src = 'https://mc.yandex.ru/metrika/tag.js';
				if (!document.querySelector('script[src="https://mc.yandex.ru/metrika/tag.js"]'))
					document.head.appendChild(script);
				w.ym(id, 'init', {
					defer: true,
					url: url.href,
					referrer,
					clickmap: false,
					trackLinks: false,
					accurateTrackBounce: true,
					webvisor: false
				});
				initialized = true;
			}

			w.ym(id, 'hit', url.href, { referer: referrer });
		} catch {}
	});
	/* eslint-enable @typescript-eslint/no-explicit-any */
</script>
