<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { ApiValidationError } from '$lib/api/client';
	import { getLegalEntityProfile, legalEntityLookup, upsertLegalEntityProfile } from '$lib/api/generated';
	import type {
		CountryCodeEnum,
		LegalEntityProfileResponse as LegalEntityProfile,
		LegalEntityProfileStatusEnum as LegalEntityProfileStatus,
		LegalEntityProfileUpsertRequest as LegalEntityProfileUpsert,
		LegalFormEnum as LegalForm
	} from '$lib/api/generated';
	import { auth } from '$lib/stores/auth.svelte';
	import { toast } from 'svelte-sonner';
	import { Badge } from '$lib/components/ui/badge';
	import { Button } from '$lib/components/ui/button';
	import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '$lib/components/ui/card';
	import RequestInvoiceDialog from './RequestInvoiceDialog.svelte';
	import SbpPaymentDialog from './SbpPaymentDialog.svelte';
	import { FileText, Zap } from 'lucide-svelte';
	import { EmailInput } from '$lib/components/ui/email-input';
	import { Input } from '$lib/components/ui/input';
	import { PhoneInput } from '$lib/components/ui/phone-input';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Textarea } from '$lib/components/ui/textarea';
	import { cn, getErrorMessage } from '$lib/utils';
	import { REGION } from '$lib/region';
	import { LEGAL_FORMS_BY_COUNTRY, isIndividualLegalForm } from '$lib/data/legal-forms';
	import { legalFormLabel } from '$lib/i18n/lookups-dashboard';

	interface Props {
		onProfileChange?: (profile: LegalEntityProfile | null) => void;
	}

	let { onProfileChange }: Props = $props();

	// Per-region build: the deployment's country is fixed. The backend re-validates
	// that the chosen legal_form belongs to the workspace's country.
	const country = REGION.COUNTRY_CODE as CountryCodeEnum;
	const isRuProfile = country === 'RU';
	const countryLegalForms = LEGAL_FORMS_BY_COUNTRY[country] ?? LEGAL_FORMS_BY_COUNTRY.RU;

	function isLegalForm(value: string): value is LegalForm {
		return (countryLegalForms as readonly string[]).includes(value);
	}

	let legalProfile = $state<LegalEntityProfile | null>(null);
	let isLoadingLegalProfile = $state(false);
	let hasLoadedLegalProfile = $state(false);
	let isSavingLegalProfile = $state(false);
	let showRequestInvoiceDialog = $state(false);
	let showSbpPaymentDialog = $state(false);
	let isLookingUpInn = $state(false);
	let lastLookedUpInn = $state('');

	const isPaid = $derived(legalProfile?.status === 'paid');
	const isInvoiced = $derived(legalProfile?.status === 'invoiced');

	let legalForm = $state<string>('');
	let entityName = $state('');
	let taxId = $state('');
	let kpp = $state('');
	let ogrn = $state('');
	let legalAddress = $state('');
	let billingContactEmail = $state('');
	let contactName = $state('');
	let contactPhone = $state('');

	let legalFieldErrors = $state<Record<string, string>>({});

	const isOwner = $derived(auth.state.user?.workspace_role === 'owner');
	const isIndividualEntrepreneur = $derived(isIndividualLegalForm(legalForm));

	// Tax-id label tracks (country, individual): ИНН·RU, УНП·BY, ИИН·KZ-ИП, БИН·KZ-org.
	const taxIdLabel = $derived(
		country === 'BY'
			? m.settings_legal_tax_id_label_unp()
			: country === 'KZ'
				? isIndividualEntrepreneur
					? m.settings_legal_tax_id_label_iin()
					: m.settings_legal_tax_id_label_bin()
				: m.settings_legal_tax_id_label_inn()
	);
	const taxIdPlaceholder = $derived(
		country === 'BY' ? '123456789' : isRuProfile && !isIndividualEntrepreneur ? '7712345678' : '123456789012'
	);

	const legalFormOptions = $derived(countryLegalForms.map((form) => ({ value: form, label: legalFormLabel(form) })));

	$effect(() => {
		if (isOwner && !hasLoadedLegalProfile && !isLoadingLegalProfile) {
			loadLegalProfile();
		}
	});

	function clearFieldError(field: string) {
		if (legalFieldErrors[field]) {
			const { [field]: _, ...rest } = legalFieldErrors;
			legalFieldErrors = rest;
		}
	}

	// RU-only: DaData lookup by INN to autofill the form.
	async function autofillFromInn() {
		const cleaned = taxId.trim();
		if (!/^(\d{10}|\d{12})$/.test(cleaned)) return;
		if (cleaned === lastLookedUpInn) return;
		if (isLookingUpInn) return;
		lastLookedUpInn = cleaned;
		isLookingUpInn = true;
		try {
			const result = await legalEntityLookup({ body: { inn: cleaned }, throwOnError: true });
			if (!result.found) return;
			if (!entityName && result.entity_name) entityName = result.entity_name;
			if (!legalForm && result.legal_form) legalForm = result.legal_form;
			if (!kpp && result.kpp) kpp = result.kpp;
			if (!ogrn && result.ogrn) ogrn = result.ogrn;
			if (!legalAddress && result.legal_address) legalAddress = result.legal_address;
			if (result.state_status && result.state_status !== 'ACTIVE') {
				toast.warning(m.settings_legal_inn_lookup_inactive());
			} else {
				toast.success(m.settings_legal_inn_lookup_success());
			}
		} catch (err) {
			console.warn('INN lookup failed:', err);
		} finally {
			isLookingUpInn = false;
		}
	}

	async function loadLegalProfile() {
		if (isLoadingLegalProfile) return;
		isLoadingLegalProfile = true;
		try {
			const profile = await getLegalEntityProfile({ throwOnError: true });
			legalProfile = profile;
			onProfileChange?.(profile);
			if (profile) {
				legalForm = profile.legal_form;
				entityName = profile.entity_name;
				taxId = profile.tax_id ?? '';
				kpp = profile.kpp ?? '';
				ogrn = profile.ogrn ?? '';
				legalAddress = profile.legal_address;
				billingContactEmail = profile.contact_email;
				contactName = profile.contact_name ?? '';
				contactPhone = profile.contact_phone ?? '';
			}
			// Only mark loaded on success so reopening retries after a failure.
			hasLoadedLegalProfile = true;
		} catch (err) {
			console.error('Failed to load legal entity profile:', err);
			toast.error(getErrorMessage(err, m.settings_legal_profile_load_failed()));
		} finally {
			isLoadingLegalProfile = false;
		}
	}

	function legalStatusLabel(status: LegalEntityProfileStatus): string {
		switch (status) {
			case 'draft':
				return m.settings_legal_status_draft();
			case 'invoice_requested':
				return m.settings_legal_status_invoice_requested();
			case 'invoiced':
				return m.settings_legal_status_invoiced();
			case 'paid':
				return m.settings_legal_status_paid();
			default:
				return m.settings_legal_status_unknown();
		}
	}

	function legalStatusVariant(status: LegalEntityProfileStatus): 'default' | 'secondary' | 'warning' | 'success' {
		switch (status) {
			case 'draft':
				return 'secondary';
			case 'invoice_requested':
				return 'warning';
			case 'invoiced':
				return 'default';
			case 'paid':
				return 'success';
			default:
				return 'secondary';
		}
	}

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		if (!isLegalForm(legalForm)) {
			legalFieldErrors = { ...legalFieldErrors, legal_form: m.settings_legal_form_required() };
			return;
		}

		isSavingLegalProfile = true;
		legalFieldErrors = {};
		try {
			const payload: LegalEntityProfileUpsert = {
				legal_form: legalForm,
				entity_name: entityName.trim(),
				tax_id: taxId.trim(),
				kpp: isRuProfile && !isIndividualEntrepreneur ? kpp.trim() || null : null,
				ogrn: isRuProfile ? ogrn.trim() || null : null,
				legal_address: legalAddress.trim(),
				contact_email: billingContactEmail.trim(),
				contact_name: contactName.trim() || null,
				contact_phone: contactPhone.trim() || null
			};
			legalProfile = await upsertLegalEntityProfile({ body: payload, throwOnError: true });
			onProfileChange?.(legalProfile);
			toast.success(m.settings_legal_profile_saved());
		} catch (err) {
			if (err instanceof ApiValidationError) {
				legalFieldErrors = err.fieldErrors;
				toast.error(m.settings_legal_profile_save_failed());
			} else {
				toast.error(getErrorMessage(err, m.settings_legal_profile_save_failed()));
			}
		} finally {
			isSavingLegalProfile = false;
		}
	}

	function handleInvoiceIssued(profile: LegalEntityProfile) {
		legalProfile = profile;
		onProfileChange?.(profile);
	}
</script>

<Card>
	<form onsubmit={handleSubmit}>
		<CardHeader class="flex-col items-stretch gap-3 space-y-0 sm:flex-row sm:items-start sm:justify-between">
			<div class="space-y-1.5">
				<div class="flex flex-wrap items-center gap-2">
					<CardTitle>{m.settings_legal_profile_title()}</CardTitle>
					{#if legalProfile}
						<Badge variant={legalStatusVariant(legalProfile.status)}>
							{legalStatusLabel(legalProfile.status)}
						</Badge>
					{/if}
				</div>
				<CardDescription>{m.settings_legal_profile_description()}</CardDescription>
			</div>
			{#if isOwner}
				<div class="flex flex-wrap gap-2">
					<Button
						type="button"
						variant="outline"
						disabled={!legalProfile || isSavingLegalProfile || isPaid}
						onclick={() => (showRequestInvoiceDialog = true)}
					>
						<FileText class="mr-2 h-4 w-4" aria-hidden="true" />
						{m.settings_legal_request_invoice()}
					</Button>
					<Button type="button" disabled={isSavingLegalProfile || isPaid} onclick={() => (showSbpPaymentDialog = true)}>
						<Zap class="mr-2 h-4 w-4" aria-hidden="true" />
						{m.settings_sbp_button_label()}
					</Button>
				</div>
			{/if}
		</CardHeader>
		<CardContent class="space-y-4">
			{#if !isOwner}
				<p class="text-muted-foreground text-sm">{m.settings_legal_requires_owner()}</p>
			{:else if isLoadingLegalProfile}
				<div class="flex items-center justify-center py-12">
					<Spinner size="lg" />
				</div>
			{:else}
				<div class="grid gap-4 md:grid-cols-2">
					<div class="space-y-2 md:col-span-2">
						<Label for="legalForm">{m.settings_legal_form()}</Label>
						<Select
							id="legalForm"
							bind:value={legalForm}
							onchange={() => {
								clearFieldError('legal_form');
								clearFieldError('tax_id');
								clearFieldError('kpp');
								clearFieldError('ogrn');
							}}
							options={legalFormOptions}
							placeholder={m.settings_legal_form()}
							required
							disabled={isSavingLegalProfile}
						/>
						{#if legalFieldErrors.legal_form}
							<p class="text-destructive text-xs">{legalFieldErrors.legal_form}</p>
						{/if}
					</div>

					<div class="space-y-2 md:col-span-2">
						<Label for="entityName">{m.settings_legal_entity_name()}</Label>
						<Input
							id="entityName"
							type="text"
							placeholder={m.settings_legal_entity_name_placeholder()}
							bind:value={entityName}
							oninput={() => clearFieldError('entity_name')}
							required
							maxlength={500}
							disabled={isSavingLegalProfile}
							aria-invalid={legalFieldErrors.entity_name ? 'true' : undefined}
						/>
						{#if legalFieldErrors.entity_name}
							<p class="text-destructive text-xs">{legalFieldErrors.entity_name}</p>
						{/if}
					</div>

					<div class={cn('space-y-2', (isIndividualEntrepreneur || !isRuProfile) && 'md:col-span-2')}>
						<Label for="tax-id">{taxIdLabel}</Label>
						<Input
							id="tax-id"
							type="text"
							inputmode="numeric"
							placeholder={taxIdPlaceholder}
							bind:value={taxId}
							oninput={() => clearFieldError('tax_id')}
							onblur={() => isRuProfile && void autofillFromInn()}
							required
							maxlength={20}
							disabled={isSavingLegalProfile || isLookingUpInn}
							aria-invalid={legalFieldErrors.tax_id ? 'true' : undefined}
						/>
						<p class="text-muted-foreground text-xs">
							{#if isLookingUpInn}
								{m.settings_legal_inn_lookup_in_progress()}
							{:else if isRuProfile}
								{isIndividualEntrepreneur ? m.settings_legal_inn_hint_ip() : m.settings_legal_inn_hint_yul()}
							{/if}
						</p>
						{#if legalFieldErrors.tax_id}
							<p class="text-destructive text-xs">
								{legalFieldErrors.tax_id}
							</p>
						{/if}
					</div>

					{#if isRuProfile && !isIndividualEntrepreneur}
						<div class="space-y-2">
							<Label for="kpp">{m.settings_legal_kpp()}</Label>
							<Input
								id="kpp"
								type="text"
								inputmode="numeric"
								placeholder="770101001"
								bind:value={kpp}
								oninput={() => clearFieldError('kpp')}
								required
								maxlength={9}
								disabled={isSavingLegalProfile}
								aria-invalid={legalFieldErrors.kpp ? 'true' : undefined}
							/>
							<p class="text-muted-foreground text-xs">{m.settings_legal_kpp_hint()}</p>
							{#if legalFieldErrors.kpp}
								<p class="text-destructive text-xs">{legalFieldErrors.kpp}</p>
							{/if}
						</div>
					{/if}

					{#if isRuProfile}
						<div class="space-y-2 md:col-span-2">
							<Label for="ogrn">{m.settings_legal_ogrn()}</Label>
							<Input
								id="ogrn"
								type="text"
								inputmode="numeric"
								placeholder={isIndividualEntrepreneur ? '123456789012345' : '1234567890123'}
								bind:value={ogrn}
								oninput={() => clearFieldError('ogrn')}
								maxlength={15}
								disabled={isSavingLegalProfile}
								aria-invalid={legalFieldErrors.ogrn ? 'true' : undefined}
							/>
							<p class="text-muted-foreground text-xs">
								{isIndividualEntrepreneur ? m.settings_legal_ogrn_hint_ip() : m.settings_legal_ogrn_hint_yul()}
							</p>
							{#if legalFieldErrors.ogrn}
								<p class="text-destructive text-xs">{legalFieldErrors.ogrn}</p>
							{/if}
						</div>
					{/if}

					<div class="space-y-2 md:col-span-2">
						<Label for="legalAddress">{m.settings_legal_address()}</Label>
						<Textarea
							id="legalAddress"
							placeholder={m.settings_legal_address_placeholder()}
							bind:value={legalAddress}
							oninput={() => clearFieldError('legal_address')}
							required
							rows={2}
							disabled={isSavingLegalProfile}
							aria-invalid={legalFieldErrors.legal_address ? 'true' : undefined}
						/>
						{#if legalFieldErrors.legal_address}
							<p class="text-destructive text-xs">{legalFieldErrors.legal_address}</p>
						{/if}
					</div>

					<div class="space-y-2">
						<Label for="billingContactEmail">{m.settings_legal_contact_email()}</Label>
						<EmailInput
							id="billingContactEmail"
							autocomplete="email"
							placeholder={m.settings_legal_contact_email_placeholder()}
							bind:value={billingContactEmail}
							oninput={() => clearFieldError('contact_email')}
							required
							maxlength={255}
							disabled={isSavingLegalProfile}
							aria-invalid={legalFieldErrors.contact_email ? 'true' : undefined}
						/>
						{#if legalFieldErrors.contact_email}
							<p class="text-destructive text-xs">{legalFieldErrors.contact_email}</p>
						{/if}
					</div>

					<div class="space-y-2">
						<Label for="contactPhone">{m.settings_legal_contact_phone()}</Label>
						<PhoneInput
							id="contactPhone"
							placeholder={m.common_phone_placeholder()}
							bind:value={contactPhone}
							oninput={() => clearFieldError('contact_phone')}
							disabled={isSavingLegalProfile}
							aria-invalid={legalFieldErrors.contact_phone ? 'true' : undefined}
						/>
						{#if legalFieldErrors.contact_phone}
							<p class="text-destructive text-xs">{legalFieldErrors.contact_phone}</p>
						{/if}
					</div>

					<div class="space-y-2 md:col-span-2">
						<Label for="contactName">{m.settings_legal_contact_name()}</Label>
						<Input
							id="contactName"
							type="text"
							placeholder={m.settings_legal_contact_name_placeholder()}
							bind:value={contactName}
							oninput={() => clearFieldError('contact_name')}
							maxlength={255}
							disabled={isSavingLegalProfile}
							aria-invalid={legalFieldErrors.contact_name ? 'true' : undefined}
						/>
						{#if legalFieldErrors.contact_name}
							<p class="text-destructive text-xs">{legalFieldErrors.contact_name}</p>
						{/if}
					</div>
				</div>
			{/if}
		</CardContent>
		{#if isOwner && !isLoadingLegalProfile}
			{#if legalProfile && legalProfile.invoice_number && (isInvoiced || isPaid)}
				<CardContent>
					<div
						class={cn(
							'rounded-lg border p-3 text-sm',
							isPaid ? 'border-success/30 bg-success/5' : 'border-primary/30 bg-primary/5'
						)}
					>
						<div class="text-muted-foreground text-xs">{m.settings_legal_invoice_number_label()}</div>
						<div class="text-foreground font-semibold tabular-nums">№ {legalProfile.invoice_number}</div>
						<div class="text-muted-foreground mt-2 text-xs">
							{isPaid ? m.settings_legal_invoice_paid_message() : m.settings_legal_invoice_pending_message()}
						</div>
						{#if isInvoiced && legalProfile.invoice_pdf_url}
							<a
								href={legalProfile.invoice_pdf_url}
								target="_blank"
								rel="noopener noreferrer"
								class="text-primary hover:text-primary/80 mt-3 inline-flex items-center gap-1 text-xs font-medium underline-offset-2 hover:underline"
							>
								{m.settings_legal_invoice_download_pdf()}
							</a>
						{/if}
					</div>
				</CardContent>
			{/if}
			<CardFooter>
				<Button type="submit" disabled={isSavingLegalProfile}>
					{#if isSavingLegalProfile}
						<Spinner size="sm" class="mr-2" />
					{/if}
					{m.common_save()}
				</Button>
			</CardFooter>
		{/if}
	</form>
</Card>

<RequestInvoiceDialog bind:open={showRequestInvoiceDialog} onIssued={handleInvoiceIssued} />
<SbpPaymentDialog bind:open={showSbpPaymentDialog} />
