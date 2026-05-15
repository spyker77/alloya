<script lang="ts">
	import * as m from '$lib/i18n/messages-shared';
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { auth } from '$lib/stores/auth.svelte';
	import { getMyProfile, joinWorkspace as apiJoinWorkspace } from '$lib/api/generated';
	import { Button } from '$lib/components/ui/button';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Alert } from '$lib/components/ui/alert';
	import { CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Logo } from '$lib/components/ui/logo';
	import { Info } from 'lucide-svelte';
	import { createResource } from '$lib/utils/resource.svelte';
	import { getErrorMessage } from '$lib/utils';

	let success = $state('');
	let hasAttempted = $state(false);

	// Get invite code from URL query parameter.
	const inviteCode = $derived(page.url.searchParams.get('invite'));

	// Check if user is authenticated.
	const isAuthenticated = $derived(auth.state.isAuthenticated);

	const joinWorkspace = createResource(
		async () => {
			if (!inviteCode) throw new Error(m.settings_invitecoderequired());
			await apiJoinWorkspace({ body: { code: inviteCode }, throwOnError: true });
			// Refresh user data to get updated workspace info.
			const user = await getMyProfile({ throwOnError: true });
			auth.setUser(user);

			success = m.settings_joinedworkspace();
			setTimeout(() => {
				goto('/dashboard');
			}, 1500);
		},
		{ onError: (err) => getErrorMessage(err, m.errors_generic()) }
	);

	async function handleJoin() {
		await joinWorkspace.run();
		hasAttempted = true;
	}

	// Auto-join if authenticated and haven't attempted yet.
	$effect(() => {
		if (isAuthenticated && inviteCode && !hasAttempted && !joinWorkspace.isLoading) {
			handleJoin();
		}
	});
</script>

<CardHeader class="space-y-1 pb-4 text-center">
	<Logo variant="hero" href="/" />

	<CardTitle class="text-foreground/90 text-xl font-semibold">{m.settings_joinworkspacetitle()}</CardTitle>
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
			<Button variant="outline" class="flex-1" href="/login?invite={inviteCode}">
				{m.auth_signin()}
			</Button>
			<Button class="flex-1" href="/register?invite={inviteCode}">
				{m.auth_signup()}
			</Button>
		</div>
	{:else if !joinWorkspace.isLoading && !success && hasAttempted}
		<Button class="w-full" onclick={handleJoin} disabled={joinWorkspace.isLoading}>
			{m.settings_tryagain()}
		</Button>
	{/if}

	<p class="text-muted-foreground text-center text-sm">
		<a href="/dashboard" class="text-primary font-medium transition-colors hover:brightness-125">
			{m.settings_backtodashboard()}
		</a>
	</p>
</CardFooter>
