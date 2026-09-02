<script lang="ts">
	import AloeHandsetIcon from './AloeHandsetIcon.svelte';
	import { cn } from '$lib/utils';

	interface Props {
		href?: string;
		showText?: boolean;
		variant?: 'default' | 'hero';
		current?: boolean;
		class?: string;
	}

	let { href, showText = true, variant = 'default', current = false, class: className }: Props = $props();
</script>

{#if variant === 'hero'}
	<!-- Auth / hero layout: large centered icon with glow + brand name below -->
	{#snippet heroContent()}
		<div class="mx-auto mb-4 flex h-16 w-16 items-center justify-center sm:mb-6">
			<div
				class="bg-primary shadow-primary/30 relative flex h-14 w-14 items-center justify-center rounded-2xl shadow-lg"
			>
				<AloeHandsetIcon class="h-7 w-7 text-white" />
				<!-- Glow effect -->
				<div class="bg-primary absolute inset-0 rounded-2xl opacity-50 blur-xl"></div>
			</div>
		</div>
		{#if showText}
			<div class="mb-2">
				<span class="font-display text-primary text-3xl font-bold tracking-tight">аллоя</span>
			</div>
		{/if}
	{/snippet}

	{#if href}
		<a
			{href}
			aria-current={current ? 'page' : undefined}
			class={cn('flex flex-col items-center text-center', className)}
		>
			{@render heroContent()}
		</a>
	{:else}
		<div class={cn('flex flex-col items-center text-center', className)}>
			{@render heroContent()}
		</div>
	{/if}
{:else}
	<!-- Navigation layout: compact horizontal icon + text -->
	{#snippet content()}
		<div class="bg-primary shadow-primary/20 flex h-9 w-9 items-center justify-center rounded-lg shadow-lg">
			<AloeHandsetIcon class="h-5 w-5 text-white" />
		</div>
		{#if showText}
			<span class="font-display text-primary text-lg font-bold">аллоя</span>
		{/if}
	{/snippet}

	{#if href}
		<a {href} aria-current={current ? 'page' : undefined} class={cn('flex items-center gap-2.5', className)}>
			{@render content()}
		</a>
	{:else}
		<div class={cn('flex items-center gap-2.5', className)}>
			{@render content()}
		</div>
	{/if}
{/if}
