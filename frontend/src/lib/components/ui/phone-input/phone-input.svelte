<script lang="ts">
	import { getCountryCallingCode, type CountryCode } from 'libphonenumber-js/min';
	import { Input } from '#lib/components/ui/input/index.js';
	import type { InputVariantProps } from '#lib/components/ui/control-variants.js';
	import type { CountryCodeEnum } from '#lib/api/generated/index.js';
	import { cn } from '#lib/utils/index.js';
	import { tick, type Snippet } from 'svelte';
	import type { FormEventHandler, HTMLInputAttributes } from 'svelte/elements';
	import {
		canonicalize,
		countDigitsBefore,
		deriveDisplay,
		formatNational,
		positionAtDigitCount,
		stripPrefixes
	} from './phone-input-helpers';

	type Props = Omit<HTMLInputAttributes, 'value' | 'type' | 'inputmode' | 'autocomplete'> & {
		country?: CountryCodeEnum;
		value?: string;
		invalid?: boolean;
		class?: string;
		shape?: InputVariantProps['shape'];
		wrapperClass?: string;
		leadingIcon?: Snippet;
	};

	let {
		value = $bindable(''),
		country = 'RU',
		class: className,
		wrapperClass,
		leadingIcon,
		oninput,
		...rest
	}: Props = $props();

	const lpnCountry = $derived(country as CountryCode);
	const callingCode = $derived(`+${getCountryCallingCode(lpnCountry)}`);

	let displayValue = $state('');

	$effect(() => {
		if (value !== canonicalize(displayValue, lpnCountry)) {
			displayValue = deriveDisplay(value, lpnCountry);
		}
	});

	const handleInput: FormEventHandler<HTMLInputElement> = (e) => {
		const inputEl = e.currentTarget;
		const raw = inputEl.value;

		const caretBefore = inputEl.selectionStart ?? raw.length;
		const digitsLeftOfCaret = countDigitsBefore(raw, caretBefore);

		const national = stripPrefixes(raw, lpnCountry);
		const formatted = formatNational(national, lpnCountry);
		displayValue = formatted;
		value = canonicalize(displayValue, lpnCountry);

		oninput?.(e);
		void tick().then(() => {
			if (!inputEl.isConnected) return;
			const restored = positionAtDigitCount(formatted, digitsLeftOfCaret);
			inputEl.setSelectionRange(restored, restored);
		});
	};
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
