<script lang="ts">
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { attachByocForwarding, rentalCatalog, rentalNumbers, rentalRegions } from '#lib/api/generated/index.js';
	import type {
		AssistantResponse as Assistant,
		ByocForwardingCreate,
		PhoneNumberResponse as PhoneNumber,
		RentalCategorySchema,
		RentalRegionSchema
	} from '#lib/api/generated/index.js';
	import { onDestroy, untrack } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { formatCostMinor, getErrorMessage } from '#lib/utils/index.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { PhoneInput } from '#lib/components/ui/phone-input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { SearchSelect } from '#lib/components/ui/search-select/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { ArrowRight, PhoneForwarded } from '@lucide/svelte';
	import { formatMinorAsMajor, validateE164 } from './helpers';

	interface Props {
		open: boolean;
		assistants: Assistant[];
		onAttached: (phone: PhoneNumber) => void;
		onClose: () => void;
		embedded?: boolean;
		busy?: boolean;
	}

	let { open, assistants, onAttached, onClose, embedded = false, busy = $bindable(false) }: Props = $props();

	const COUNTRY = 'RU';
	const NUMBER_LIMIT = 50;

	let categories = $state<RentalCategorySchema[]>([]);
	let regions = $state<RentalRegionSchema[]>([]);
	let isLoadingCatalog = $state(false);
	let isLoadingRegions = $state(false);
	let regionError = $state('');
	let isSubmitting = $state(false);
	$effect(() => {
		busy = isSubmitting;
	});

	let marketedNumber = $state('');
	let categoryName = $state<string>('');
	let regionId = $state<string>('');
	let friendlyName = $state('');
	let assistantId = $state('');

	let touched = $state<{ marketedNumber: boolean }>({ marketedNumber: false });
	const marketedError = $derived(touched.marketedNumber ? validateE164(marketedNumber) : null);

	const selectedCategory = $derived(categories.find((c) => c.name === categoryName) ?? null);
	const inventory = createResource(
		async (signal) => {
			const numbers = await rentalNumbers({
				query: { country_code: COUNTRY, category_name: categoryName, region_id: regionId, limit: NUMBER_LIMIT },
				throwOnError: true,
				signal
			});
			return numbers[0] ?? null;
		},
		{ onError: (err) => getErrorMessage(err, m.errors_loadingdata()) }
	);
	onDestroy(inventory.reset);
	const quotedNumber = $derived(inventory.data);
	const monthlyFee = $derived(quotedNumber?.monthly_fee_minor ?? 0);
	const setupFee = $derived(quotedNumber?.setup_fee_minor ?? 0);
	const isPriced = $derived(quotedNumber !== null && !inventory.isLoading && !inventory.error);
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

	$effect(() => {
		if (open && categoryName && regionId) untrack(() => void inventory.run());
		else inventory.reset();
	});

	function reset() {
		marketedNumber = '';
		categoryName = '';
		regionId = '';
		friendlyName = '';
		assistantId = '';
		categories = [];
		regions = [];
		regionError = '';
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
			const feeTotal = (c: RentalCategorySchema) => (c.monthly_fee_minor ?? 0) + (c.setup_fee_minor ?? 0);
			const priced = categories.filter((c) => c.monthly_fee_minor !== null);
			const preferred = priced.length
				? priced.reduce((a, b) => (feeTotal(b) < feeTotal(a) ? b : a))
				: (categories[0] ?? null);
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
		regionError = '';
		regions = [];
		regionId = '';
		try {
			const response = await rentalRegions({
				query: { country_code: COUNTRY, category_name: category },
				throwOnError: true
			});
			regions = [...response].sort((a, b) => a.name.localeCompare(b.name, 'ru'));
			if (regions.length > 0) {
				regionId = (regions.find((r) => r.name === 'Москва') ?? regions[0]).region_id;
			}
		} catch (err) {
			regionError = getErrorMessage(err, m.errors_loadingdata());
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
		if (!canSubmit || !isPriced || !quotedNumber || isSubmitting) return;

		isSubmitting = true;
		try {
			const body: ByocForwardingCreate = {
				marketed_number: marketedNumber.trim(),
				country_code: COUNTRY,
				category_name: categoryName,
				region_id: regionId,
				number_code: quotedNumber.id,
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

{#snippet body()}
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
				<p class="text-error-700 text-xs" role="alert">{m.settings_phonebyoc_validation_e164()}</p>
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
		{/if}

		<div class="space-y-2">
			<Label for="fwdRegion">{m.settings_phonefwd_receiver_region()}</Label>
			<SearchSelect
				id="fwdRegion"
				bind:value={regionId}
				disabled={isSubmitting || isLoadingRegions || regions.length === 0}
				placeholder={isLoadingRegions
					? m.settings_phonerental_loading_regions()
					: m.settings_phonerental_region_placeholder()}
				searchPlaceholder={m.settings_phonerental_region_search()}
				emptyText={m.settings_phonerental_region_empty()}
				options={regions.map((r) => ({ value: r.region_id, label: r.name }))}
			/>
			{#if regionError}
				<Alert variant="error">{regionError}</Alert>
				<Button variant="outline" size="sm" type="button" onclick={() => loadRegions(categoryName)}>
					{m.common_retry()}
				</Button>
			{/if}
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

		{#if selectedCategory && regionId}
			<div class="bg-muted/30 space-y-1.5 rounded-lg p-3 text-sm">
				<div class="flex justify-between">
					<span class="text-muted-foreground">{m.settings_phonerental_costlabel()}</span>
					<span class="font-medium">
						{isPriced ? m.settings_phonerental_costvalue({ monthly: formatMinorAsMajor(monthlyFee) }) : '—'}
					</span>
				</div>
				{#if setupFee > 0}
					<div class="flex justify-between">
						<span class="text-muted-foreground">{m.settings_phonerental_setuplabel()}</span>
						<span class="font-medium">{isPriced ? formatCostMinor(setupFee) : '—'}</span>
					</div>
				{/if}
				<p class="text-muted-foreground border-border mt-2 border-t pt-2 text-xs">
					{#if inventory.isLoading}
						{m.settings_phonerental_loading_numbers()}
					{:else if inventory.error}
						{inventory.error}
					{:else if !isPriced}
						{m.settings_phonerental_no_numbers()}
					{:else}
						{m.settings_phonefwd_postattach_hint()}
					{/if}
				</p>
				{#if inventory.error}<Button variant="outline" size="sm" type="button" onclick={() => inventory.run()}
						>{m.common_retry()}</Button
					>{/if}
			</div>
		{/if}

		<ActionGroup layout="stack" class="border-t pt-4 sm:justify-end">
			{#if isLoadingCatalog || categories.length > 0}
				<Button type="submit" disabled={!canSubmit || !isPriced || isSubmitting || isLoadingCatalog}>
					{#if isSubmitting}
						<Spinner size="sm" class="mr-2" />
						{m.settings_phonefwd_attaching()}
					{:else}
						<span class="flex items-center gap-1.5">
							{isPriced
								? m.settings_phonefwd_confirm({ amount: formatMinorAsMajor(totalDue) })
								: m.settings_phonerental_confirm_short()}
							<ArrowRight class="h-4 w-4" strokeWidth={2} />
						</span>
					{/if}
				</Button>
			{/if}
			{#if !embedded}
				<Button variant="outline" type="button" onclick={handleClose} disabled={isSubmitting}>
					{m.common_cancel()}
				</Button>
			{/if}
		</ActionGroup>
	</form>
{/snippet}

{#if embedded}
	{@render body()}
{:else}
	<Dialog
		{open}
		dismissible={!isSubmitting}
		title={m.settings_phonefwd_title()}
		onOpenChange={(v) => {
			if (!v) handleClose();
		}}
	>
		{@render body()}
	</Dialog>
{/if}
