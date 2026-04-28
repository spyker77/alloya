<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { Dialog } from 'bits-ui';
	import { cn } from '$lib/utils';
	import { X } from 'lucide-svelte';
	import type { Snippet } from 'svelte';

	interface Props {
		open?: boolean;
		/** Accessible title (required for screen readers). Always a plain string. */
		title: string;
		/**
		 * Supporting copy shown under the title. Accepts either a plain string
		 * (for static dialogs) or a Snippet (for multi-step dialogs that need
		 * to render different markup per step without deriving strings in the
		 * parent). When both forms are passed the snippet wins.
		 */
		description?: string | Snippet;
		showHeader?: boolean;
		class?: string;
		children: Snippet;
		footer?: Snippet;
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
			class="glass-overlay data-[state=open]:animate-in data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0 fixed inset-0 z-50"
		/>
		<Dialog.Content
			class={cn(
				'glass border-border fixed top-[50%] left-[50%] z-50 max-h-[90dvh] w-full max-w-md translate-x-[-50%] translate-y-[-50%] overflow-y-auto rounded-xl border p-6 shadow-xl',
				className
			)}
		>
			<!-- Header -->
			{#if showHeader}
				<div class="mb-4 flex items-start justify-between gap-4">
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
				<div class="mt-6">
					{@render footer()}
				</div>
			{/if}
		</Dialog.Content>
	</Dialog.Portal>
</Dialog.Root>
