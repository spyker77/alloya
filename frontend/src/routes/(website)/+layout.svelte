<script lang="ts">
	import { onMount } from 'svelte';
	import { onNavigate } from '$app/navigation';
	import { page } from '$app/state';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mWebsite from '#lib/i18n/messages-website.js';
	const m = { ...mShared, ...mWebsite };

	import { auth } from '#lib/stores/auth.svelte.js';
	import { theme } from '#lib/stores/theme.svelte.js';
	import { websiteRoleMessages } from '#lib/i18n/lookups-website.js';
	import { SOLUTIONS_NAV_GROUPS } from '#lib/data/solutions-nav.js';
	import { ASSISTANT_ROLES } from '#lib/data/assistant-roles.js';
	import { BottomTabBar } from '#lib/components/ui/bottom-tab-bar/index.js';
	import { House, Layers, Cpu, Briefcase, Users, CreditCard, LayoutDashboard, LogIn } from '@lucide/svelte';
	import { ThemeIcon, ThemeLabel } from '#lib/components/ui/theme/index.js';
	import { LEGAL } from '#lib/legal.js';
	import { BRAND, CONTACTS } from '#lib/identity.js';
	import WebsiteHeader from '#lib/components/website/WebsiteHeader.svelte';
	import WebsiteFooter from '#lib/components/website/WebsiteFooter.svelte';
	import JsonLd from '#lib/components/website/JsonLd.svelte';
	import CookieNotice from '#lib/components/website/CookieNotice.svelte';
	import YandexMetrika from '#lib/components/website/YandexMetrika.svelte';
	import { transitionNavigation } from '#lib/utils/view-transition.js';

	let { children } = $props();

	const canonicalUrl = $derived(`${page.url.origin}${page.url.pathname}`);
	const orgJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'Organization',
		name: BRAND.NAME_RU,
		legalName: LEGAL.ENTITY_NAME,
		url: page.url.origin,
		sameAs: [CONTACTS.LINKEDIN_URL, CONTACTS.TELEGRAM_BOT_URL],
		contactPoint: {
			'@type': 'ContactPoint',
			contactType: 'sales',
			availableLanguage: ['Russian']
		}
	});

	const websiteTabItems = $derived([
		{
			href: '/',
			label: () => m.website_nav_home(),
			icon: House,
			isActive: () => page.url.pathname === '/'
		},
		{
			href: '/platform',
			label: () => m.website_nav_platform(),
			icon: Layers,
			isActive: () => page.url.pathname === '/platform'
		},
		{
			href: '/technology',
			label: () => m.website_nav_technology(),
			icon: Cpu,
			isActive: () => page.url.pathname === '/technology'
		},
		{
			key: 'solutions',
			label: () => m.website_nav_solutions(),
			icon: Briefcase,
			isActive: () => page.url.pathname.startsWith('/solutions'),
			children: SOLUTIONS_NAV_GROUPS.flatMap((group) =>
				group.entries.map((entry, entryIndex) => ({
					href: entry.href,
					label: entry.label,
					icon: entry.icon,
					colorClass: entry.colorClass,
					description: entry.tagline,
					heading: entryIndex === 0 ? group.heading : undefined
				}))
			)
		},
		{
			key: 'assistants',
			label: () => m.website_nav_assistants(),
			icon: Users,
			isActive: () => page.url.pathname.startsWith('/assistants'),
			children: ASSISTANT_ROLES.filter((r) => r.slug !== 'custom').map((r) => {
				const msgs = websiteRoleMessages(r.i18nKey);
				return {
					href: `/assistants/${r.slug}`,
					label: () => msgs?.name() ?? r.slug,
					icon: r.icon,
					colorClass: r.colorClass,
					description: msgs ? () => msgs.tagline() : undefined
				};
			})
		},
		{
			href: '/pricing',
			label: () => m.website_nav_pricing(),
			icon: CreditCard,
			isActive: () => page.url.pathname === '/pricing'
		},
		{
			key: 'theme',
			label: () => (theme.resolved === 'dark' ? m.nav_lightmode() : m.nav_darkmode()),
			labelComponent: ThemeLabel,
			icon: ThemeIcon,
			action: () => theme.toggle()
		},
		{
			href: auth.state.isAuthenticated ? (auth.state.hasWorkspace ? '/dashboard' : '/onboarding') : '/login',
			label: () =>
				auth.state.isAuthenticated
					? auth.state.hasWorkspace
						? m.website_nav_dashboard()
						: m.website_nav_continue()
					: m.website_nav_login(),
			icon: auth.state.isAuthenticated ? LayoutDashboard : LogIn
		}
	]);

	onNavigate(transitionNavigation);

	onMount(() => {
		const saved = sessionStorage.getItem('__locale_scroll');
		if (saved) {
			sessionStorage.removeItem('__locale_scroll');
			requestAnimationFrame(() => window.scrollTo(0, Number(saved)));
		}
	});
</script>

<JsonLd value={orgJsonLd} />

<svelte:head>
	<link rel="canonical" href={canonicalUrl} />

	<meta property="og:type" content="website" />
	<meta property="og:site_name" content={BRAND.NAME_RU} />
	<meta property="og:url" content={canonicalUrl} />
	<meta property="og:locale" content="ru_RU" />
</svelte:head>

<div class="bg-background flex min-h-dvh flex-col">
	<WebsiteHeader />
	<main id="main-content" class="flex-1 pb-[calc(4.5rem+env(safe-area-inset-bottom))] lg:pb-0">
		{@render children()}
	</main>
	<WebsiteFooter />
	<BottomTabBar items={websiteTabItems} />
	<CookieNotice />
	<YandexMetrika />
</div>
