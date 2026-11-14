<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';
	import Section from './Section.svelte';
	import SectionHeading from './SectionHeading.svelte';
	import { CopyButton } from '#lib/components/ui/copy-button/index.js';
</script>

<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_mcp_journey_title()}{/snippet}
		</SectionHeading>
		<div class="mx-auto max-w-3xl">
			<div
				class="surface border-surface-border shadow-soft copy-reveal flex items-start gap-4 rounded-3xl border p-6 sm:p-8"
			>
				<blockquote class="min-w-0 flex-1 text-base leading-relaxed">
					{m.website_mcp_journey_request()}
				</blockquote>
				<CopyButton
					text={m.website_mcp_journey_request()}
					title={m.website_mcp_copy_request()}
					variant="ghost"
					size="icon"
					class="text-muted-foreground shrink-0"
				/>
			</div>
		</div>
	</div>
</Section>
