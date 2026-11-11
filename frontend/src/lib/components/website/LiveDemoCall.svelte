<script lang="ts">
	import type { Snippet } from 'svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import { Tooltip } from '#lib/components/ui/tooltip/index.js';
	import { CONTACTS } from '#lib/identity.js';
	import * as m from '#lib/i18n/messages-website.js';
	import * as shared from '#lib/i18n/messages-shared.js';
	import { cn } from '#lib/utils/index.js';
	import { formatRuPhone } from '#lib/utils/format.js';
	import { createCopyFeedback } from '#lib/utils/copy-feedback.svelte.js';
	import { reachGoal, MetrikaGoal } from '#lib/utils/metrika.js';

	let { class: className, children }: { class?: string; children?: Snippet } = $props();
	const feedback = createCopyFeedback();
	const copied = $derived(feedback.isCopied(CONTACTS.DEMO_PHONE));
</script>

<div class={cn('mx-auto mt-10 w-full max-w-2xl text-center', className)} data-live-demo-call>
	<div class="mb-3 flex justify-center">
		<Tooltip content={copied ? shared.common_copied() : m.website_demo_copy_number()} ignoreNonKeyboardFocus>
			{#snippet trigger({ props })}
				<Button
					{...props}
					variant="ghost"
					class="text-base tabular-nums"
					aria-label={copied
						? shared.common_copied()
						: `${m.website_demo_copy_number()}: ${formatRuPhone(CONTACTS.DEMO_PHONE)}`}
					onclick={() => feedback.copy(CONTACTS.DEMO_PHONE)}
				>
					<span class="grid" aria-hidden="true">
						<span class="col-start-1 row-start-1" class:invisible={copied}>{formatRuPhone(CONTACTS.DEMO_PHONE)}</span>
						<span class="col-start-1 row-start-1" class:invisible={!copied}>{shared.common_copied()}</span>
					</span>
				</Button>
			{/snippet}
		</Tooltip>
	</div>
	<ActionGroup layout={children ? 'adaptive' : 'compact'} class="justify-center">
		<Button
			href={`tel:${CONTACTS.DEMO_PHONE}`}
			size="lg"
			class={children ? 'px-8' : 'text-base'}
			aria-label={`${m.website_demo_phone_label()}: ${formatRuPhone(CONTACTS.DEMO_PHONE)}`}
			onclick={() => reachGoal(MetrikaGoal.DemoPhoneClick)}
		>
			{m.website_demo_phone_label()}
		</Button>
		{@render children?.()}
	</ActionGroup>
	<span class="sr-only" role="status">{copied ? shared.common_copied() : ''}</span>
</div>
