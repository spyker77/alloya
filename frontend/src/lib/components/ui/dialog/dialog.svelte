<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { Dialog } from 'bits-ui';
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import { cn } from '#lib/utils/index.js';
	import { ChevronLeft, X } from '@lucide/svelte';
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
		onCloseAutoFocus?: (event: Event) => void;
		dismissible?: boolean;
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
		onOpenChange,
		onCloseAutoFocus,
		dismissible = true
	}: Props = $props();

	function handleOpenChange(value: boolean) {
		open = value;
		onOpenChange?.(value);
	}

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
			{onCloseAutoFocus}
			escapeKeydownBehavior={dismissible ? 'close' : 'ignore'}
			interactOutsideBehavior={dismissible ? 'close' : 'ignore'}
			class={cn(
				'glass border-border shadow-soft-lg @container fixed top-[max(5dvh,env(safe-area-inset-top))] right-[max(1rem,env(safe-area-inset-right))] bottom-[max(5dvh,env(safe-area-inset-bottom))] left-[max(1rem,env(safe-area-inset-left))] z-(--z-modal) m-auto h-fit max-h-[calc(100dvh-max(5dvh,env(safe-area-inset-top))-max(5dvh,env(safe-area-inset-bottom)))] max-w-md overflow-y-auto rounded-xl border p-6',
				className
			)}
		>
			{#if showHeader}
				<div class="mb-4 flex items-start justify-between gap-4">
					<div class="flex min-w-0 flex-1 items-start gap-2">
						{#if onBack}
							<button
								type="button"
								onclick={onBack}
								aria-label={backLabel ?? m.common_goback()}
								class="text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:ring-primary -ml-1.5 inline-flex shrink-0 items-center justify-center rounded-lg p-1 transition-colors focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:outline-none pointer-coarse:min-h-11 pointer-coarse:min-w-11"
							>
								<ChevronLeft class="h-5 w-5" />
							</button>
						{/if}
						<div class="min-w-0 flex-1">
							<Dialog.Title class="text-xl font-semibold break-words">{title}</Dialog.Title>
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
						disabled={!dismissible}
						class="text-muted-foreground hover:bg-muted hover:text-foreground inline-flex shrink-0 items-center justify-center rounded-lg p-1.5 transition-colors disabled:pointer-events-none disabled:opacity-50 pointer-coarse:h-11 pointer-coarse:w-11"
					>
						<X class="h-4 w-4" />
						<span class="sr-only">{m.common_close()}</span>
					</Dialog.Close>
				</div>
			{:else}
				<Dialog.Title class="sr-only">{title}</Dialog.Title>
			{/if}

			{@render children()}

			{#if footer}
				<ActionGroup layout="stack" class="mt-6 empty:mt-0 sm:justify-end">
					{@render footer()}
				</ActionGroup>
			{/if}
		</Dialog.Content>
	</Dialog.Portal>
</Dialog.Root>
