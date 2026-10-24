<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { forgotPassword as apiForgotPassword } from '#lib/api/generated/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { EmailInput } from '#lib/components/ui/email-input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { Logo } from '#lib/components/ui/logo/index.js';
	import { Mail } from '@lucide/svelte';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { getErrorMessage } from '#lib/utils/index.js';

	let email = $state('');
	let emailSent = $state(false);

	const forgotPassword = createResource(
		async () => {
			await apiForgotPassword({ body: { email }, throwOnError: true });
			emailSent = true;
		},
		{ onError: (err) => getErrorMessage(err, m.errors_generic()) }
	);

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		await forgotPassword.run();
	}

	function handleTryAgain() {
		emailSent = false;
		forgotPassword.reset();
	}
</script>

<svelte:head>
	<title>{m.auth_forgotpassword_title()} · {m.meta_titlesuffix()}</title>
</svelte:head>

<CardHeader class="space-y-1 pb-4 text-center">
	<Logo variant="hero" href="/" />

	<CardTitle level={1} class="text-foreground/90 text-xl font-semibold">{m.auth_forgotpassword_title()}</CardTitle>
	<CardDescription class="text-muted-foreground">
		{#if emailSent}
			{m.auth_checkyouremail()}
		{:else}
			{m.auth_forgotpassword_subtitle()}
		{/if}
	</CardDescription>
</CardHeader>

{#if emailSent}
	<CardContent class="space-y-4">
		<div class="flex flex-col items-center gap-4 py-4 text-center">
			<div class="bg-primary/10 flex h-16 w-16 items-center justify-center rounded-full">
				<Mail class="text-primary h-8 w-8" />
			</div>
			<p class="text-muted-foreground text-sm">
				{m.auth_checkyouremail_desc()}
			</p>
			<p class="text-muted-foreground text-sm">
				{m.auth_didntreceive()}
				{m.auth_checkspam()}
				<button
					type="button"
					onclick={handleTryAgain}
					class="text-primary cursor-pointer font-medium transition-colors hover:brightness-125 pointer-coarse:min-h-11"
				>
					{m.auth_requestnewlink()}
				</button>
			</p>
		</div>
	</CardContent>

	<CardFooter class="flex flex-col gap-4">
		<a href="/login" class="text-primary text-center text-sm font-medium transition-colors hover:brightness-125">
			{m.auth_backtologin()}
		</a>
	</CardFooter>
{:else}
	<form onsubmit={handleSubmit}>
		<CardContent class="space-y-4">
			{#if forgotPassword.error}
				<Alert variant="error" id="forgot-error">{forgotPassword.error}</Alert>
			{/if}

			<div class="space-y-2">
				<Label for="email" class="text-foreground/70">{m.auth_email()}</Label>
				<EmailInput
					id="email"
					autocomplete="email"
					enterkeyhint="done"
					autofocus
					placeholder={m.auth_emailplaceholder()}
					bind:value={email}
					required
					disabled={forgotPassword.isLoading}
					aria-invalid={forgotPassword.error ? true : undefined}
					aria-describedby={forgotPassword.error ? 'forgot-error' : undefined}
					class="focus-visible:border-primary focus-visible:ring-primary/30 border-input bg-background/50 text-foreground placeholder:text-muted-foreground"
				/>
			</div>
		</CardContent>

		<CardFooter class="flex flex-col gap-4">
			<Button type="submit" variant="default" class="w-full" disabled={forgotPassword.isLoading}>
				{#if forgotPassword.isLoading}
					<Spinner />
				{/if}
				{forgotPassword.isLoading ? m.auth_sendingresetlink() : m.auth_sendresetlink()}
			</Button>

			<a href="/login" class="text-muted-foreground text-center text-sm transition-colors hover:brightness-125">
				{m.auth_backtologin()}
			</a>
		</CardFooter>
	</form>
{/if}
