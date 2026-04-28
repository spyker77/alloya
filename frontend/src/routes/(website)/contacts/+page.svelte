<script lang="ts">
	import { onMount } from 'svelte';
	import * as m from '$lib/i18n/messages';
	import { Mail, Phone, MapPin, Building2, Send, CircleCheck } from 'lucide-svelte';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import PageHero from '$lib/components/website/PageHero.svelte';
	import { Input } from '$lib/components/ui/input';
	import { Textarea } from '$lib/components/ui/textarea';
	import { Button } from '$lib/components/ui/button';
	import { ApiValidationError } from '$lib/api/client';
	import { submitContactForm } from '$lib/api/generated';

	let name = $state('');
	let email = $state('');
	let message = $state('');
	// Honeypot — never surfaced to the user. Bots auto-fill every input,
	// so any non-empty value here means "drop this submission".
	let website = $state('');
	let submitted = $state(false);
	let sending = $state(false);
	let errorMessage = $state('');
	let fieldErrors = $state<Record<string, string>>({});
	// Stamped on mount so the backend can reject submissions that arrive
	// within ~2s of render (no human fills three fields that fast). Plain
	// `let` — only read inside the submit handler, never in the template,
	// so no reactivity is needed.
	let renderedAtMs: number | undefined;

	onMount(() => {
		renderedAtMs = Date.now();
	});

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		sending = true;
		errorMessage = '';
		fieldErrors = {};
		try {
			await submitContactForm({
				body: {
					name,
					email,
					message,
					website,
					rendered_at_ms: renderedAtMs
				},
				throwOnError: true
			});
			submitted = true;
		} catch (err) {
			if (err instanceof ApiValidationError) {
				fieldErrors = err.fieldErrors;
				errorMessage = m.website_contacts_form_error();
			} else {
				errorMessage = m.website_contacts_form_error();
			}
		} finally {
			sending = false;
		}
	}
</script>

<PageMeta title={m.website_contacts_meta_title()} description={m.website_contacts_meta_description()} />

<PageHero title={m.website_contacts_title()} subtitle={m.website_contacts_subtitle()} />

<section class="pb-20 sm:pb-28 lg:pb-32">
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
							href="mailto:{m.website_contacts_email()}"
							class="text-muted-foreground hover:text-foreground flex items-center gap-3 transition-colors"
						>
							<Mail class="text-primary h-5 w-5 shrink-0" />
							<span>{m.website_contacts_email()}</span>
						</a>

						<a
							href="tel:{m.website_contacts_phone().replace(/[\s()-]/g, '')}"
							class="text-muted-foreground hover:text-foreground flex items-center gap-3 transition-colors"
						>
							<Phone class="text-primary h-5 w-5 shrink-0" />
							<span>{m.website_contacts_phone()}</span>
						</a>

						<div class="text-muted-foreground flex items-start gap-3">
							<MapPin class="text-primary mt-0.5 h-5 w-5 shrink-0" />
							<span>{m.website_legal_company_address()}</span>
						</div>
					</div>
				</div>

				<!-- Legal / Company details -->
				<div class="space-y-4">
					<h2 class="text-foreground text-lg font-semibold">{m.website_contacts_legal_title()}</h2>

					<div class="border-border/40 rounded-xl border p-5">
						<div class="space-y-3 text-sm">
							<div class="flex items-center gap-3">
								<Building2 class="text-muted-foreground h-4 w-4 shrink-0" />
								<span class="text-foreground font-medium">{m.website_legal_company_name()}</span>
							</div>

							<div class="text-muted-foreground grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 pl-7">
								<span>{m.website_legal_company_director_label()}</span>
								<span class="text-foreground">{m.website_legal_company_director()}</span>

								<span>{m.website_legal_company_ogrn_label()}</span>
								<span class="text-foreground">{m.website_legal_company_ogrn()}</span>

								<span>{m.website_legal_company_inn_label()}</span>
								<span class="text-foreground">{m.website_legal_company_inn()}</span>

								<span>{m.website_legal_company_kpp_label()}</span>
								<span class="text-foreground">{m.website_legal_company_kpp()}</span>
							</div>
						</div>
					</div>
				</div>
			</div>

			<!-- Right: Contact form -->
			<div class="glass border-border/30 shadow-soft rounded-2xl border p-6 sm:p-8">
				{#if submitted}
					<div class="flex flex-col items-center justify-center py-12 text-center">
						<CircleCheck class="text-primary mb-4 h-12 w-12" />
						<p class="text-foreground text-lg font-semibold">{m.website_contacts_form_success()}</p>
					</div>
				{:else}
					<h2 class="text-foreground mb-6 text-lg font-semibold">{m.website_contacts_form_title()}</h2>

					<form onsubmit={handleSubmit} class="space-y-5">
						<div>
							<label for="contact-name" class="text-foreground mb-1.5 block text-sm font-medium">
								{m.website_contacts_form_name_label()}
							</label>
							<Input
								id="contact-name"
								bind:value={name}
								placeholder={m.website_contacts_form_name_placeholder()}
								required
							/>
							{#if fieldErrors.name}
								<p class="text-destructive mt-1 text-sm">{fieldErrors.name}</p>
							{/if}
						</div>

						<div>
							<label for="contact-email" class="text-foreground mb-1.5 block text-sm font-medium">
								{m.website_contacts_form_email_label()}
							</label>
							<Input
								id="contact-email"
								type="email"
								bind:value={email}
								placeholder={m.website_contacts_form_email_placeholder()}
								required
							/>
							{#if fieldErrors.email}
								<p class="text-destructive mt-1 text-sm">{fieldErrors.email}</p>
							{/if}
						</div>

						<div>
							<label for="contact-message" class="text-foreground mb-1.5 block text-sm font-medium">
								{m.website_contacts_form_message_label()}
							</label>
							<Textarea
								id="contact-message"
								bind:value={message}
								placeholder={m.website_contacts_form_message_placeholder()}
								rows={5}
								required
							/>
							{#if fieldErrors.message}
								<p class="text-destructive mt-1 text-sm">{fieldErrors.message}</p>
							{/if}
						</div>

						<!--
							Honeypot: invisible to real users (absolute offscreen + aria-hidden
							+ tabindex=-1 + autocomplete off) but most bots auto-fill every
							``<input>`` they see. Any non-empty value silently drops the
							submission on the backend.
						-->
						<div class="absolute h-0 w-0 overflow-hidden" aria-hidden="true">
							<label for="contact-website">Website</label>
							<input
								id="contact-website"
								type="text"
								name="website"
								bind:value={website}
								tabindex={-1}
								autocomplete="off"
							/>
						</div>

						{#if errorMessage}
							<p class="text-destructive text-sm" role="alert">{errorMessage}</p>
						{/if}

						<Button type="submit" variant="gradient" size="lg" class="w-full rounded-xl" disabled={sending}>
							<Send class="mr-2 h-4 w-4" />
							{m.website_contacts_form_submit()}
						</Button>
					</form>
				{/if}
			</div>
		</div>
	</div>
</section>
