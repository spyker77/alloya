<script lang="ts">
	import * as m from '$lib/i18n/messages-shared';
	import { Dialog } from 'bits-ui';
	import { cn } from '$lib/utils';
	import { ChevronLeft, X } from 'lucide-svelte';
	import type { Snippet } from 'svelte';

	interface Props {
		open?: boolean;
		title: string;
		description?: string | Snippet;
		showHeader?: boolean;
		class?: string;
		children: Snippet;
		footer?: Snippet;
		onBack?: () => void;
		backLabel?: string;
		onOpenChange?: (open: boolean) => void;
	}

	let {
		open = $bindable(false),
		title,
		description,
		showHeader = true,
		class: className,
		children,
		footer,
		onBack,
		backLabel,
		onOpenChange
	}: Props = $props();

	function handleOpenChange(value: boolean) {
		open = value;
		onOpenChange?.(value);
	}

	// Snippets are functions at runtime; strings aren't. We use this to allow
	// ``description`` to accept either form without a separate prop.
	function isSnippet(value: string | Snippet | undefined): value is Snippet {
		return typeof value === 'function';
	}
</script>

<Dialog.Root bind:open onOpenChange={handleOpenChange}>
	<Dialog.Portal>
		<Dialog.Overlay
			class="glass-overlay data-[state=open]:animate-overlay-in data-[state=closed]:animate-overlay-out fixed inset-0 z-(--z-modal)"
		/>
		<Dialog.Content
			class={cn(
				'glass border-border shadow-soft-lg @container fixed top-[50%] left-[50%] z-(--z-modal) max-h-[90dvh] w-[calc(100%-2rem)] max-w-md translate-x-[-50%] translate-y-[-50%] overflow-y-auto rounded-xl border p-6',
				className
			)}
		>
			<!-- Header -->
			{#if showHeader}
				<div class="mb-4 flex items-start justify-between gap-4">
					<div class="flex min-w-0 flex-1 items-start gap-2">
						{#if onBack}
							<button
								type="button"
								onclick={onBack}
								aria-label={backLabel ?? m.common_goback()}
								class="text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:ring-primary -ml-1.5 shrink-0 rounded-lg p-1 transition-colors focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:outline-none"
							>
								<ChevronLeft class="h-5 w-5" />
							</button>
						{/if}
						<div class="min-w-0 flex-1">
							<Dialog.Title class="text-xl font-semibold">{title}</Dialog.Title>
							{#if description}
								<Dialog.Description class="text-muted-foreground mt-1 text-sm">
									{#if isSnippet(description)}
										{@render description()}
									{:else}
										{description}
									{/if}
								</Dialog.Description>
							{/if}
						</div>
					</div>
					<Dialog.Close
						class="text-muted-foreground hover:bg-muted hover:text-foreground shrink-0 rounded-lg p-1.5 transition-colors"
					>
						<X class="h-4 w-4" />
						<span class="sr-only">{m.common_close()}</span>
					</Dialog.Close>
				</div>
			{:else}
				<Dialog.Title class="sr-only">{title}</Dialog.Title>
			{/if}

			<!-- Body -->
			{@render children()}

			<!-- Footer -->
			{#if footer}
				<div class="mt-6 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end sm:gap-3">
					{@render footer()}
				</div>
			{/if}
		</Dialog.Content>
	</Dialog.Portal>
</Dialog.Root>
