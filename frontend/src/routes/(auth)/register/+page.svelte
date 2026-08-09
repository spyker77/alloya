<script lang="ts">
	import * as m from '$lib/i18n/messages-shared';
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { auth } from '$lib/stores/auth.svelte';
	import { Button } from '$lib/components/ui/button';
	import { EmailInput } from '$lib/components/ui/email-input';
	import { Input } from '$lib/components/ui/input';
	import { PasswordInput } from '$lib/components/ui/password-input';
	import { Label } from '$lib/components/ui/label';
	import { Checkbox } from '$lib/components/ui/checkbox';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Alert } from '$lib/components/ui/alert';
	import HoneypotField from '$lib/components/HoneypotField.svelte';
	import { CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Logo } from '$lib/components/ui/logo';
	import { UserPlus, Check, X } from 'lucide-svelte';
	import { onMount } from 'svelte';
	import { createResource } from '$lib/utils/resource.svelte';
	import { getErrorMessage } from '$lib/utils';

	let name = $state('');
	let email = $state('');
	let password = $state('');
	let confirmPassword = $state('');
	let pdConsent = $state(false);
	let marketingConsent = $state(false);
	let faxNumber = $state(''); // honeypot — bound by HoneypotField
	let renderedAtMs: number | undefined;

	onMount(() => {
		renderedAtMs = Date.now();
	});

	const inviteCode = $derived(page.url.searchParams.get('invite'));
	const referralCode = $derived(page.url.searchParams.get('ref'));

	// Live confirm-password feedback — only meaningful once the user has typed in both.
	const passwordsMatch = $derived(password.length > 0 && confirmPassword.length > 0 && password === confirmPassword);
	const passwordsMismatch = $derived(password.length > 0 && confirmPassword.length > 0 && password !== confirmPassword);

	const register = createResource(
		async () => {
			// Register with invite code if present - backend handles workspace join atomically.
			await auth.register({
				email,
				password,
				name: name || undefined,
				inviteCode: inviteCode || undefined,
				referralCode: referralCode || undefined,
				pdConsent,
				marketingConsent,
				faxNumber,
				renderedAtMs
			});
			goto('/dashboard');
		},
		{ onError: (err) => getErrorMessage(err, m.errors_generic()) }
	);

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();

		if (password !== confirmPassword) {
			register.setError(m.settings_passwordmismatch());
			return;
		}

		if (password.length < 8) {
			register.setError(m.errors_validationerror());
			return;
		}

		if (!pdConsent) {
			register.setError(m.auth_consent_required());
			document.getElementById('pd-consent')?.focus();
			return;
		}

		await register.run();
	}
</script>

<CardHeader class="space-y-1 pb-4 text-center">
	<Logo variant="hero" href="/" />

	<CardTitle class="text-foreground/90 text-xl font-semibold">{m.auth_createaccount()}</CardTitle>
	<CardDescription class="text-muted-foreground">
		{#if inviteCode}
			{m.auth_registerwithinvite()}
		{:else}
			{m.auth_registersubtitle()}
		{/if}
	</CardDescription>
</CardHeader>

<form onsubmit={handleSubmit}>
	<CardContent class="space-y-3 sm:space-y-4">
		{#if inviteCode}
			<Alert variant="info" icon={UserPlus}>{m.auth_invitedetected()}</Alert>
		{/if}

		{#if register.error}
			<Alert variant="error" id="register-error">{register.error}</Alert>
		{/if}

		<div class="space-y-2">
			<Label for="name" class="text-foreground/70">{m.auth_name()}</Label>
			<Input
				id="name"
				type="text"
				autocomplete="name"
				enterkeyhint="next"
				autofocus
				placeholder={m.auth_nameplaceholder()}
				bind:value={name}
				disabled={register.isLoading}
				class="focus-visible:border-primary focus-visible:ring-primary/30 border-input bg-background/50 text-foreground placeholder:text-muted-foreground"
			/>
		</div>

		<div class="space-y-2">
			<Label for="email" class="text-foreground/70">{m.auth_email()}</Label>
			<EmailInput
				id="email"
				autocomplete="email"
				enterkeyhint="next"
				placeholder={m.auth_emailplaceholder()}
				bind:value={email}
				required
				disabled={register.isLoading}
				aria-invalid={register.error ? true : undefined}
				aria-describedby={register.error ? 'register-error' : undefined}
				class="focus-visible:border-primary focus-visible:ring-primary/30 border-input bg-background/50 text-foreground placeholder:text-muted-foreground"
			/>
		</div>

		<div class="space-y-2">
			<Label for="password" class="text-foreground/70">{m.auth_password()}</Label>
			<PasswordInput
				id="password"
				autocomplete="new-password"
				enterkeyhint="next"
				placeholder="••••••••"
				bind:value={password}
				required
				disabled={register.isLoading}
				class="focus-visible:border-primary focus-visible:ring-primary/30 border-input bg-background/50 text-foreground placeholder:text-muted-foreground"
			/>
		</div>

		<div class="space-y-2">
			<Label for="confirmPassword" class="text-foreground/70">{m.auth_confirmpassword()}</Label>
			<PasswordInput
				id="confirmPassword"
				autocomplete="new-password"
				enterkeyhint="done"
				placeholder="••••••••"
				bind:value={confirmPassword}
				required
				disabled={register.isLoading}
				aria-invalid={passwordsMismatch ? true : undefined}
				aria-describedby={passwordsMismatch ? 'confirm-password-mismatch' : undefined}
				class="focus-visible:border-primary focus-visible:ring-primary/30 border-input bg-background/50 text-foreground placeholder:text-muted-foreground"
			/>
			<p
				id="confirm-password-mismatch"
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

		<div class="space-y-2.5 pt-1">
			<div class="flex items-start gap-2.5">
				<Checkbox id="pd-consent" bind:checked={pdConsent} required disabled={register.isLoading} />
				<Label id="pd-consent-label" for="pd-consent" class="text-muted-foreground text-xs leading-relaxed font-normal">
					{m.auth_consent_pd_prefix()}
					<a href="/privacy" target="_blank" rel="noopener" class="text-primary underline underline-offset-2"
						>{m.auth_consent_privacy()}</a
					>
					{m.auth_consent_pd_link_conjunction()}
					<a href="/terms" target="_blank" rel="noopener" class="text-primary underline underline-offset-2"
						>{m.auth_consent_terms()}</a
					>.
				</Label>
			</div>
			<div class="flex items-start gap-2.5">
				<Checkbox id="marketing-consent" bind:checked={marketingConsent} disabled={register.isLoading} />
				<Label
					id="marketing-consent-label"
					for="marketing-consent"
					class="text-muted-foreground text-xs leading-relaxed font-normal"
				>
					{m.auth_consent_marketing()}
				</Label>
			</div>
		</div>
	</CardContent>

	<CardFooter class="flex flex-col gap-4">
		<Button type="submit" variant="default" class="w-full" disabled={register.isLoading}>
			{#if register.isLoading}
				<Spinner />
			{/if}
			{register.isLoading ? m.auth_registering() : m.auth_signup()}
		</Button>

		<p class="text-muted-foreground text-center text-sm">
			{m.auth_hasaccount()}
			<a
				href={inviteCode ? `/login?invite=${inviteCode}` : '/login'}
				class="text-primary font-medium transition-colors hover:brightness-125">{m.auth_signin()}</a
			>
		</p>
	</CardFooter>
	<HoneypotField id="register-fax" bind:value={faxNumber} />
</form>
