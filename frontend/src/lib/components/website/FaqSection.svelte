<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { PRICING_FAQ_KEYS, faqItems } from '$lib/i18n/lookups-website';
	import { Accordion } from 'bits-ui';
	import { ChevronDown } from 'lucide-svelte';
	import Section from './Section.svelte';
	import SectionHeading from './SectionHeading.svelte';

	interface FaqEntry {
		q: () => string;
		a: () => string;
	}

	interface Props {
		heading?: string;
		subheading?: string;
		items?: readonly FaqEntry[];
		idPrefix?: string;
		class?: string;
	}

	let {
		heading = m.website_pricing_faq_title(),
		subheading = m.website_pricing_faq_subtitle(),
		items,
		idPrefix = 'faq',
		class: className
	}: Props = $props();

	const resolvedItems = $derived(items ?? faqItems(PRICING_FAQ_KEYS));
</script>

<Section class={className}>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{heading}{/snippet}
			{#snippet subtitle()}{subheading}{/snippet}
		</SectionHeading>

		<div class="mx-auto max-w-2xl">
			<Accordion.Root type="multiple">
				{#each resolvedItems as entry, i (i)}
					<Accordion.Item value={`${idPrefix}-${i}`} class="border-border border-b">
						<Accordion.Header>
							<Accordion.Trigger
								class="text-foreground group flex w-full cursor-pointer items-center justify-between gap-4 py-5 text-left text-base font-medium transition-colors hover:text-[var(--color-primary)]"
							>
								{entry.q()}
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
								{entry.a()}
							</div>
						</Accordion.Content>
					</Accordion.Item>
				{/each}
			</Accordion.Root>
		</div>
	</div>
</Section>
