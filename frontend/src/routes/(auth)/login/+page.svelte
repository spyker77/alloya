<script lang="ts">
	import * as m from '$lib/i18n/messages-shared';
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { auth } from '$lib/stores/auth.svelte';
	import { getMyProfile, joinWorkspace } from '$lib/api/generated';
	import { Button } from '$lib/components/ui/button';
	import { EmailInput } from '$lib/components/ui/email-input';
	import { PasswordInput } from '$lib/components/ui/password-input';
	import { Label } from '$lib/components/ui/label';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Alert } from '$lib/components/ui/alert';
	import { CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Logo } from '$lib/components/ui/logo';
	import { Clock, UserPlus } from 'lucide-svelte';
	import { createResource } from '$lib/utils/resource.svelte';
	import { getErrorMessage } from '$lib/utils';

	let email = $state('');
	let password = $state('');

	// Get invite code and session-expired flag from URL query parameters.
	const inviteCode = $derived(page.url.searchParams.get('invite'));
	const sessionExpired = $derived(page.url.searchParams.get('expired') === '1');

	const login = createResource(
		async () => {
			await auth.login(email, password);

			// If we have an invite code, try to join the workspace.
			if (inviteCode) {
				try {
					await joinWorkspace({ body: { code: inviteCode }, throwOnError: true });
					// Refresh user data to get updated workspace info.
					const user = await getMyProfile({ throwOnError: true });
					auth.setUser(user);
				} catch {
					// Non-blocking — user logged in, workspace join can be retried.
				}
			}

			goto('/dashboard');
		},
		{ onError: (err) => getErrorMessage(err, m.errors_generic()) }
	);

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		await login.run();
	}
</script>

<CardHeader class="space-y-1 pb-4 text-center">
	<Logo variant="hero" href="/" />

	<CardTitle class="text-foreground/90 text-xl font-semibold">{m.auth_welcomeback()}</CardTitle>
	<CardDescription class="text-muted-foreground">
		{#if inviteCode}
			{m.auth_loginwithinvite()}
		{:else}
			{m.auth_loginsubtitle()}
		{/if}
	</CardDescription>
</CardHeader>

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
				href={inviteCode ? `/register?invite=${inviteCode}` : '/register'}
				class="text-primary font-medium transition-colors hover:brightness-125">{m.auth_signup()}</a
			>
		</p>
	</CardFooter>
</form>
