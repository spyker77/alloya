<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import * as m from '#lib/i18n/messages-shared.js';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { getErrorMessage } from '#lib/utils/index.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Logo } from '#lib/components/ui/logo/index.js';
	import { authRedirect, resumeDashboard } from '#lib/utils/auth-navigation.js';

	let workspaceName = $state('');
	let inviteCode = $state(page.url.searchParams.get('invite') ?? '');

	const createWorkspace = createResource(
		async () => {
			await auth.createWorkspace(workspaceName.trim());
		},
		{ onError: (error) => getErrorMessage(error, m.errors_generic()) }
	);

	const joinWorkspace = createResource(
		async () => {
			await auth.joinWorkspace(inviteCode.trim());
		},
		{ onError: (error) => getErrorMessage(error, m.errors_generic()) }
	);

	$effect(() => {
		if (createWorkspace.isLoading || joinWorkspace.isLoading) return;
		if (auth.state.hasWorkspace) resumeDashboard(page.url);
		else if (auth.state.status !== 'onboarding') {
			const target = authRedirect(auth.state.status, page.url);
			if (target) void goto(target, { replace: true });
		}
	});

	async function handleCreate(event: SubmitEvent) {
		event.preventDefault();
		if (workspaceName.trim()) await createWorkspace.run();
	}

	async function handleJoin(event: SubmitEvent) {
		event.preventDefault();
		if (inviteCode.trim()) await joinWorkspace.run();
	}

	async function handleLogout() {
		await auth.logout();
		await goto('/login');
	}
</script>

<svelte:head>
	<title>{m.auth_onboarding_title()} · {m.meta_titlesuffix()}</title>
</svelte:head>

<CardHeader class="space-y-1 pb-4 text-center">
	<Logo variant="hero" href="/" />
	<CardTitle level={1} class="text-foreground/90 text-xl font-semibold">{m.auth_onboarding_title()}</CardTitle>
	<CardDescription class="text-muted-foreground">{m.auth_onboarding_desc()}</CardDescription>
</CardHeader>

<CardContent class="space-y-6">
	<form class="space-y-4" onsubmit={handleCreate}>
		<h2 class="text-sm font-semibold">{m.auth_onboarding_create_title()}</h2>
		{#if createWorkspace.error}<Alert variant="error">{createWorkspace.error}</Alert>{/if}
		<div class="space-y-2">
			<Label for="workspace-name">{m.auth_onboarding_workspace_name()}</Label>
			<Input
				id="workspace-name"
				bind:value={workspaceName}
				placeholder={m.auth_onboarding_workspace_placeholder()}
				autocomplete="organization"
				required
				disabled={createWorkspace.isLoading || joinWorkspace.isLoading}
			/>
		</div>
		<Button
			class="w-full"
			type="submit"
			disabled={!workspaceName.trim() || createWorkspace.isLoading || joinWorkspace.isLoading}
		>
			{m.auth_onboarding_create()}
		</Button>
	</form>

	<div class="text-muted-foreground flex items-center gap-3 text-xs">
		<div class="bg-border h-px flex-1"></div>
		<span>{m.auth_onboarding_or_join()}</span>
		<div class="bg-border h-px flex-1"></div>
	</div>

	<form class="space-y-4" onsubmit={handleJoin}>
		{#if joinWorkspace.error}<Alert variant="error">{joinWorkspace.error}</Alert>{/if}
		<div class="space-y-2">
			<Label for="invite-code">{m.auth_onboarding_invite_code()}</Label>
			<Input
				id="invite-code"
				bind:value={inviteCode}
				placeholder={m.auth_onboarding_invite_placeholder()}
				autocomplete="off"
				required
				disabled={createWorkspace.isLoading || joinWorkspace.isLoading}
			/>
		</div>
		<Button
			class="w-full"
			type="submit"
			variant="outline"
			disabled={!inviteCode.trim() || createWorkspace.isLoading || joinWorkspace.isLoading}
		>
			{m.auth_onboarding_join()}
		</Button>
	</form>
</CardContent>

<CardFooter>
	<Button class="w-full" variant="ghost" onclick={handleLogout}>{m.nav_logout()}</Button>
</CardFooter>
