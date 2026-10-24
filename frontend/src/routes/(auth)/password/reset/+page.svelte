<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { resetPassword as apiResetPassword } from '#lib/api/generated/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { PasswordInput } from '#lib/components/ui/password-input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { Logo } from '#lib/components/ui/logo/index.js';
	import { CircleCheck, CircleAlert, Check, X } from '@lucide/svelte';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { getErrorMessage } from '#lib/utils/index.js';

	let password = $state('');
	let confirmPassword = $state('');
	let resetDone = $state(false);

	const token = $derived(page.url.searchParams.get('token'));

	const passwordsMatch = $derived(password.length > 0 && confirmPassword.length > 0 && password === confirmPassword);
	const passwordsMismatch = $derived(password.length > 0 && confirmPassword.length > 0 && password !== confirmPassword);

	const resetPassword = createResource(
		async () => {
			if (!token) return;
			await apiResetPassword({ body: { token, password }, throwOnError: true });
			resetDone = true;
		},
		{ onError: (err) => getErrorMessage(err, m.errors_generic()) }
	);

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();

		if (password !== confirmPassword) {
			resetPassword.setError(m.settings_passwordmismatch());
			return;
		}

		if (password.length < 8) {
			resetPassword.setError(m.errors_validationerror());
			return;
		}

		if (!token) return;

		await resetPassword.run();
	}
</script>

<svelte:head>
	<title>{m.auth_resetpassword()} · {m.meta_titlesuffix()}</title>
</svelte:head>

<CardHeader class="space-y-1 pb-4 text-center">
	<Logo variant="hero" href="/" />

	{#if !token}
		<CardTitle level={1} class="text-foreground/90 text-xl font-semibold">{m.auth_invalidresetlink()}</CardTitle>
		<CardDescription class="text-muted-foreground">{m.auth_invalidresetlink_desc()}</CardDescription>
	{:else if resetDone}
		<CardTitle level={1} class="text-foreground/90 text-xl font-semibold">{m.auth_passwordresetdone()}</CardTitle>
		<CardDescription class="text-muted-foreground">{m.auth_passwordresetdone_desc()}</CardDescription>
	{:else}
		<CardTitle level={1} class="text-foreground/90 text-xl font-semibold">{m.auth_resetpassword()}</CardTitle>
		<CardDescription class="text-muted-foreground">{m.auth_resetpassword_subtitle()}</CardDescription>
	{/if}
</CardHeader>

{#if !token}
	<CardContent class="space-y-4">
		<div class="flex flex-col items-center gap-4 py-4 text-center">
			<div class="bg-error/10 flex h-16 w-16 items-center justify-center rounded-full">
				<CircleAlert class="text-error-700 h-8 w-8" />
			</div>
		</div>
	</CardContent>

	<CardFooter class="flex flex-col gap-4">
		<Button variant="default" class="w-full" onclick={() => goto('/password/forgot')}>
			{m.auth_requestnewlink()}
		</Button>

		<a href="/login" class="text-muted-foreground text-center text-sm transition-colors hover:brightness-125">
			{m.auth_backtologin()}
		</a>
	</CardFooter>
{:else if resetDone}
	<CardContent class="space-y-4">
		<div class="flex flex-col items-center gap-4 py-4 text-center">
			<div class="bg-success-muted flex h-16 w-16 items-center justify-center rounded-full">
				<CircleCheck class="text-success-700 h-8 w-8" />
			</div>
		</div>
	</CardContent>

	<CardFooter class="flex flex-col gap-4">
		<Button variant="default" class="w-full" onclick={() => goto('/login')}>
			{m.auth_signin()}
		</Button>
	</CardFooter>
{:else}
	<form onsubmit={handleSubmit}>
		<CardContent class="space-y-4">
			{#if resetPassword.error}
				<Alert variant="error" id="reset-error">{resetPassword.error}</Alert>
			{/if}

			<div class="space-y-2">
				<Label for="password" class="text-foreground/70">{m.auth_newpassword()}</Label>
				<PasswordInput
					id="password"
					autocomplete="new-password"
					enterkeyhint="next"
					autofocus
					placeholder="••••••••"
					bind:value={password}
					required
					disabled={resetPassword.isLoading}
					aria-invalid={resetPassword.error ? true : undefined}
					aria-describedby={resetPassword.error ? 'reset-error' : undefined}
					class="focus-visible:border-primary focus-visible:ring-primary/30 border-input bg-background/50 text-foreground placeholder:text-muted-foreground"
				/>
			</div>

			<div class="space-y-2">
				<Label for="confirmPassword" class="text-foreground/70">{m.auth_confirmnewpassword()}</Label>
				<PasswordInput
					id="confirmPassword"
					autocomplete="new-password"
					enterkeyhint="done"
					placeholder="••••••••"
					bind:value={confirmPassword}
					required
					disabled={resetPassword.isLoading}
					aria-invalid={passwordsMismatch ? true : undefined}
					aria-describedby={passwordsMismatch ? 'reset-confirm-mismatch' : undefined}
					class="focus-visible:border-primary focus-visible:ring-primary/30 border-input bg-background/50 text-foreground placeholder:text-muted-foreground"
				/>
				<p
					id="reset-confirm-mismatch"
					class="flex items-center gap-1 text-xs"
					class:text-success-700={passwordsMatch}
					class:text-error-700={passwordsMismatch}
					aria-live="polite"
				>
					{#if passwordsMatch}
						<Check class="h-3 w-3" aria-hidden="true" />
						{m.auth_passwordsmatch()}
					{:else if passwordsMismatch}
						<X class="h-3 w-3" aria-hidden="true" />
						{m.auth_passwordsmismatch_inline()}
					{/if}
				</p>
			</div>
		</CardContent>

		<CardFooter class="flex flex-col gap-4">
			<Button type="submit" variant="default" class="w-full" disabled={resetPassword.isLoading}>
				{#if resetPassword.isLoading}
					<Spinner />
				{/if}
				{resetPassword.isLoading ? m.auth_resettingpassword() : m.auth_resetpassword_btn()}
			</Button>

			<a href="/login" class="text-muted-foreground text-center text-sm transition-colors hover:brightness-125">
				{m.auth_backtologin()}
			</a>
		</CardFooter>
	</form>
{/if}
