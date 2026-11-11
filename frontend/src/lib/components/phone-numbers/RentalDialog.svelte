<script lang="ts">
	import { formatRuPhone } from '#lib/utils/format.js';
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import { goto } from '$app/navigation';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import {
		rentalCatalog,
		rentalRegions,
		rentalNumbers,
		rentPhoneNumber,
		balanceRunway
	} from '#lib/api/generated/index.js';
	import type {
		AssistantResponse as Assistant,
		PhoneNumberResponse as PhoneNumber,
		RentalCategorySchema,
		RentalRegionSchema,
		AvailableNumberResponse,
		PhoneNumberRentalRequest
	} from '#lib/api/generated/index.js';
	import { toast } from 'svelte-sonner';
	import { formatCostMinor, getErrorMessage } from '#lib/utils/index.js';
	import { Alert } from '#lib/components/ui/alert/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { SearchSelect } from '#lib/components/ui/search-select/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Check, RefreshCw, Radio } from '@lucide/svelte';
	import { formatMinorAsMajor } from './helpers';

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

	type TierMeta = { label: string; order: number };
	const TIER_META: Record<string, TierMeta> = {
		REGULAR: { label: m.settings_phonerental_tier_regular(), order: 0 },
		BRONZE: { label: m.settings_phonerental_tier_bronze(), order: 1 },
		SILVER: { label: m.settings_phonerental_tier_silver(), order: 2 },
		GOLD: { label: m.settings_phonerental_tier_gold(), order: 3 },
		PLATINUM: { label: m.settings_phonerental_tier_platinum(), order: 4 },
		EXCLUSIVE: { label: m.settings_phonerental_tier_exclusive(), order: 5 }
	};

	function parseDefTier(c: RentalCategorySchema): { tierCode: string; name: string } | null {
		const [type, tier] = c.title.trim().split(/\s+/);
		return type === 'DEF' && tier ? { tierCode: tier, name: c.name } : null;
	}

	let tiers = $state<{ tierCode: string; name: string }[]>([]);
	let regions = $state<RentalRegionSchema[]>([]);
	let numbers = $state<AvailableNumberResponse[]>([]);
	let isLoadingCatalog = $state(false);
	let catalogFailed = $state(false);
	let loading = $state<'regions' | 'numbers' | null>(null);
	let inventoryError = $state('');
	let isSubmitting = $state(false);
	$effect(() => {
		busy = isSubmitting;
	});
	let inventoryRequest = 0;

	let tierCode = $state('REGULAR');
	let regionId = $state('');
	let selectedCode = $state('');
	let friendlyName = $state('');
	let assistantId = $state('');

	const tierOptions = $derived(
		tiers
			.map((t) => ({ value: t.tierCode, ...(TIER_META[t.tierCode] ?? { label: t.tierCode, order: 99 }) }))
			.sort((a, b) => a.order - b.order)
			.map((t) => ({ value: t.value, label: t.label }))
	);
	const resolvedCategoryName = $derived(tiers.find((t) => t.tierCode === tierCode)?.name ?? '');
	const regionOptions = $derived(regions.map((r) => ({ value: r.region_id, label: r.name })));
	const selected = $derived(numbers.find((n) => n.id === selectedCode) ?? null);
	const monthlyFee = $derived(selected?.monthly_fee_minor ?? 0);
	const setupFee = $derived(selected?.setup_fee_minor ?? 0);
	const totalDue = $derived(monthlyFee + setupFee);

	let balanceMinor = $state<number | null>(null);

	const insufficientBalance = $derived(selected !== null && balanceMinor !== null && totalDue > balanceMinor);

	let wasOpen = $state(false);
	$effect(() => {
		if (open && !wasOpen) {
			reset();
			void loadCatalog();
			void loadBalance();
		}
		wasOpen = open;
	});

	function reset() {
		inventoryRequest++;
		loading = null;
		inventoryError = '';
		tiers = [];
		regions = [];
		numbers = [];
		tierCode = 'REGULAR';
		regionId = '';
		selectedCode = '';
		friendlyName = '';
		assistantId = '';
		catalogFailed = false;
		balanceMinor = null;
	}

	async function loadCatalog() {
		isLoadingCatalog = true;
		catalogFailed = false;
		try {
			const response = await rentalCatalog({ query: { country_code: COUNTRY }, throwOnError: true });
			const defTiers = response.categories
				.map(parseDefTier)
				.filter((t): t is { tierCode: string; name: string } => t !== null)
				.sort((a, b) => (TIER_META[a.tierCode]?.order ?? 99) - (TIER_META[b.tierCode]?.order ?? 99));
			if (defTiers.length === 0) {
				catalogFailed = true;
				return;
			}
			tiers = defTiers;
			tierCode = defTiers.find((t) => t.tierCode === 'REGULAR')?.tierCode ?? defTiers[0].tierCode;
			await loadRegions(defTiers[0].name);
		} catch (err) {
			catalogFailed = true;
			toast.error(getErrorMessage(err, m.errors_loadingdata()));
		} finally {
			isLoadingCatalog = false;
		}
	}

	async function loadBalance() {
		try {
			const runway = await balanceRunway({ throwOnError: true });
			balanceMinor = runway.balance_minor;
		} catch {
			balanceMinor = null;
		}
	}

	async function loadRegions(category: string) {
		const request = ++inventoryRequest;
		loading = 'regions';
		inventoryError = '';
		try {
			const response = await rentalRegions({
				query: { country_code: COUNTRY, category_name: category },
				throwOnError: true
			});
			if (request !== inventoryRequest) return;
			regions = [...response].sort((a, b) => a.name.localeCompare(b.name, 'ru'));
			const region =
				regions.find((r) => r.region_id === regionId) ?? regions.find((r) => r.name === 'Москва') ?? regions[0];
			if (region) {
				regionId = region.region_id;
				void loadNumbers(category, regionId, false);
				return;
			}
		} catch (err) {
			if (request !== inventoryRequest) return;
			regions = [];
			inventoryError = getErrorMessage(err, m.errors_loadingdata());
		}
		regionId = '';
		selectedCode = '';
		numbers = [];
		loading = null;
	}

	async function loadNumbers(category: string, region: string, keepSelection: boolean) {
		const seq = ++inventoryRequest;
		loading = 'numbers';
		inventoryError = '';
		try {
			const response = await rentalNumbers({
				query: { country_code: COUNTRY, category_name: category, region_id: region, limit: NUMBER_LIMIT },
				throwOnError: true
			});
			if (seq !== inventoryRequest) return;
			numbers = response;
			if (!keepSelection) selectedCode = response[0]?.id ?? '';
			else if (!response.some((number) => number.id === selectedCode)) selectedCode = '';
		} catch (err) {
			if (seq !== inventoryRequest) return;
			numbers = [];
			if (!keepSelection) selectedCode = '';
			inventoryError = getErrorMessage(err, m.errors_loadingdata());
		} finally {
			if (seq === inventoryRequest) loading = null;
		}
	}

	function refreshNumbers() {
		if (regionId) void loadNumbers(resolvedCategoryName, regionId, true);
		else void loadRegions(resolvedCategoryName);
	}

	function handleClose() {
		if (isSubmitting) return;
		reset();
		onClose();
	}

	function goToTopup(e: MouseEvent) {
		if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
		e.preventDefault();
		reset();
		onClose();
		goto('/dashboard/settings?tab=billing');
	}

	async function handleSubmit(e: Event) {
		e.preventDefault();
		if (!resolvedCategoryName || !regionId || !selected || loading !== null || insufficientBalance || isSubmitting)
			return;

		isSubmitting = true;
		try {
			const body: PhoneNumberRentalRequest = {
				country_code: COUNTRY,
				category_name: resolvedCategoryName,
				region_id: regionId,
				number_code: selectedCode,
				friendly_name: friendlyName.trim() || undefined,
				assistant_id: assistantId || undefined,
				capabilities: { voice: true, sms: false }
			};
			const created = await rentPhoneNumber({ body, throwOnError: true });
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
			<Radio class="text-primary mt-0.5 h-5 w-5 shrink-0" strokeWidth={1.75} />
			<p class="text-muted-foreground text-sm">{m.settings_phonerental_intro()}</p>
		</div>

		{#if isLoadingCatalog}
			<div class="flex items-center justify-center py-8">
				<Spinner size="sm" class="mr-2" />
				<span class="text-muted-foreground text-sm">{m.settings_phonerental_loading()}</span>
			</div>
		{:else if catalogFailed}
			<div class="space-y-3">
				<Alert variant="error">{m.settings_phonerental_catalog_unavailable()}</Alert>
				<Button variant="outline" size="sm" type="button" onclick={() => void loadCatalog()}>
					{m.common_retry()}
				</Button>
			</div>
		{:else}
			<div class="space-y-2">
				<Label for="rentalRegion">{m.settings_phonerental_region()}</Label>
				<SearchSelect
					id="rentalRegion"
					bind:value={regionId}
					onchange={(region) => void loadNumbers(resolvedCategoryName, region, false)}
					disabled={isSubmitting || loading === 'regions' || regions.length === 0}
					options={regionOptions}
					placeholder={loading === 'regions'
						? m.settings_phonerental_loading_regions()
						: m.settings_phonerental_region_placeholder()}
					searchPlaceholder={m.settings_phonerental_region_search()}
					emptyText={m.settings_phonerental_region_empty()}
				/>
			</div>

			<div class="space-y-2">
				<Label for="rentalTier">{m.settings_phonerental_category()}</Label>
				<Select
					id="rentalTier"
					bind:value={tierCode}
					disabled={isSubmitting}
					options={tierOptions}
					onchange={() => void loadRegions(resolvedCategoryName)}
				/>
				<p class="text-muted-foreground text-xs">{m.settings_phonerental_category_hint()}</p>
			</div>

			<div class="space-y-2">
				<div class="flex items-center justify-between gap-2">
					<Label>{m.settings_phonerental_number()}</Label>
					<button
						type="button"
						onclick={refreshNumbers}
						disabled={isSubmitting || loading !== null}
						class="text-muted-foreground hover:bg-muted inline-flex min-h-8 items-center gap-1 rounded-full px-3 py-1 text-xs font-medium transition-colors disabled:opacity-50 pointer-coarse:min-h-11"
						aria-label={m.settings_phonerental_refresh()}
						title={m.settings_phonerental_refresh()}
					>
						<RefreshCw class="h-3.5 w-3.5 {loading !== null ? 'animate-spin' : ''}" strokeWidth={2} />
						{m.settings_phonerental_refresh()}
					</button>
				</div>

				<div class="grid" aria-busy={loading !== null}>
					{#if numbers.length}
						<div
							class:invisible={loading !== null}
							inert={loading !== null}
							class="col-start-1 row-start-1 max-h-64 space-y-1 overflow-y-auto rounded-lg border p-1.5"
						>
							{#each numbers as n (n.id)}
								{@const isSelected = selectedCode === n.id}
								<button
									type="button"
									onclick={() => (selectedCode = n.id)}
									disabled={isSubmitting}
									aria-pressed={isSelected}
									class="selection-surface flex w-full items-center justify-between gap-3 rounded-full px-4 py-2 text-left pointer-coarse:min-h-11"
								>
									<span class="flex min-w-0 items-center gap-2">
										<Check
											class="text-primary h-4 w-4 shrink-0 {isSelected ? '' : 'invisible'}"
											strokeWidth={2.5}
											aria-hidden="true"
										/>
										<span class="truncate font-mono text-sm">{formatRuPhone(n.phone_number)}</span>
									</span>
									<span class="text-muted-foreground shrink-0 text-xs tabular-nums">
										{m.settings_phonerental_costvalue({ monthly: formatMinorAsMajor(n.monthly_fee_minor) })}
									</span>
								</button>
							{/each}
						</div>
					{/if}
					{#if loading !== null}
						<div class="text-muted-foreground col-start-1 row-start-1 flex items-center justify-center py-8 text-sm">
							<Spinner size="sm" class="mr-2" />
							{m.settings_phonerental_loading_numbers()}
						</div>
					{:else if inventoryError}
						<Alert variant="error">{inventoryError}</Alert>
					{:else if numbers.length === 0}
						<Alert>{regions.length ? m.settings_phonerental_no_numbers() : m.settings_phonerental_no_regions()}</Alert>
					{/if}
				</div>
			</div>

			<div class="space-y-2">
				<Label for="rentalAssistantId">{m.settings_inboundassistant()}</Label>
				<Select
					id="rentalAssistantId"
					bind:value={assistantId}
					disabled={isSubmitting}
					placeholder={m.settings_noassistant()}
					options={[
						{ value: '', label: m.settings_noassistant() },
						...assistants.map((a) => ({ value: a.id, label: a.name }))
					]}
				/>
				<p class="text-muted-foreground text-xs">{m.settings_inboundassistanthint()}</p>
			</div>

			<div class="space-y-2">
				<Label for="rentalFriendlyName">{m.settings_friendlyname()}</Label>
				<Input
					id="rentalFriendlyName"
					bind:value={friendlyName}
					placeholder={m.settings_friendlynameplaceholder()}
					disabled={isSubmitting}
				/>
			</div>

			{#if selected}
				<div class:invisible={loading !== null} class="bg-muted/30 space-y-1.5 rounded-lg p-3 text-sm">
					<div class="flex justify-between">
						<span class="text-muted-foreground">{m.settings_phonerental_costlabel()}</span>
						<span class="font-medium">
							{m.settings_phonerental_costvalue({ monthly: formatMinorAsMajor(monthlyFee) })}
						</span>
					</div>
					{#if setupFee > 0}
						<div class="flex justify-between">
							<span class="text-muted-foreground">{m.settings_phonerental_setuplabel()}</span>
							<span class="font-medium">{formatCostMinor(setupFee)}</span>
						</div>
						<div class="border-border flex justify-between border-t pt-1.5 font-semibold">
							<span>{m.settings_phonerental_total()}</span>
							<span>{formatCostMinor(totalDue)}</span>
						</div>
					{/if}
					<p class="text-muted-foreground border-border mt-2 border-t pt-2 text-xs">
						{m.settings_phonerental_billing_note()}
					</p>
				</div>
				{#if insufficientBalance && loading === null}
					<Alert variant="warning">
						{m.settings_phonerental_insufficient({
							balance: formatMinorAsMajor(balanceMinor ?? 0),
							total: formatMinorAsMajor(totalDue)
						})}
						<a
							href="/dashboard/settings?tab=billing"
							onclick={goToTopup}
							class="text-primary font-medium underline-offset-2 hover:underline"
						>
							{m.settings_phonerental_topup()}
						</a>
					</Alert>
				{/if}
			{/if}
		{/if}

		<ActionGroup layout="stack" class="border-t pt-4 sm:justify-end">
			{#if !catalogFailed}
				<Button
					type="submit"
					loading={isSubmitting}
					disabled={isSubmitting ||
						isLoadingCatalog ||
						loading !== null ||
						!selected ||
						!regionId ||
						insufficientBalance}
				>
					{#if isSubmitting}
						{m.settings_phonerental_renting()}
					{:else if selected && loading === null}
						{m.settings_phonerental_confirm({ amount: formatMinorAsMajor(totalDue) })}
					{:else}
						{m.settings_phonerental_confirm_short()}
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
		title={m.settings_phonerental_title()}
		onOpenChange={(v) => {
			if (!v) handleClose();
		}}
	>
		{@render body()}
	</Dialog>
{/if}
