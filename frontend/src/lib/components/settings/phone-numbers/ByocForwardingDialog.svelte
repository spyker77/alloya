<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { attachByocForwarding, rentalCatalog, rentalRegions } from '$lib/api/generated';
	import type {
		AssistantResponse as Assistant,
		ByocForwardingCreate,
		PhoneNumberResponse as PhoneNumber,
		RentalCategorySchema,
		RentalRegionSchema
	} from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { getErrorMessage } from '$lib/utils';
	import { Alert } from '$lib/components/ui/alert';
	import { Button } from '$lib/components/ui/button';
	import { Dialog } from '$lib/components/ui/dialog';
	import { Input } from '$lib/components/ui/input';
	import { PhoneInput } from '$lib/components/ui/phone-input';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { Spinner } from '$lib/components/ui/spinner';
	import { ArrowRight, PhoneForwarded } from 'lucide-svelte';
	import { minorToMajor, validateE164 } from './helpers';

	interface Props {
		open: boolean;
		assistants: Assistant[];
		onAttached: (phone: PhoneNumber) => void;
		onClose: () => void;
	}

	let { open, assistants, onAttached, onClose }: Props = $props();

	const COUNTRY = 'RU';
	// Mobile receivers are the cheapest category — preferred for the
	// forwarding-receiver use case where only inbound matters.
	const PREFERRED_CATEGORY = 'RU MOBILE';

	let categories = $state<RentalCategorySchema[]>([]);
	let regions = $state<RentalRegionSchema[]>([]);
	let isLoadingCatalog = $state(false);
	let isLoadingRegions = $state(false);
	let isSubmitting = $state(false);

	let marketedNumber = $state('');
	let categoryName = $state<string>('');
	let regionId = $state<string>('');
	let friendlyName = $state('');
	let assistantId = $state('');

	let touched = $state<{ marketedNumber: boolean }>({ marketedNumber: false });
	const marketedError = $derived(touched.marketedNumber ? validateE164(marketedNumber) : null);

	const selectedCategory = $derived(categories.find((c) => c.name === categoryName) ?? null);
	const selectedRegion = $derived(regions.find((r) => r.region_id === regionId) ?? null);
	const monthlyFee = $derived(selectedRegion?.monthly_fee_minor ?? selectedCategory?.monthly_fee_minor ?? 0);
	const setupFee = $derived(selectedRegion?.setup_fee_minor ?? selectedCategory?.setup_fee_minor ?? 0);
	const totalDue = $derived(monthlyFee + setupFee);
	const canSubmit = $derived(validateE164(marketedNumber) === null && Boolean(categoryName) && Boolean(regionId));

	let wasOpen = $state(false);
	$effect(() => {
		if (open && !wasOpen) {
			reset();
			void loadCatalog();
		}
		wasOpen = open;
	});

	$effect(() => {
		if (open && categoryName) {
			void loadRegions(categoryName);
		}
	});

	function reset() {
		marketedNumber = '';
		categoryName = '';
		regionId = '';
		friendlyName = '';
		assistantId = '';
		categories = [];
		regions = [];
		touched = { marketedNumber: false };
	}

	async function loadCatalog() {
		isLoadingCatalog = true;
		try {
			const response = await rentalCatalog({
				query: { country_code: COUNTRY },
				throwOnError: true
			});
			categories = response.categories;
			// Prefer mobile (cheapest); fall back to first available.
			const preferred = categories.find((c) => c.name === PREFERRED_CATEGORY) ?? categories[0];
			if (preferred && !categoryName) {
				categoryName = preferred.name;
			}
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_loadingdata()));
		} finally {
			isLoadingCatalog = false;
		}
	}

	async function loadRegions(category: string) {
		isLoadingRegions = true;
		regions = [];
		regionId = '';
		try {
			const response = await rentalRegions({
				query: { country_code: COUNTRY, category_name: category },
				throwOnError: true
			});
			regions = response;
			if (regions.length > 0) {
				regionId = regions[0].region_id;
			}
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_loadingdata()));
		} finally {
			isLoadingRegions = false;
		}
	}

	function handleClose() {
		if (isSubmitting) return;
		reset();
		onClose();
	}

	async function handleSubmit(e: Event) {
		e.preventDefault();
		touched = { marketedNumber: true };
		if (!canSubmit || isSubmitting) return;

		isSubmitting = true;
		try {
			const body: ByocForwardingCreate = {
				marketed_number: marketedNumber.trim(),
				country_code: COUNTRY,
				category_name: categoryName,
				region_id: regionId,
				friendly_name: friendlyName.trim() || undefined,
				assistant_id: assistantId || undefined
			};
			const created = await attachByocForwarding({ body, throwOnError: true });
			onAttached(created);
			reset();
			onClose();
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtocreatephonenumber()));
		} finally {
			isSubmitting = false;
		}
	}
</script>

<Dialog
	{open}
	title={m.settings_phonefwd_title()}
	onOpenChange={(v) => {
		if (!v) handleClose();
	}}
>
	<form onsubmit={handleSubmit} class="space-y-6">
		<div class="bg-muted/40 flex items-start gap-3 rounded-lg p-3">
			<PhoneForwarded class="text-primary mt-0.5 h-5 w-5 shrink-0" strokeWidth={1.75} />
			<p class="text-muted-foreground text-sm">{m.settings_phonefwd_intro()}</p>
		</div>

		<div class="space-y-2">
			<Label for="fwdMarketedNumber">{m.settings_phonefwd_marketed_label()} *</Label>
			<PhoneInput
				id="fwdMarketedNumber"
				bind:value={marketedNumber}
				onblur={() => (touched.marketedNumber = true)}
				placeholder={m.common_phone_placeholder()}
				disabled={isSubmitting}
				required
				aria-invalid={marketedError !== null}
				aria-describedby="fwdMarketedHint"
			/>
			{#if marketedError}
				<p class="text-error text-xs" role="alert">{m.settings_phonebyoc_validation_e164()}</p>
			{:else}
				<p id="fwdMarketedHint" class="text-muted-foreground text-xs">
					{m.settings_phonefwd_marketed_hint()}
				</p>
			{/if}
		</div>

		{#if isLoadingCatalog}
			<div class="flex items-center justify-center py-4">
				<Spinner size="sm" class="mr-2" />
				<span class="text-muted-foreground text-sm">{m.settings_phonerental_loading()}</span>
			</div>
		{:else if categories.length === 0}
			<div class="space-y-3">
				<Alert variant="error">{m.settings_phonerental_catalog_unavailable()}</Alert>
				<Button variant="outline" size="sm" type="button" onclick={() => void loadCatalog()}>
					{m.common_retry()}
				</Button>
			</div>
		{:else if categories.length > 1}
			<div class="space-y-2">
				<Label for="fwdCategory">{m.settings_phonefwd_receiver_category()}</Label>
				<Select
					id="fwdCategory"
					bind:value={categoryName}
					disabled={isSubmitting}
					placeholder={m.settings_phonerental_category_placeholder()}
					options={categories.map((c) => ({ value: c.name, label: c.title }))}
				/>
				<p class="text-muted-foreground text-xs">{m.settings_phonefwd_receiver_category_hint()}</p>
			</div>
		{/if}

		<div class="space-y-2">
			<Label for="fwdRegion">{m.settings_phonefwd_receiver_region()}</Label>
			<Select
				id="fwdRegion"
				bind:value={regionId}
				disabled={isSubmitting || isLoadingRegions || regions.length === 0}
				placeholder={isLoadingRegions
					? m.settings_phonerental_loading_regions()
					: m.settings_phonerental_region_placeholder()}
				options={regions.map((r) => ({ value: r.region_id, label: r.name }))}
			/>
		</div>

		<div class="space-y-2">
			<Label for="fwdAssistantId">{m.settings_inboundassistant()}</Label>
			<Select
				id="fwdAssistantId"
				bind:value={assistantId}
				disabled={isSubmitting}
				placeholder={m.settings_noassistant()}
				options={[
					{ value: '', label: m.settings_noassistant() },
					...assistants.map((a) => ({ value: a.id, label: a.name }))
				]}
			/>
		</div>

		<div class="space-y-2">
			<Label for="fwdFriendlyName">{m.settings_friendlyname()}</Label>
			<Input
				id="fwdFriendlyName"
				bind:value={friendlyName}
				placeholder={m.settings_friendlynameplaceholder()}
				disabled={isSubmitting}
			/>
		</div>

		{#if selectedCategory}
			<div class="bg-muted/30 space-y-1.5 rounded-lg p-3 text-sm">
				<div class="flex justify-between">
					<span class="text-muted-foreground">{m.settings_phonerental_costlabel()}</span>
					<span class="font-medium">
						{m.settings_phonerental_costvalue({ monthly: minorToMajor(monthlyFee) })}
					</span>
				</div>
				{#if setupFee > 0}
					<div class="flex justify-between">
						<span class="text-muted-foreground">{m.settings_phonerental_setuplabel()}</span>
						<span class="font-medium">{minorToMajor(setupFee)} ₽</span>
					</div>
				{/if}
				<p class="text-muted-foreground border-border mt-2 border-t pt-2 text-xs">
					{m.settings_phonefwd_postattach_hint()}
				</p>
			</div>
		{/if}

		<div class="flex justify-end gap-2 border-t pt-4">
			<Button variant="outline" type="button" onclick={handleClose} disabled={isSubmitting}>
				{m.common_cancel()}
			</Button>
			{#if isLoadingCatalog || categories.length > 0}
				<Button type="submit" disabled={!canSubmit || isSubmitting || isLoadingCatalog}>
					{#if isSubmitting}
						<Spinner size="sm" class="mr-2" />
						{m.settings_phonefwd_attaching()}
					{:else}
						<span class="flex items-center gap-1.5">
							{m.settings_phonefwd_confirm({ amount: minorToMajor(totalDue) })}
							<ArrowRight class="h-4 w-4" strokeWidth={2} />
						</span>
					{/if}
				</Button>
			{/if}
		</div>
	</form>
</Dialog>
