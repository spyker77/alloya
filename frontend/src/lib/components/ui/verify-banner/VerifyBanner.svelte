<script lang="ts">
	import * as m from '#lib/i18n/messages-dashboard.js';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { resendVerification as apiResendVerification } from '#lib/api/generated/index.js';
	import { NoticeBanner } from '#lib/components/ui/notice-banner/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Mail } from '@lucide/svelte';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { getErrorMessage } from '#lib/utils/index.js';
	import { needsEmailVerification } from './helpers';

	const email = $derived(auth.state.user?.email ?? '');
	const needsVerification = $derived(needsEmailVerification(auth.state.user, auth.state.isAuthenticated));

	let sentFor = $state<string | null>(null);
	const sent = $derived(sentFor !== null && sentFor === email);

	const resend = createResource(
		async () => {
			if (!email) return;
			await apiResendVerification({ body: { email }, throwOnError: true });
			sentFor = email;
		},
		{ onError: (err) => getErrorMessage(err, m.verify_banner_failed()) }
	);
</script>

{#if needsVerification}
	<div data-testid="verify-banner">
		<NoticeBanner variant="warning" icon={Mail} title={m.verify_banner_heading()}>
			{m.verify_banner_body({ email })}
			{#if sent}
				<span class="block font-medium">{m.verify_banner_sent()}</span>
			{:else if resend.error}
				<span class="block font-medium">{resend.error}</span>
			{/if}
			{#snippet actions()}
				<Button
					variant="outline"
					size="sm"
					disabled={resend.isLoading || sent}
					onclick={() => resend.run()}
					data-testid="verify-banner-cta"
				>
					{#if resend.isLoading}
						<Spinner />
					{/if}
					{resend.isLoading ? m.verify_banner_sending() : m.verify_banner_cta()}
				</Button>
			{/snippet}
		</NoticeBanner>
	</div>
{/if}
