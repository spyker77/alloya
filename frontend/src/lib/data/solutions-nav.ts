import type { IconComponent } from '#lib/types.js';
import * as m from '#lib/i18n/messages-website.js';
import { scenarioNavMessages, websiteVerticalMessages } from '#lib/i18n/lookups-website.js';
import { INDUSTRY_VERTICALS } from './industry-verticals';
import { SCENARIO_LINKS } from './scenario-links';

export interface SolutionsNavEntry {
	href: string;
	label: () => string;
	tagline: () => string;
	icon: IconComponent;
	colorClass: string;
}

export interface SolutionsNavGroup {
	key: 'industries' | 'scenarios';
	heading: () => string;
	entries: SolutionsNavEntry[];
}

export const SOLUTIONS_NAV_GROUPS: SolutionsNavGroup[] = [
	{
		key: 'industries',
		heading: m.website_nav_group_industries,
		entries: INDUSTRY_VERTICALS.map((vertical) => {
			const msgs = websiteVerticalMessages(vertical.i18nKey);
			return {
				href: `/solutions/${vertical.slug}`,
				label: () => msgs?.navLabel() ?? vertical.slug,
				tagline: () => msgs?.navTagline() ?? '',
				icon: vertical.icon,
				colorClass: vertical.colorClass
			};
		})
	},
	{
		key: 'scenarios',
		heading: m.website_nav_group_scenarios,
		entries: SCENARIO_LINKS.map((scenario) => {
			const msgs = scenarioNavMessages(scenario.slug);
			return {
				href: scenario.href,
				label: () => msgs?.label() ?? scenario.slug,
				tagline: () => msgs?.tagline() ?? '',
				icon: scenario.icon,
				colorClass: 'bg-primary'
			};
		})
	}
];

export const SOLUTIONS_NAV_ENTRIES: SolutionsNavEntry[] = SOLUTIONS_NAV_GROUPS.flatMap((group) => group.entries);
