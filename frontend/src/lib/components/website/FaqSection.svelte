<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { faqEntryMessages, FAQ_KEYS_ORDERED } from '$lib/i18n/lookups.js';
	import { cn } from '$lib/utils';
	import { Accordion } from 'bits-ui';
	import { ChevronDown } from 'lucide-svelte';
	import SectionHeading from './SectionHeading.svelte';

	interface Props {
		class?: string;
	}

	let { class: className }: Props = $props();

	const faqKeys = FAQ_KEYS_ORDERED;
</script>

<section class={cn('py-20 sm:py-28 lg:py-32', className)}>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_pricing_faq_title()}{/snippet}
			{#snippet subtitle()}{m.website_pricing_faq_subtitle()}{/snippet}
		</SectionHeading>

		<div class="mx-auto max-w-2xl">
			<Accordion.Root type="multiple">
				{#each faqKeys as key (key)}
					<Accordion.Item value={key} class="border-border/50 border-b">
						<Accordion.Header>
							<Accordion.Trigger
								class="text-foreground group flex w-full cursor-pointer items-center justify-between gap-4 py-5 text-left text-base font-medium transition-colors hover:text-[var(--color-primary)]"
							>
								{faqEntryMessages(key)?.q()}
								<ChevronDown
									class="text-muted-foreground h-5 w-5 shrink-0 transition-transform duration-300 group-data-[state=open]:rotate-180"
									aria-hidden="true"
								/>
							</Accordion.Trigger>
						</Accordion.Header>
						<Accordion.Content
							class="text-muted-foreground [animation:var(--animate-faq-slide-down)] overflow-hidden text-sm leading-relaxed data-[state=closed]:[animation:var(--animate-faq-slide-up)]"
						>
							<div class="pb-5">
								{faqEntryMessages(key)?.a()}
							</div>
						</Accordion.Content>
					</Accordion.Item>
				{/each}
			</Accordion.Root>
		</div>
	</div>
</section>
