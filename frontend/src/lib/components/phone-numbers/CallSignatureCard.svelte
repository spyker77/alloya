<script lang="ts">
	import { formatRuPhone } from '#lib/utils/format.js';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { CallSignatureStatus } from '#lib/constants.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Phone } from '@lucide/svelte';
	import * as m from '#lib/i18n/messages-dashboard.js';
	import type { CallSignatureResponse } from '#lib/api/generated/index.js';
	import { signaturePresentation } from './helpers';

	interface Props {
		signature: CallSignatureResponse;
		displayNumber: string;
		showByocNote: boolean;
		onConnectOwnNumber: () => void;
	}

	let { signature, displayNumber, showByocNote, onConnectOwnNumber }: Props = $props();

	let previewOpen = $state(false);

	const presentation = $derived(signaturePresentation(signature.status));
	const previewHint = $derived(
		signature.status === CallSignatureStatus.PENDING
			? m.numbers_signature_preview_hint_pending()
			: m.numbers_signature_preview_hint()
	);
</script>

<div class="grid gap-4 @2xl:grid-cols-[minmax(0,1fr)_auto] @2xl:items-start">
	<Card>
		<CardHeader>
			<div class="flex flex-wrap items-center gap-3">
				<CardTitle>{m.numbers_signature_title()}</CardTitle>
				<Badge variant={presentation.variant} class="inline-flex items-center gap-1.5">
					<presentation.icon
						class="h-3 w-3 {presentation.animated ? 'animate-spin' : ''}"
						strokeWidth={2}
						aria-hidden="true"
					/>
					{presentation.label}
				</Badge>
			</div>
			<CardDescription>{m.numbers_signature_lead()}</CardDescription>
		</CardHeader>
		<CardContent>
			<div class="min-w-0 space-y-3">
				<p class="text-sm font-medium break-words">{m.numbers_signature_current({ label: signature.label })}</p>

				<div class="text-muted-foreground space-y-1 text-xs">
					<p>{m.numbers_signature_operator_note()}</p>
					<p>{m.numbers_signature_visibility()}</p>
					{#if showByocNote}
						<p>{m.numbers_signature_byoc_note()}</p>
					{:else}
						<p>{m.numbers_signature_own_brand()}</p>
					{/if}
				</div>

				<div class="flex flex-wrap items-center gap-x-4 gap-y-2 {showByocNote ? '@2xl:hidden' : ''}">
					<Button
						variant="link"
						class="h-auto p-0 text-xs @2xl:hidden pointer-coarse:min-h-11"
						onclick={() => (previewOpen = true)}
					>
						{m.numbers_signature_open_preview()}
					</Button>
					{#if !showByocNote}
						<Button variant="link" class="h-auto p-0 text-xs pointer-coarse:min-h-11" onclick={onConnectOwnNumber}>
							{m.numbers_signature_connect_own()}
						</Button>
					{/if}
				</div>
			</div>
		</CardContent>
	</Card>

	<div class="hidden flex-col items-center gap-3 @2xl:flex">
		{@render handset()}
		{#if signature.status === CallSignatureStatus.PENDING}
			<p class="text-muted-foreground max-w-[12.5rem] text-center text-xs text-balance">{previewHint}</p>
		{/if}
	</div>
</div>

<Dialog bind:open={previewOpen} title={m.numbers_signature_title()} description={previewHint}>
	<p class="sr-only">
		{m.numbers_signature_current({ label: signature.label })}
		{#if displayNumber}{formatRuPhone(displayNumber)}{/if}
	</p>
	<div class="flex flex-col items-center pt-2">
		{@render handset()}
	</div>
</Dialog>

{#snippet handset()}
	<div class="w-[12.5rem] select-none" aria-hidden="true">
		<div class="border-primary/40 bg-primary/10 shadow-soft-lg rounded-[2.4rem] border p-[2px]">
			<div class="relative overflow-hidden rounded-[2.25rem] bg-black">
				<div
					class="relative flex h-[26rem] flex-col bg-gradient-to-b from-zinc-700 via-zinc-900 to-black px-4 pt-2 pb-5 text-white"
				>
					<span class="absolute top-[0.6rem] left-1/2 h-[1.35rem] w-[3.9rem] -translate-x-1/2 rounded-full bg-black"
					></span>

					<div class="flex flex-1 flex-col items-center gap-1.5 pt-14 text-center">
						<p class="line-clamp-3 text-[1.35rem] leading-tight font-semibold text-balance break-words">
							{signature.label}
						</p>
						<p class="text-[0.8125rem] text-white/55">{m.numbers_signature_incoming()}</p>
						<p class="mt-0.5 text-xs whitespace-nowrap text-white/55">{formatRuPhone(displayNumber)}</p>
					</div>

					<div class="relative h-12 overflow-hidden rounded-full bg-white/10">
						<span class="absolute inset-y-1 left-1 flex h-10 w-10 items-center justify-center rounded-full bg-white">
							<Phone class="h-[1.1rem] w-[1.1rem] text-[#34C759]" fill="currentColor" stroke="none" />
						</span>
						<span class="slide-hint flex h-full items-center justify-center pr-4 pl-12 text-xs font-medium">
							{m.numbers_signature_answer()}
						</span>
					</div>
				</div>
			</div>
		</div>
	</div>
{/snippet}
