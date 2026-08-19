<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import type { PhoneNumberResponse as PhoneNumber } from '$lib/api/generated';
	import { Alert } from '$lib/components/ui/alert';
	import { Badge } from '$lib/components/ui/badge';
	import { Button } from '$lib/components/ui/button';
	import { Dialog } from '$lib/components/ui/dialog';
	import { Check, Copy } from 'lucide-svelte';
	import { toast } from 'svelte-sonner';
	import { COPY_FEEDBACK_DURATION_MS } from '$lib/constants';
	import { copyText } from '$lib/utils';
	import { FORWARDING_CANCEL_CODE, FORWARDING_MODES, forwardingDialCode, type ForwardingMode } from './forwarding';

	interface Props {
		phone: PhoneNumber | null;
		onClose: () => void;
	}

	let { phone, onClose }: Props = $props();

	const open = $derived(phone !== null);

	const LABEL: Record<ForwardingMode, () => string> = {
		no_answer: m.settings_phonefwd_mode_no_answer,
		busy: m.settings_phonefwd_mode_busy,
		unreachable: m.settings_phonefwd_mode_unreachable,
		unconditional: m.settings_phonefwd_mode_unconditional
	};
	const HINT: Record<ForwardingMode, () => string> = {
		no_answer: m.settings_phonefwd_mode_no_answer_hint,
		busy: m.settings_phonefwd_mode_busy_hint,
		unreachable: m.settings_phonefwd_mode_unreachable_hint,
		unconditional: m.settings_phonefwd_mode_unconditional_hint
	};

	const options = $derived(
		phone
			? FORWARDING_MODES.map((mode) => ({
					mode,
					label: LABEL[mode](),
					hint: HINT[mode](),
					code: forwardingDialCode(mode, phone.phone_number)
				}))
			: []
	);

	let copied = $state<string | null>(null);

	async function copyCode(code: string) {
		if (!(await copyText(code))) {
			toast.error(m.settings_phonefwd_copy_failed());
			return;
		}
		copied = code;
		toast.success(m.settings_phonefwd_copied());
		setTimeout(() => (copied = null), COPY_FEEDBACK_DURATION_MS);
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
			<Alert variant="success">
				{m.settings_phonefwd_instructions_success({
					marketed: phone.marketed_number ?? '',
					receiver: phone.phone_number
				})}
			</Alert>

			<div class="space-y-3">
				<p class="text-sm font-medium">{m.settings_phonefwd_instructions_step1()}</p>
				<p class="text-muted-foreground text-sm">
					{m.settings_phonefwd_instructions_step1_detail({ marketed: phone.marketed_number ?? '' })}
				</p>

				<ul class="space-y-2">
					{#each options as option (option.mode)}
						<li class="bg-muted border-border rounded-lg border p-3">
							<div class="flex flex-wrap items-center gap-2">
								<span class="text-sm font-medium">{option.label}</span>
								{#if option.mode === 'no_answer'}
									<Badge variant="secondary">{m.settings_phonefwd_recommended()}</Badge>
								{/if}
							</div>
							<p class="text-muted-foreground mt-1 text-xs">{option.hint}</p>
							<div class="mt-2 flex items-center justify-between gap-3">
								<code class="text-sm font-semibold break-all">{option.code}</code>
								<Button
									variant="outline"
									size="sm"
									type="button"
									onclick={() => copyCode(option.code)}
									aria-label={m.settings_phonefwd_copy_dialcode()}
								>
									{#if copied === option.code}
										<Check class="h-4 w-4" strokeWidth={2} />
									{:else}
										<Copy class="h-4 w-4" strokeWidth={2} />
									{/if}
								</Button>
							</div>
						</li>
					{/each}
				</ul>

				<p class="text-muted-foreground text-xs">{m.settings_phonefwd_instructions_carriers()}</p>
				<p class="text-xs">
					<a
						href="/solutions/call-forwarding"
						target="_blank"
						rel="noopener"
						class="text-primary font-medium hover:underline"
					>
						{m.settings_phonefwd_guide_link()} →
					</a>
				</p>
				<p class="text-muted-foreground text-xs">{m.settings_phonefwd_instructions_mts_caveat()}</p>
				<p class="text-muted-foreground text-xs">
					{m.settings_phonefwd_instructions_cancel({ code: FORWARDING_CANCEL_CODE })}
				</p>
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
