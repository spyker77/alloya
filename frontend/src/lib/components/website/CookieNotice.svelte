<script lang="ts">
	import { onMount } from 'svelte';
	import { fly } from 'svelte/transition';
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mWebsite from '$lib/i18n/messages-website';
	const m = { ...mShared, ...mWebsite };
	import { localizeHref } from '$lib/i18n/runtime';
	import { prefersReducedMotion, motionMs } from '$lib/motion';
	import { Button } from '$lib/components/ui/button';

	const COOKIE_NAME = 'alloya_cookie_notice';
	const ONE_YEAR_SECONDS = 60 * 60 * 24 * 365;

	let show = $state(false);

	onMount(() => {
		const acked = document.cookie.split('; ').some((c) => c === `${COOKIE_NAME}=1`);
		if (!acked) show = true;
	});

	function accept() {
		document.cookie = `${COOKIE_NAME}=1; max-age=${ONE_YEAR_SECONDS}; path=/; SameSite=Lax`;
		show = false;
	}
</script>

{#if show}
	<div class="fixed inset-x-0 bottom-[calc(4.5rem+env(safe-area-inset-bottom))] z-[60] lg:bottom-4">
		<div class="website-container">
			<div
				role="region"
				aria-label={m.website_cookienotice_aria()}
				transition:fly={{ y: 16, duration: prefersReducedMotion.current ? 0 : motionMs('--motion-slow', 300) }}
				class="glass shadow-soft-lg border-border flex flex-col gap-3 rounded-xl border p-4 sm:max-w-sm sm:flex-row sm:items-center sm:gap-4"
			>
				<p class="text-muted-foreground flex-1 text-sm">
					{m.website_cookienotice_text()}
					<a href={`${localizeHref('/privacy')}#cookies`} class="text-primary underline underline-offset-2"
						>{m.website_cookienotice_link()}</a
					>.
				</p>
				<Button size="sm" onclick={accept} class="shrink-0">{m.website_cookienotice_accept()}</Button>
			</div>
		</div>
	</div>
{/if}
