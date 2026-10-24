<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { page } from '$app/state';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { Logo } from '#lib/components/ui/logo/index.js';
	import { Info } from '@lucide/svelte';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { getErrorMessage } from '#lib/utils/index.js';
	import { authRoute, dashboardReturnTo, resumeDashboard } from '#lib/utils/auth-navigation.js';
	import { onDestroy } from 'svelte';

	let success = $state('');
	let hasAttempted = $state(false);
	let redirectTimer: ReturnType<typeof setTimeout> | undefined;
	onDestroy(() => clearTimeout(redirectTimer));

	const inviteCode = $derived(page.url.searchParams.get('invite'));

	const isAuthenticated = $derived(auth.state.isAuthenticated);

	const joinWorkspace = createResource(
		async () => {
			if (!inviteCode) throw new Error(m.settings_invitecoderequired());
			await auth.joinWorkspace(inviteCode);

			success = m.settings_joinedworkspace();
			redirectTimer = setTimeout(() => {
				resumeDashboard(page.url);
			}, 1500);
		},
		{ onError: (err) => getErrorMessage(err, m.errors_generic()) }
	);

	async function handleJoin() {
		hasAttempted = true;
		await joinWorkspace.run();
	}

	$effect(() => {
		if (isAuthenticated && inviteCode && !hasAttempted && !joinWorkspace.isLoading) {
			handleJoin();
		}
	});
</script>

<svelte:head>
	<title>{m.settings_joinworkspacetitle()} · {m.meta_titlesuffix()}</title>
</svelte:head>

<CardHeader class="space-y-1 pb-4 text-center">
	<Logo variant="hero" href="/" />

	<CardTitle level={1} class="text-foreground/90 text-xl font-semibold">{m.settings_joinworkspacetitle()}</CardTitle>
	<CardDescription class="text-muted-foreground">
		{m.settings_joinworkspacedesc()}
	</CardDescription>
</CardHeader>

<CardContent class="space-y-4">
	{#if !inviteCode}
		<Alert variant="error">{m.settings_noinvitecode()}</Alert>
	{:else if joinWorkspace.error}
		<Alert variant="error">{joinWorkspace.error}</Alert>
	{:else if success}
		<Alert variant="success">{success}</Alert>
	{:else if joinWorkspace.isLoading}
		<div class="flex flex-col items-center gap-4 py-8">
			<Spinner class="h-8 w-8" />
			<p class="text-foreground/70">{m.settings_joiningworkspace()}</p>
		</div>
	{:else if !isAuthenticated}
		<Alert variant="info" icon={Info}>{m.settings_signintojoin()}</Alert>
	{/if}
</CardContent>

<CardFooter class="flex flex-col gap-4">
	{#if !isAuthenticated}
		<div class="flex w-full gap-3">
			<Button variant="outline" class="flex-1" href={authRoute('/login', page.url, { invite: inviteCode })}>
				{m.auth_signin()}
			</Button>
			<Button class="flex-1" href={authRoute('/register', page.url, { invite: inviteCode })}>
				{m.auth_signup()}
			</Button>
		</div>
	{:else if !joinWorkspace.isLoading && !success && hasAttempted}
		<Button class="w-full" onclick={handleJoin} disabled={joinWorkspace.isLoading}>
			{m.settings_tryagain()}
		</Button>
	{/if}

	<p class="text-muted-foreground text-center text-sm">
		<a
			href={auth.state.isAuthenticated
				? auth.state.hasWorkspace
					? dashboardReturnTo(page.url)
					: authRoute('/onboarding', page.url, {})
				: '/'}
			class="text-primary font-medium transition-colors hover:brightness-125"
		>
			{m.settings_backtodashboard()}
		</a>
	</p>
</CardFooter>
