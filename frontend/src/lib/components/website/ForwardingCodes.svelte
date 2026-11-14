<script lang="ts">
	import { Check, Copy } from '@lucide/svelte';
	import { FORWARDING_CODES } from '#lib/data/forwarding-operators.js';
	import * as shared from '#lib/i18n/messages-shared.js';
	import * as m from '#lib/i18n/messages-website.js';
	import { createCopyFeedback } from '#lib/utils/copy-feedback.svelte.js';

	const feedback = createCopyFeedback();
	const columns = [
		{ key: 'activate', label: m.website_forwarding_codes_col_activate() },
		{ key: 'check', label: m.website_forwarding_codes_col_check() },
		{ key: 'deactivate', label: m.website_forwarding_codes_col_deactivate() }
	] as const;
</script>

<div class="flex flex-col gap-4 sm:hidden">
	{#each FORWARDING_CODES as row (row.mode)}
		<div class="border-border/50 not-first:border-t not-first:pt-4">
			<p class="text-foreground text-sm font-semibold">{row.mode}</p>
			<div class="mt-2 flex flex-col gap-1">
				{#each columns as { key, label } (key)}
					{@const code = row[key]}
					<button
						type="button"
						onclick={() => feedback.copy(code)}
						data-pressable
						aria-label={`${shared.common_copy()}: ${label}, ${row.mode.toLowerCase()}, ${code}`}
						title={shared.common_copy()}
						class="hover:bg-muted focus-visible:ring-ring flex min-h-11 w-full items-center justify-between gap-3 rounded-full px-2 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none"
					>
						<span class="text-muted-foreground shrink-0 text-xs">{label}</span>
						<span class="flex items-center gap-2 font-mono text-sm">
							{code}
							{#if feedback.isCopied(code)}
								<Check class="text-success-700 h-4 w-4 shrink-0" aria-hidden="true" />
							{:else}
								<Copy class="text-muted-foreground h-4 w-4 shrink-0" aria-hidden="true" />
							{/if}
						</span>
					</button>
				{/each}
			</div>
		</div>
	{/each}
</div>

<div class="hidden overflow-x-auto sm:block">
	<table class="w-full text-sm">
		<thead>
			<tr class="text-muted-foreground text-left">
				<th class="pr-4 pb-3 font-medium">{m.website_forwarding_codes_col_mode()}</th>
				{#each columns as { key, label } (key)}
					<th class="pr-4 pb-3 font-medium last:pr-0">{label}</th>
				{/each}
			</tr>
		</thead>
		<tbody class="text-foreground">
			{#each FORWARDING_CODES as row (row.mode)}
				<tr class="border-border/50 border-t">
					<td class="py-3 pr-4">{row.mode}</td>
					{#each columns as { key, label } (key)}
						{@const code = row[key]}
						<td class="py-3 pr-4 last:pr-0">
							<button
								type="button"
								onclick={() => feedback.copy(code)}
								data-pressable
								aria-label={`${shared.common_copy()}: ${label}, ${row.mode.toLowerCase()}, ${code}`}
								title={shared.common_copy()}
								class="hover:bg-muted focus-visible:ring-ring inline-flex min-h-11 items-center gap-1.5 rounded-full px-1.5 font-mono text-xs transition-colors focus-visible:ring-2 focus-visible:outline-none sm:text-sm"
							>
								{code}
								{#if feedback.isCopied(code)}
									<Check class="text-success-700 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
								{:else}
									<Copy class="text-muted-foreground h-3.5 w-3.5 shrink-0" aria-hidden="true" />
								{/if}
							</button>
						</td>
					{/each}
				</tr>
			{/each}
		</tbody>
	</table>
</div>
<span class="sr-only" role="status">{feedback.copiedKey ? `${shared.common_copied()}: ${feedback.copiedKey}` : ''}</span
>
