<script lang="ts">
	import { getCountryCallingCode, type CountryCode } from 'libphonenumber-js/min';
	import { Input } from '$lib/components/ui/input';
	import type { CountryCodeEnum } from '$lib/api/generated';
	import { cn } from '$lib/utils';
	import { tick, type Snippet } from 'svelte';
	import type { HTMLInputAttributes } from 'svelte/elements';
	import {
		canonicalize,
		countDigitsBefore,
		deriveDisplay,
		formatNational,
		positionAtDigitCount,
		stripPrefixes
	} from './phone-input-helpers';

	// `wrapperClass` styles the outer container (typography goes here so the +7
	// prefix and the input share a font-size via inheritance). `class` targets
	// the inner <input> — same semantics as the base Input component.
	type Props = Omit<HTMLInputAttributes, 'value' | 'type' | 'inputmode' | 'autocomplete'> & {
		country?: CountryCodeEnum;
		value?: string;
		class?: string;
		wrapperClass?: string;
		leadingIcon?: Snippet;
	};

	let { value = $bindable(''), country = 'RU', class: className, wrapperClass, leadingIcon, ...rest }: Props = $props();

	// CountryCodeEnum is a strict subset of libphonenumber's CountryCode union.
	const lpnCountry = $derived(country as CountryCode);
	const callingCode = $derived(`+${getCountryCallingCode(lpnCountry)}`);

	let displayValue = $state('');

	$effect(() => {
		if (value !== canonicalize(displayValue, lpnCountry)) {
			displayValue = deriveDisplay(value, lpnCountry);
		}
	});

	function handleInput(e: Event) {
		const inputEl = e.target as HTMLInputElement;
		const raw = inputEl.value;

		const caretBefore = inputEl.selectionStart ?? raw.length;
		const digitsLeftOfCaret = countDigitsBefore(raw, caretBefore);

		const national = stripPrefixes(raw, lpnCountry);
		const formatted = formatNational(national, lpnCountry);
		displayValue = formatted;
		value = canonicalize(displayValue, lpnCountry);

		void tick().then(() => {
			if (!inputEl.isConnected) return;
			const restored = positionAtDigitCount(formatted, digitsLeftOfCaret);
			inputEl.setSelectionRange(restored, restored);
		});
	}
</script>

<Input
	type="tel"
	inputmode="tel"
	autocomplete="tel-national"
	value={displayValue}
	oninput={handleInput}
	{wrapperClass}
	class={cn(leadingIcon ? 'pl-16' : 'pl-9', className)}
	{...rest}
>
	{#snippet leftAdornment()}
		{#if leadingIcon}
			<span class="text-muted-foreground mr-2 flex items-center">
				{@render leadingIcon()}
			</span>
		{/if}
		<span aria-hidden="true" class="tabular-nums select-none">{callingCode}</span>
	{/snippet}
</Input>
