<script lang="ts">
	import * as mWebsite from '#lib/i18n/messages-website.js';
	import * as mShared from '#lib/i18n/messages-shared.js';
	const m = { ...mShared, ...mWebsite };
	import { Button } from '#lib/components/ui/button/index.js';
	import { PhoneInput } from '#lib/components/ui/phone-input/index.js';
	import HoneypotField from '#lib/components/HoneypotField.svelte';
	import { Phone } from '@lucide/svelte';
	import { isValidE164 } from '#lib/utils/index.js';

	let {
		instanceId,
		phoneNumber = $bindable(''),
		faxNumber = $bindable(''),
		onsubmit
	}: {
		instanceId: string;
		phoneNumber?: string;
		faxNumber?: string;
		onsubmit: () => void;
	} = $props();
</script>

<form
	onsubmit={(event) => {
		event.preventDefault();
		if (isValidE164(phoneNumber)) onsubmit();
	}}
	class="w-full"
>
	<HoneypotField id="demo-call-fax-{instanceId}" bind:value={faxNumber} />
	<label for="test-call-phone-{instanceId}" class="sr-only">{m.website_testcall_phonelabel()}</label>
	<div
		class="border-input bg-background focus-within:border-primary focus-within:ring-primary/20 flex h-14 w-full items-center rounded-full border pr-1.5 pl-1.5 shadow-[var(--shadow-inset)] transition-colors focus-within:ring-2 [&_input]:focus-visible:ring-0 [&_input]:focus-visible:ring-offset-0"
	>
		<PhoneInput
			id="test-call-phone-{instanceId}"
			bind:value={phoneNumber}
			placeholder={m.common_phone_placeholder()}
			enterkeyhint="send"
			shape="bare"
			wrapperClass="min-w-0 flex-1 text-base"
			class="h-full pl-15"
		>
			{#snippet leadingIcon()}<Phone class="h-4.5 w-4.5" />{/snippet}
		</PhoneInput>
		<Button type="submit" class="shrink-0" disabled={!isValidE164(phoneNumber)}>{m.website_testcall_submit()}</Button>
	</div>
</form>
<p class="text-muted-foreground mt-2 text-sm">{m.website_testcall_consent()}</p>
