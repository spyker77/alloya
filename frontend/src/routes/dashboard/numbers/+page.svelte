<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';

	const m = { ...mShared, ...mDashboard };

	import DashboardPageMeta from '#lib/components/DashboardPageMeta.svelte';
	import { PageHeader } from '#lib/components/ui/page-header/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { PhoneNumbers } from '#lib/components/phone-numbers/index.js';
	import { Plus } from '@lucide/svelte';

	let { data } = $props();

	let showAddWizard = $state(false);
</script>

<DashboardPageMeta title={m.settings_phonenumbers()} />

<div class="space-y-6">
	<PageHeader title={m.settings_phonenumbers()}>
		{#snippet actions()}
			<Button onclick={() => (showAddWizard = true)}>
				<Plus class="mr-2 h-4 w-4" />
				{m.settings_addphonenumber()}
			</Button>
		{/snippet}
	</PageHeader>

	<PhoneNumbers
		bind:showAddWizard
		initialPhoneNumbers={data.phoneNumbers}
		initialAssistants={data.assistants}
		initialSignature={data.signature}
	/>
</div>
