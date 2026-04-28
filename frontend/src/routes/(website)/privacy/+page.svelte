<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { privacySectionMessages } from '$lib/i18n/lookups.js';
	import PageMeta from '$lib/components/website/PageMeta.svelte';

	const sections = [
		'operator',
		'personaldata',
		'serverlogs',
		'cookies',
		'contactforms',
		'democalls',
		'aitransparency',
		'hosting',
		'datasharing',
		'datasecurity',
		'retention',
		'rights',
		'changes'
	] as const;
</script>

<PageMeta title={m.website_legal_privacy_meta_title()} description={m.website_legal_privacy_meta_description()} />

<section class="pt-16 pb-16 sm:pt-32 sm:pb-20 lg:pt-40 lg:pb-24">
	<div class="website-container max-w-3xl">
		<h1 class="text-foreground mb-6 text-3xl font-extrabold tracking-tight sm:text-4xl lg:text-5xl">
			{m.website_legal_privacy_title()}
		</h1>

		<p class="text-muted-foreground mb-10 text-base leading-relaxed sm:text-lg">
			{m.website_legal_privacy_intro()}
		</p>

		<div class="space-y-10">
			{#each sections as section, i (section)}
				<div>
					<h2 class="text-foreground mb-3 text-xl font-semibold">
						{i + 1}. {privacySectionMessages(section)?.title()}
					</h2>
					<p class="text-muted-foreground text-sm leading-relaxed sm:text-base">
						{privacySectionMessages(section)?.content()}
					</p>
				</div>
			{/each}
		</div>

		<div class="border-border mt-12 border-t pt-6">
			<p class="text-muted-foreground text-xs">
				{m.website_legal_privacy_lastupdated()}
			</p>
		</div>
	</div>
</section>
