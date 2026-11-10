<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { cn } from '#lib/utils/index.js';
	import { Eye, EyeOff } from '@lucide/svelte';
	import type { HTMLInputAttributes } from 'svelte/elements';

	type Props = Omit<HTMLInputAttributes, 'value' | 'type'> & {
		class?: string;
		value?: string | null;
		invalid?: boolean;
	};

	let { value = $bindable(''), class: className, disabled, id, ...restProps }: Props = $props();

	let visible = $state(false);
	let capsLockOn = $state(false);

	function onKeyEvent(e: KeyboardEvent) {
		capsLockOn = e.getModifierState('CapsLock');
	}

	const capsId = $derived(id ? `${id}-capslock` : undefined);
</script>

<Input
	{id}
	type={visible ? 'text' : 'password'}
	bind:value
	class={cn('pr-14', className)}
	{disabled}
	aria-describedby={capsLockOn ? capsId : undefined}
	onkeydown={onKeyEvent}
	onkeyup={onKeyEvent}
	{...restProps}
>
	{#snippet rightAdornment()}
		<button
			type="button"
			onclick={() => (visible = !visible)}
			tabindex={-1}
			{disabled}
			aria-label={visible ? m.auth_hidepassword() : m.auth_showpassword()}
			aria-pressed={visible}
			class="text-muted-foreground hover:text-foreground pointer-events-auto -mr-2 flex h-11 w-11 items-center justify-center rounded-full transition-colors focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50"
		>
			{#if visible}
				<EyeOff class="h-4 w-4" />
			{:else}
				<Eye class="h-4 w-4" />
			{/if}
		</button>
	{/snippet}
</Input>

{#if capsLockOn}
	<p id={capsId} role="status" aria-live="polite" class="text-warning-700 mt-1 text-xs">
		{m.auth_capslockon()}
	</p>
{/if}
