<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import type { PhoneNumberResponse as PhoneNumber } from '$lib/api/generated';
	import { Button } from '$lib/components/ui/button';
	import { Dialog } from '$lib/components/ui/dialog';
	import { Check, Copy } from 'lucide-svelte';
	import { toast } from 'svelte-sonner';
	import { COPY_FEEDBACK_DURATION_MS } from '$lib/constants';

	interface Props {
		phone: PhoneNumber | null;
		onClose: () => void;
	}

	let { phone, onClose }: Props = $props();

	const open = $derived(phone !== null);
	// "**21*<receiver>#" — the GSM call-forward-unconditional MMI code that
	// works on all major RU carriers (МТС / Билайн / Мегафон / Tele2 / Yota).
	const dialCode = $derived(phone ? `**21*${phone.phone_number}#` : '');

	let copied = $state(false);

	async function copyDialCode() {
		try {
			await navigator.clipboard.writeText(dialCode);
			copied = true;
			toast.success(m.settings_phonefwd_copied());
			setTimeout(() => (copied = false), COPY_FEEDBACK_DURATION_MS);
		} catch {
			toast.error(m.settings_phonefwd_copy_failed());
		}
	}
</script>

<Dialog
	{open}
	title={m.settings_phonefwd_instructions_title()}
	onOpenChange={(v) => {
		if (!v) onClose();
	}}
>
	{#if phone}
		<div class="space-y-5">
			<div class="bg-success/10 border-success/40 rounded-lg border p-3">
				<p class="text-success-foreground text-sm">
					{m.settings_phonefwd_instructions_success({
						marketed: phone.marketed_number ?? '',
						receiver: phone.phone_number
					})}
				</p>
			</div>

			<div class="space-y-3">
				<p class="text-sm font-medium">{m.settings_phonefwd_instructions_step1()}</p>
				<p class="text-muted-foreground text-sm">
					{m.settings_phonefwd_instructions_step1_detail()}
				</p>

				<div class="bg-muted border-border flex items-center justify-between gap-3 rounded-lg border p-3">
					<code class="text-base font-semibold">{dialCode}</code>
					<Button
						variant="outline"
						size="sm"
						type="button"
						onclick={copyDialCode}
						aria-label={m.settings_phonefwd_copy_dialcode()}
					>
						{#if copied}
							<Check class="h-4 w-4" strokeWidth={2} />
						{:else}
							<Copy class="h-4 w-4" strokeWidth={2} />
						{/if}
					</Button>
				</div>

				<p class="text-muted-foreground text-xs">{m.settings_phonefwd_instructions_carriers()}</p>
			</div>

			<div class="space-y-2 border-t pt-4">
				<p class="text-sm font-medium">{m.settings_phonefwd_instructions_step2()}</p>
				<p class="text-muted-foreground text-sm">
					{m.settings_phonefwd_instructions_step2_detail({ marketed: phone.marketed_number ?? '' })}
				</p>
			</div>

			<div class="flex justify-end border-t pt-4">
				<Button type="button" onclick={onClose}>{m.common_done()}</Button>
			</div>
		</div>
	{/if}
</Dialog>
