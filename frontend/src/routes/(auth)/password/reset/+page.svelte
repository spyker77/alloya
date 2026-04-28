<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { resetPassword as apiResetPassword } from '$lib/api/generated';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Alert } from '$lib/components/ui/alert';
	import { CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Logo } from '$lib/components/ui/logo';
	import { CircleCheck, CircleAlert } from 'lucide-svelte';
	import { createResource } from '$lib/utils/resource.svelte';
	import { getErrorMessage } from '$lib/utils';

	let password = $state('');
	let confirmPassword = $state('');
	let resetDone = $state(false);

	const token = $derived(page.url.searchParams.get('token'));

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

<CardHeader class="space-y-1 pb-4 text-center">
	<Logo variant="hero" href="/" />

	{#if !token}
		<CardTitle class="text-foreground/90 text-xl font-semibold">{m.auth_invalidresetlink()}</CardTitle>
		<CardDescription class="text-muted-foreground">{m.auth_invalidresetlink_desc()}</CardDescription>
	{:else if resetDone}
		<CardTitle class="text-foreground/90 text-xl font-semibold">{m.auth_passwordresetdone()}</CardTitle>
		<CardDescription class="text-muted-foreground">{m.auth_passwordresetdone_desc()}</CardDescription>
	{:else}
		<CardTitle class="text-foreground/90 text-xl font-semibold">{m.auth_resetpassword()}</CardTitle>
		<CardDescription class="text-muted-foreground">{m.auth_resetpassword_subtitle()}</CardDescription>
	{/if}
</CardHeader>

{#if !token}
	<!-- No token state -->
	<CardContent class="space-y-4">
		<div class="flex flex-col items-center gap-4 py-4 text-center">
			<div class="bg-error/10 flex h-16 w-16 items-center justify-center rounded-full">
				<CircleAlert class="text-error h-8 w-8" />
			</div>
		</div>
	</CardContent>

	<CardFooter class="flex flex-col gap-4">
		<Button variant="gradient" class="w-full" onclick={() => goto('/password/forgot')}>
			{m.auth_requestnewlink()}
		</Button>

		<a href="/login" class="text-muted-foreground text-center text-sm transition-colors hover:brightness-125">
			{m.auth_backtologin()}
		</a>
	</CardFooter>
{:else if resetDone}
	<!-- Success state -->
	<CardContent class="space-y-4">
		<div class="flex flex-col items-center gap-4 py-4 text-center">
			<div class="bg-success-muted flex h-16 w-16 items-center justify-center rounded-full">
				<CircleCheck class="text-success h-8 w-8" />
			</div>
		</div>
	</CardContent>

	<CardFooter class="flex flex-col gap-4">
		<Button variant="gradient" class="w-full" onclick={() => goto('/login')}>
			{m.auth_signin()}
		</Button>
	</CardFooter>
{:else}
	<!-- Form state -->
	<form onsubmit={handleSubmit}>
		<CardContent class="space-y-4">
			{#if resetPassword.error}
				<Alert variant="error">{resetPassword.error}</Alert>
			{/if}

			<div class="space-y-2">
				<Label for="password" class="text-foreground/70">{m.auth_newpassword()}</Label>
				<Input
					id="password"
					type="password"
					placeholder="••••••••"
					bind:value={password}
					required
					disabled={resetPassword.isLoading}
					class="focus-visible:border-primary focus-visible:ring-primary/30 border-input bg-background/50 text-foreground placeholder:text-muted-foreground"
				/>
			</div>

			<div class="space-y-2">
				<Label for="confirmPassword" class="text-foreground/70">{m.auth_confirmnewpassword()}</Label>
				<Input
					id="confirmPassword"
					type="password"
					placeholder="••••••••"
					bind:value={confirmPassword}
					required
					disabled={resetPassword.isLoading}
					class="focus-visible:border-primary focus-visible:ring-primary/30 border-input bg-background/50 text-foreground placeholder:text-muted-foreground"
				/>
			</div>
		</CardContent>

		<CardFooter class="flex flex-col gap-4">
			<Button type="submit" variant="gradient" class="w-full" disabled={resetPassword.isLoading}>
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
