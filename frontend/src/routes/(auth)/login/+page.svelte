<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { EmailInput } from '#lib/components/ui/email-input/index.js';
	import { PasswordInput } from '#lib/components/ui/password-input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { Logo } from '#lib/components/ui/logo/index.js';
	import { Clock, UserPlus } from '@lucide/svelte';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { getErrorMessage } from '#lib/utils/index.js';
	import { authRoute, explicitDashboardReturnTo, resumeDashboard } from '#lib/utils/auth-navigation.js';

	let email = $state('');
	let password = $state('');
	let requestedWorkspaceChoice = $state(false);
	let selectedWorkspaceId = $state('');

	const inviteCode = $derived(page.url.searchParams.get('invite'));
	const sessionExpired = $derived(page.url.searchParams.get('expired') === '1');
	const choosingWorkspace = $derived(
		auth.state.hasWorkspace &&
			!inviteCode &&
			(auth.state.user?.memberships.length ?? 0) > 1 &&
			(requestedWorkspaceChoice || explicitDashboardReturnTo(page.url) !== null)
	);
	$effect(() => {
		if (!choosingWorkspace && auth.state.status === 'signed_out') void auth.init();
	});

	const login = createResource(
		async () => {
			await auth.login(email, password);

			if (inviteCode) {
				try {
					await auth.joinWorkspace(inviteCode);
				} catch {
					await goto(authRoute('/join', page.url, { invite: inviteCode }), { replace: true });
					return;
				}
			}

			if (!auth.state.hasWorkspace) {
				await goto(authRoute('/onboarding', page.url, {}), { replace: true });
			} else if (!inviteCode && (auth.state.user?.memberships.length ?? 0) > 1) {
				password = '';
				requestedWorkspaceChoice = true;
			} else {
				resumeDashboard(page.url);
			}
		},
		{ onError: (err) => getErrorMessage(err, m.errors_generic()) }
	);

	const selectWorkspace = createResource(
		async () => {
			await auth.switchWorkspace(selectedWorkspaceId);
			resumeDashboard(page.url);
		},
		{ onError: (err) => getErrorMessage(err, m.errors_generic()) }
	);

	async function chooseWorkspace(id: string) {
		if (selectWorkspace.isLoading) return;
		selectedWorkspaceId = id;
		await selectWorkspace.run();
	}

	async function handleLogout() {
		await auth.logout();
		requestedWorkspaceChoice = false;
		await goto('/login', { replace: true });
	}

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		await login.run();
	}
</script>

<svelte:head>
	<title>{m.auth_signin()} · {m.meta_titlesuffix()}</title>
</svelte:head>

<CardHeader class="space-y-1 pb-4 text-center">
	<Logo variant="hero" href="/" />

	<CardTitle level={1} class="text-foreground/90 text-xl font-semibold"
		>{choosingWorkspace ? m.auth_choose_workspace_title() : m.auth_welcomeback()}</CardTitle
	>
	<CardDescription class="text-muted-foreground">
		{#if choosingWorkspace}
			{m.auth_choose_workspace_desc()}
		{:else if inviteCode}
			{m.auth_loginwithinvite()}
		{:else}
			{m.auth_loginsubtitle()}
		{/if}
	</CardDescription>
</CardHeader>

{#if choosingWorkspace}
	<CardContent class="space-y-3">
		{#if selectWorkspace.error}<Alert variant="error">{selectWorkspace.error}</Alert>{/if}
		{#each auth.state.user?.memberships ?? [] as membership (membership.workspace.id)}
			<Button
				variant="outline"
				class="h-auto min-h-11 w-full justify-start py-3 text-left [overflow-wrap:anywhere] whitespace-normal"
				disabled={selectWorkspace.isLoading}
				onclick={() => chooseWorkspace(membership.workspace.id)}
			>
				{#if selectWorkspace.isLoading && selectedWorkspaceId === membership.workspace.id}<Spinner />{/if}
				{membership.workspace.name}
			</Button>
		{/each}
	</CardContent>
	<CardFooter
		><Button variant="ghost" class="w-full" disabled={selectWorkspace.isLoading} onclick={handleLogout}
			>{m.nav_logout()}</Button
		></CardFooter
	>
{:else}
	<form onsubmit={handleSubmit}>
		<CardContent class="space-y-4">
			{#if sessionExpired}
				<Alert variant="warning" icon={Clock}>{m.auth_sessionexpired()}</Alert>
			{/if}

			{#if inviteCode}
				<Alert variant="info" icon={UserPlus}>{m.auth_invitedetected()}</Alert>
			{/if}

			{#if login.error}
				<Alert variant="error" id="login-error">{login.error}</Alert>
			{/if}

			<div class="space-y-2">
				<Label for="email" class="text-foreground/70">{m.auth_email()}</Label>
				<EmailInput
					id="email"
					autocomplete="email webauthn"
					enterkeyhint="next"
					autofocus
					placeholder={m.auth_emailplaceholder()}
					bind:value={email}
					required
					disabled={login.isLoading}
					aria-invalid={login.error ? true : undefined}
					aria-describedby={login.error ? 'login-error' : undefined}
					class="focus-visible:border-primary focus-visible:ring-primary/30 border-input bg-background/50 text-foreground placeholder:text-muted-foreground"
				/>
			</div>

			<div class="space-y-2">
				<Label for="password" class="text-foreground/70">{m.auth_password()}</Label>
				<PasswordInput
					id="password"
					autocomplete="current-password"
					enterkeyhint="done"
					placeholder="••••••••"
					bind:value={password}
					required
					disabled={login.isLoading}
					aria-invalid={login.error ? true : undefined}
					aria-describedby={login.error ? 'login-error' : undefined}
					class="focus-visible:border-primary focus-visible:ring-primary/30 border-input bg-background/50 text-foreground placeholder:text-muted-foreground"
				/>
				<div class="flex justify-end">
					<a href="/password/forgot" class="text-primary text-sm font-medium transition-colors hover:brightness-125">
						{m.auth_forgotpassword()}
					</a>
				</div>
			</div>
		</CardContent>

		<CardFooter class="flex flex-col gap-4">
			<Button type="submit" variant="default" class="w-full" disabled={login.isLoading}>
				{#if login.isLoading}
					<Spinner />
				{/if}
				{login.isLoading ? m.auth_signingin() : m.auth_signin()}
			</Button>

			<p class="text-muted-foreground text-center text-sm">
				{m.auth_noaccount()}
				<a
					href={authRoute('/register', page.url, { invite: inviteCode })}
					class="text-primary font-medium transition-colors hover:brightness-125">{m.auth_signup()}</a
				>
			</p>
		</CardFooter>
	</form>
{/if}
