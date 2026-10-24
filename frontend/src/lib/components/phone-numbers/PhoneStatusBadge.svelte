<script lang="ts">
	import { Badge } from '#lib/components/ui/badge/index.js';
	import * as m from '#lib/i18n/messages-dashboard.js';
	import type { PhoneNumberStatusEnum } from '#lib/api/generated/index.js';
	import { statusPresentation } from './helpers';

	interface Props {
		status: PhoneNumberStatusEnum;
		class?: string;
	}

	let { status, class: classProp = '' }: Props = $props();

	const presentation = $derived(statusPresentation(status));

	function statusLabel(s: PhoneNumberStatusEnum): string {
		switch (s) {
			case 'provisioning':
				return m.settings_phonenumber_status_provisioning();
			case 'active':
				return m.settings_phonenumber_status_active();
			case 'suspended':
				return m.settings_phonenumber_status_suspended();
			case 'pooled':
				return m.settings_phonenumber_status_pooled();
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
