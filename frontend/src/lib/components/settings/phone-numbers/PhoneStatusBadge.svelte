<script lang="ts">
	import { Badge } from '$lib/components/ui/badge';
	import * as m from '$lib/i18n/messages-dashboard';
	import type { PhoneNumberStatusEnum } from '$lib/api/generated';
	import { statusPresentation } from './helpers';

	interface Props {
		status: PhoneNumberStatusEnum;
		class?: string;
	}

	let { status, class: classProp = '' }: Props = $props();

	const presentation = $derived(statusPresentation(status));

	function statusLabel(s: PhoneNumberStatusEnum): string {
		switch (s) {
			case 'pending':
				return m.settings_phonenumber_status_pending();
			case 'provisioning':
				return m.settings_phonenumber_status_provisioning();
			case 'active':
				return m.settings_phonenumber_status_active();
			case 'suspended':
				return m.settings_phonenumber_status_suspended();
			case 'releasing':
				return m.settings_phonenumber_status_releasing();
			case 'released':
				return m.settings_phonenumber_status_released();
			case 'failed':
				return m.settings_phonenumber_status_failed();
		}
	}
</script>

<Badge variant={presentation.variant} class="inline-flex items-center gap-1.5 {classProp}">
	<presentation.icon class="h-3 w-3 {presentation.animated ? 'animate-spin' : ''}" strokeWidth={2} aria-hidden="true" />
	{statusLabel(status)}
</Badge>
