<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { rentalCatalog, rentalRegions, rentPhoneNumber } from '$lib/api/generated';
	import type {
		AssistantResponse as Assistant,
		PhoneNumberResponse as PhoneNumber,
		RentalCategorySchema,
		RentalRegionSchema,
		PhoneNumberRentalRequest
	} from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { getErrorMessage } from '$lib/utils';
	import { Alert } from '$lib/components/ui/alert';
	import { Button } from '$lib/components/ui/button';
	import { Dialog } from '$lib/components/ui/dialog';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { Spinner } from '$lib/components/ui/spinner';
	import { minorToMajor } from './helpers';

	interface Props {
		open: boolean;
		assistants: Assistant[];
		onAttached: (phone: PhoneNumber) => void;
		onClose: () => void;
	}

	let { open, assistants, onAttached, onClose }: Props = $props();

	// One country today (RU). Adding KZ/BY is a copy-paste in the option list
	// once the backend factory exposes them — frontend doesn't need branching.
	const COUNTRY = 'RU';

	let categories = $state<RentalCategorySchema[]>([]);
	let regions = $state<RentalRegionSchema[]>([]);
	let isLoadingCatalog = $state(false);
	let isLoadingRegions = $state(false);
	let isSubmitting = $state(false);

	let categoryName = $state<string>('');
	let regionId = $state<string>('');
	let friendlyName = $state('');
	let assistantId = $state('');

	const selectedCategory = $derived(categories.find((c) => c.name === categoryName) ?? null);
	const selectedRegion = $derived(regions.find((r) => r.region_id === regionId) ?? null);

	// Region carries the most accurate price (some categories vary by region);
	// fall back to category if region lookup hasn't completed yet.
	const monthlyFee = $derived(selectedRegion?.monthly_fee_minor ?? selectedCategory?.monthly_fee_minor ?? 0);
	const setupFee = $derived(selectedRegion?.setup_fee_minor ?? selectedCategory?.setup_fee_minor ?? 0);
	const totalDue = $derived(monthlyFee + setupFee);

	// Reset on every closed → open transition. Avoids stale form state on
	// re-open after cancel; matches the pattern in ByocSipDialog.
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
		categories = [];
		regions = [];
		categoryName = '';
		regionId = '';
		friendlyName = '';
		assistantId = '';
	}

	async function loadCatalog() {
		isLoadingCatalog = true;
		try {
			const response = await rentalCatalog({
				query: { country_code: COUNTRY },
				throwOnError: true
			});
			categories = response.categories;
			// Auto-select cheapest category — usually RU MOBILE — so the
			// customer sees a price preview without having to pick first.
			if (categories.length > 0 && !categoryName) {
				const cheapest = [...categories].sort((a, b) => a.monthly_fee_minor - b.monthly_fee_minor)[0];
				categoryName = cheapest.name;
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
		if (!categoryName || !regionId || isSubmitting) return;

		isSubmitting = true;
		try {
			const body: PhoneNumberRentalRequest = {
				country_code: COUNTRY,
				category_name: categoryName,
				region_id: regionId,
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

<Dialog
	{open}
	title={m.settings_phonerental_title()}
	onOpenChange={(v) => {
		if (!v) handleClose();
	}}
>
	<form onsubmit={handleSubmit} class="space-y-6">
		<div class="bg-muted/40 rounded-lg p-3">
			<p class="text-muted-foreground text-sm">{m.settings_phonerental_intro()}</p>
		</div>

		{#if isLoadingCatalog}
			<div class="flex items-center justify-center py-8">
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
		{:else}
			<div class="space-y-2">
				<Label for="rentalCategory">{m.settings_phonerental_category()}</Label>
				<Select
					id="rentalCategory"
					bind:value={categoryName}
					disabled={isSubmitting || categories.length === 0}
					placeholder={m.settings_phonerental_category_placeholder()}
					options={categories.map((c) => ({
						value: c.name,
						label: c.title
					}))}
				/>
			</div>

			<div class="space-y-2">
				<Label for="rentalRegion">{m.settings_phonerental_region()}</Label>
				<Select
					id="rentalRegion"
					bind:value={regionId}
					disabled={isSubmitting || isLoadingRegions || regions.length === 0}
					placeholder={isLoadingRegions
						? m.settings_phonerental_loading_regions()
						: m.settings_phonerental_region_placeholder()}
					options={regions.map((r) => ({ value: r.region_id, label: r.name }))}
				/>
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

			{#if selectedCategory}
				<div class="bg-muted/30 space-y-1.5 rounded-lg p-3 text-sm">
					<div class="flex justify-between">
						<span class="text-muted-foreground">{m.settings_phonerental_costlabel()}</span>
						<span class="font-medium">
							{m.settings_phonerental_costvalue({
								monthly: minorToMajor(monthlyFee)
							})}
						</span>
					</div>
					{#if setupFee > 0}
						<div class="flex justify-between">
							<span class="text-muted-foreground">{m.settings_phonerental_setuplabel()}</span>
							<span class="font-medium">{minorToMajor(setupFee)} ₽</span>
						</div>
					{/if}
					<p class="text-muted-foreground border-border mt-2 border-t pt-2 text-xs">
						{m.settings_phonerental_billing_note()}
					</p>
				</div>
			{/if}
		{/if}

		<div class="flex justify-end gap-2 border-t pt-4">
			<Button variant="outline" type="button" onclick={handleClose} disabled={isSubmitting}>
				{m.common_cancel()}
			</Button>
			{#if isLoadingCatalog || categories.length > 0}
				<Button type="submit" disabled={isSubmitting || isLoadingCatalog || !categoryName || !regionId}>
					{#if isSubmitting}
						<Spinner size="sm" class="mr-2" />
						{m.settings_phonerental_renting()}
					{:else}
						{m.settings_phonerental_confirm({ amount: minorToMajor(totalDue) })}
					{/if}
				</Button>
			{/if}
		</div>
	</form>
</Dialog>
