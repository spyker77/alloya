<script lang="ts">
	import * as m from '$lib/i18n/messages-dashboard';
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { localizeHref } from '$lib/i18n/runtime';
	import { marketplaceInstallCallback } from '$lib/api/generated';
	import type { IntegrationProviderEnum } from '$lib/api/generated';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Alert } from '$lib/components/ui/alert';
	import { getErrorMessage } from '$lib/utils';

	let errorMsg = $state<string>('');
	let busy = $state<boolean>(true);

	onMount(async () => {
		const provider = page.url.searchParams.get('provider');
		if (!provider) {
			errorMsg = m.integrations_savederror();
			busy = false;
			return;
		}

		// Forward every provider query param verbatim — YCLIENTS signs `user_data`
		// with `user_data_sign` and the backend rejects the install if either is
		// dropped. Future providers may sign different subsets; pass everything.
		const sp = page.url.searchParams;
		const query = {
			salon_id: sp.get('salon_id') ?? undefined,
			user_data: sp.get('user_data') ?? undefined,
			user_data_sign: sp.get('user_data_sign') ?? undefined
		};

		try {
			await marketplaceInstallCallback({
				path: { provider: provider as IntegrationProviderEnum },
				query,
				throwOnError: true
			});
			toast.success(m.integrations_savedsuccess());
			await goto(localizeHref('/dashboard/integrations'), { replaceState: true });
		} catch (err) {
			errorMsg = getErrorMessage(err, m.integrations_savederror());
			busy = false;
		}
	});
</script>

<DashboardPageMeta title={m.integrations_install_title()} />

<div class="mx-auto flex min-h-[40vh] max-w-md flex-col items-center justify-center gap-4 p-6 text-center">
	{#if busy}
		<Spinner size="lg" />
		<p class="text-muted-foreground text-sm">{m.integrations_connecting()}</p>
	{:else if errorMsg}
		<Alert variant="error">{errorMsg}</Alert>
		<a href={localizeHref('/dashboard/integrations')} class="text-primary text-sm hover:underline">
			{m.integrations_title()}
		</a>
	{/if}
</div>
