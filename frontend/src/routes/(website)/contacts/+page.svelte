<script lang="ts">
	import { onMount } from 'svelte';
	import * as m from '$lib/i18n/messages-website';
	import { localizeHref } from '$lib/i18n/runtime';
	import { Mail, Building2, Hash, BadgeCheck, Send, CircleCheck } from 'lucide-svelte';
	import TelegramIcon from '$lib/components/icons/TelegramIcon.svelte';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import PageHero from '$lib/components/website/PageHero.svelte';
	import Section from '$lib/components/website/Section.svelte';
	import HoneypotField from '$lib/components/HoneypotField.svelte';
	import { EmailInput } from '$lib/components/ui/email-input';
	import { Input } from '$lib/components/ui/input';
	import { Textarea } from '$lib/components/ui/textarea';
	import { Button } from '$lib/components/ui/button';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Checkbox } from '$lib/components/ui/checkbox';
	import { ApiValidationError } from '$lib/api/client';
	import { submitContactForm } from '$lib/api/generated';
	import { CONTACTS } from '$lib/identity';
	import { LEGAL } from '$lib/legal';

	const MESSAGE_MAX = 5000;

	let name = $state('');
	let email = $state('');
	let message = $state('');
	let faxNumber = $state(''); // honeypot — bound by HoneypotField
	let submitted = $state(false);
	let sending = $state(false);
	let errorMessage = $state('');
	let fieldErrors = $state<Record<string, string>>({});
	let pdConsent = $state(false);
	let renderedAtMs: number | undefined;

	onMount(() => {
		renderedAtMs = Date.now();
	});

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		if (!pdConsent) {
			errorMessage = m.website_contacts_form_consent_error();
			document.getElementById('contact-pd-consent')?.focus();
			return;
		}
		sending = true;
		errorMessage = '';
		fieldErrors = {};
		try {
			await submitContactForm({
				body: {
					name,
					email,
					message,
					pd_consent: pdConsent,
					fax_number: faxNumber,
					rendered_at_ms: renderedAtMs
				},
				throwOnError: true
			});
			submitted = true;
		} catch (err) {
			if (err instanceof ApiValidationError) {
				fieldErrors = err.fieldErrors;
				errorMessage = m.website_contacts_form_error({ email: CONTACTS.SUPPORT_EMAIL });
			} else {
				errorMessage = m.website_contacts_form_error({ email: CONTACTS.SUPPORT_EMAIL });
			}
		} finally {
			sending = false;
		}
	}
</script>

<PageMeta title={m.website_contacts_meta_title()} description={m.website_contacts_meta_description()} />

<PageHero title={m.website_contacts_hero_title()} subtitle={m.website_contacts_subtitle()} />

<Section pad="bottom">
	<div class="website-container max-w-5xl">
		<!-- Two-column layout -->
		<div class="grid gap-10 md:grid-cols-2 lg:gap-16">
			<!-- Left: Contact info + Legal -->
			<div class="space-y-10">
				<!-- Contact information -->
				<div class="space-y-5">
					<h2 class="text-foreground text-lg font-semibold">{m.website_contacts_info_title()}</h2>

					<div class="space-y-4">
						<a
							href="mailto:{CONTACTS.SUPPORT_EMAIL}"
							class="text-muted-foreground hover:text-foreground flex items-center gap-3 transition-colors"
						>
							<Mail class="text-primary h-5 w-5 shrink-0" />
							<span>{CONTACTS.SUPPORT_EMAIL}</span>
						</a>

						<a
							href={CONTACTS.CEO_TELEGRAM_URL}
							target="_blank"
							rel="noopener noreferrer"
							class="text-muted-foreground hover:text-foreground flex items-center gap-3 transition-colors"
						>
							<TelegramIcon class="text-primary h-5 w-5 shrink-0" />
							<span>{m.website_contacts_telegram_ceo_label()}</span>
						</a>

						<a
							href={CONTACTS.CTO_TELEGRAM_URL}
							target="_blank"
							rel="noopener noreferrer"
							class="text-muted-foreground hover:text-foreground flex items-center gap-3 transition-colors"
						>
							<TelegramIcon class="text-primary h-5 w-5 shrink-0" />
							<span>{m.website_contacts_telegram_cto_label()}</span>
						</a>
					</div>
				</div>

				<!-- Legal / Company details -->
				<div class="space-y-5">
					<h2 class="text-foreground text-lg font-semibold">{m.website_contacts_legal_title()}</h2>

					<div class="space-y-4">
						<div class="text-muted-foreground flex items-center gap-3">
							<Building2 class="text-primary h-5 w-5 shrink-0" />
							<span>{LEGAL.ENTITY_NAME}</span>
						</div>

						<div class="text-muted-foreground flex items-center gap-3">
							<Hash class="text-primary h-5 w-5 shrink-0" />
							<span>{m.website_legal_company_inn_label()} {LEGAL.INN}</span>
						</div>

						<div class="text-muted-foreground flex items-center gap-3">
							<BadgeCheck class="text-primary h-5 w-5 shrink-0" />
							<span>{m.website_legal_company_ogrnip_label()} {LEGAL.OGRNIP}</span>
						</div>
					</div>
				</div>
			</div>

			<!-- Right: Contact form -->
			<div class="glass border-border/30 shadow-soft rounded-2xl border p-6 sm:p-8">
				{#if submitted}
					<div class="flex flex-col items-center justify-center py-12 text-center" role="status" aria-live="polite">
						<CircleCheck class="text-primary mb-4 h-12 w-12" aria-hidden="true" />
						<p class="text-foreground text-lg font-semibold">{m.website_contacts_form_success()}</p>
					</div>
				{:else}
					<form onsubmit={handleSubmit} class="space-y-5">
						<div>
							<label for="contact-name" class="text-foreground mb-1.5 block text-sm font-medium">
								{m.website_contacts_form_name_label()}
							</label>
							<Input
								id="contact-name"
								bind:value={name}
								placeholder={m.website_contacts_form_name_placeholder()}
								autocomplete="name"
								enterkeyhint="next"
								required
								disabled={sending}
								aria-invalid={fieldErrors.name ? true : undefined}
								aria-describedby={fieldErrors.name ? 'contact-name-error' : undefined}
							/>
							{#if fieldErrors.name}
								<p id="contact-name-error" class="text-destructive mt-1 text-sm">{fieldErrors.name}</p>
							{/if}
						</div>

						<div>
							<label for="contact-email" class="text-foreground mb-1.5 block text-sm font-medium">
								{m.website_contacts_form_email_label()}
							</label>
							<EmailInput
								id="contact-email"
								autocomplete="email"
								enterkeyhint="next"
								bind:value={email}
								placeholder={m.website_contacts_form_email_placeholder()}
								required
								disabled={sending}
								aria-invalid={fieldErrors.email ? true : undefined}
								aria-describedby={fieldErrors.email ? 'contact-email-error' : undefined}
							/>
							{#if fieldErrors.email}
								<p id="contact-email-error" class="text-destructive mt-1 text-sm">{fieldErrors.email}</p>
							{/if}
						</div>

						<div>
							<label for="contact-message" class="text-foreground mb-1.5 block text-sm font-medium">
								{m.website_contacts_form_message_label()}
							</label>
							<Textarea
								id="contact-message"
								bind:value={message}
								class="min-h-[120px] resize-none"
								placeholder={m.website_contacts_form_message_placeholder()}
								rows={5}
								maxlength={MESSAGE_MAX}
								enterkeyhint="send"
								required
								disabled={sending}
								aria-invalid={fieldErrors.message ? true : undefined}
								aria-describedby={fieldErrors.message ? 'contact-message-error' : undefined}
							/>
							{#if fieldErrors.message}
								<p id="contact-message-error" class="text-destructive mt-1 text-sm">{fieldErrors.message}</p>
							{/if}
						</div>

						<HoneypotField id="contact-fax-number" bind:value={faxNumber} />

						{#if errorMessage}
							<p class="text-destructive text-sm" role="alert">{errorMessage}</p>
						{/if}

						<div class="flex items-start gap-2.5">
							<Checkbox id="contact-pd-consent" bind:checked={pdConsent} required disabled={sending} />
							<label
								id="contact-pd-consent-label"
								for="contact-pd-consent"
								class="text-muted-foreground text-xs leading-relaxed"
							>
								{m.website_contacts_form_consent_prefix()}
								<a href={localizeHref('/privacy')} class="text-primary underline underline-offset-2"
									>{m.website_contacts_form_consent_link()}</a
								>.
							</label>
						</div>

						<Button
							type="submit"
							variant="default"
							size="lg"
							class="w-full rounded-xl"
							disabled={sending}
							aria-busy={sending}
						>
							{#if sending}
								<Spinner class="mr-2" />
								{m.website_contacts_form_sending()}
							{:else}
								<Send class="mr-2 h-4 w-4" />
								{m.website_contacts_form_submit()}
							{/if}
						</Button>
					</form>
				{/if}
			</div>
		</div>
	</div>
</Section>
