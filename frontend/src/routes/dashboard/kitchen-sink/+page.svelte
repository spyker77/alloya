<script lang="ts">
	import MoodExamples from './MoodExamples.svelte';
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import { Alert, alertVariants, type AlertVariant } from '#lib/components/ui/alert/index.js';
	import { Badge, badgeVariants, type BadgeVariant } from '#lib/components/ui/badge/index.js';
	import { CopyButton } from '#lib/components/ui/copy-button/index.js';
	import { CodeBlock } from '#lib/components/ui/code-block/index.js';
	import { MCP_CLIENT_CONFIGS, MCP_INTEGRATIONS } from '#lib/data/mcp-integrations.js';
	import { Button, buttonVariants, type ButtonSize, type ButtonVariant } from '#lib/components/ui/button/index.js';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { ChatBubble } from '#lib/components/ui/chat-bubble/index.js';
	import { SectionEmpty } from '#lib/components/ui/empty-state/index.js';
	import { SkeletonRows } from '#lib/components/ui/skeleton/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { StatCard, StatCardSkeleton } from '#lib/components/ui/stat-card/index.js';
	import { AudioPlayer } from '#lib/components/ui/audio-player/index.js';
	import { Avatar, AvatarStageField } from '#lib/components/ui/avatar/index.js';
	import AvatarEditable from '#lib/components/ui/avatar/avatar-editable.svelte';
	import { CallChart } from '#lib/components/ui/chart/index.js';
	import { MessageList } from '#lib/components/ui/message-list/index.js';
	import { MoodSection } from '#lib/components/ui/mood-section/index.js';
	import { MoodWave } from '#lib/components/ui/mood-wave/index.js';
	import { RecordingSection } from '#lib/components/ui/recording-section/index.js';
	import { RowActions } from '#lib/components/ui/row-actions/index.js';
	import { createCopyFeedback } from '#lib/utils/copy-feedback.svelte.js';
	import { RunwayCard } from '#lib/components/ui/runway-card/index.js';
	import { SentimentBreakdown } from '#lib/components/ui/sentiment-breakdown/index.js';
	import { SummarySection } from '#lib/components/ui/summary-section/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import { CheckboxRow } from '#lib/components/ui/checkbox-row/index.js';
	import { NoticeBanner } from '#lib/components/ui/notice-banner/index.js';
	import { DateTimePicker } from '#lib/components/ui/date-time-picker/index.js';
	import { DisclosureButton } from '#lib/components/ui/disclosure-button/index.js';
	import { EmailInput } from '#lib/components/ui/email-input/index.js';
	import { EmailListInput } from '#lib/components/ui/email-list-input/index.js';
	import { Equalizer } from '#lib/components/ui/equalizer/index.js';
	import { Field } from '#lib/components/ui/field/index.js';
	import { FileDropZone } from '#lib/components/ui/file-drop-zone/index.js';
	import { FilterBar } from '#lib/components/ui/filter-bar/index.js';
	import { HandoverDivider } from '#lib/components/ui/handover-divider/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { LoadError } from '#lib/components/ui/load-error/index.js';
	import { Logo } from '#lib/components/ui/logo/index.js';
	import { PageHeader } from '#lib/components/ui/page-header/index.js';
	import { Pagination } from '#lib/components/ui/pagination/index.js';
	import { PasswordInput } from '#lib/components/ui/password-input/index.js';
	import { PhoneInput } from '#lib/components/ui/phone-input/index.js';
	import { SearchSelect } from '#lib/components/ui/search-select/index.js';
	import { SegmentedControl } from '#lib/components/ui/segmented-control/index.js';
	import { MarkdownEditor } from '#lib/components/ui/markdown-editor/index.js';
	import { MarkdownContent } from '#lib/components/ui/markdown-content/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';
	import { SectionHeader } from '#lib/components/ui/section-header/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { Slider } from '#lib/components/ui/slider/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { SwitchRow } from '#lib/components/ui/switch-row/index.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import { TabNavigation } from '#lib/components/ui/tab-navigation/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import { ThemeIcon, ThemeLabel } from '#lib/components/ui/theme/index.js';
	import { Tooltip } from '#lib/components/ui/tooltip/index.js';
	import TierCard from '#lib/components/website/TierCard.svelte';
	import HeroHeading from '#lib/components/website/HeroHeading.svelte';
	import LiveDemoCall from '#lib/components/website/LiveDemoCall.svelte';
	import PageHero from '#lib/components/website/PageHero.svelte';
	import Section from '#lib/components/website/Section.svelte';
	import SectionHeading from '#lib/components/website/SectionHeading.svelte';
	import FeatureCard from '#lib/components/website/FeatureCard.svelte';
	import IndustryStoryCards from '#lib/components/website/IndustryStoryCards.svelte';
	import RoleGrid from '#lib/components/website/RoleGrid.svelte';
	import { ASSISTANT_ROLES } from '#lib/data/assistant-roles.js';
	import { INDUSTRY_VERTICALS } from '#lib/data/industry-verticals.js';
	import FounderCard from '#lib/components/website/FounderCard.svelte';
	import { CONTACTS } from '#lib/identity.js';
	import FaqSection from '#lib/components/website/FaqSection.svelte';
	import CtaSection from '#lib/components/website/CtaSection.svelte';
	import WebsiteFooter from '#lib/components/website/WebsiteFooter.svelte';
	import TrustBar from '#lib/components/website/TrustBar.svelte';
	import { aboutValueMessages, faqItems, PRICING_FAQ_KEYS } from '#lib/i18n/lookups-website.js';
	import * as websiteMessages from '#lib/i18n/messages-website.js';
	import { STATUS_VARIANTS, StatusBadge, statusVariant } from '#lib/components/ui/status-badge/index.js';
	import {
		ArrowRight,
		AudioLines,
		Clock3,
		Gift,
		Server,
		ExternalLink,
		Check,
		CircleCheck,
		Copy,
		Inbox,
		Heart,
		ShieldCheck,
		Zap,
		Mail,
		Pencil,
		Phone,
		Plus,
		RotateCcw,
		TriangleAlert,
		Trash2
	} from '@lucide/svelte';
	import * as m from '#lib/i18n/messages-dashboard.js';
	import { common_duplicate } from '#lib/i18n/messages-shared.js';
	import { browser } from '$app/env';
	import {
		AUDIO_WAV_B64,
		CHART_DAYS,
		MOOD_POINTS,
		PEAKS,
		RECORDING_DURATION,
		RUNWAY,
		SENTIMENT,
		SUMMARY,
		TRANSCRIPT
	} from './fixtures';

	const WORKSHOP_VERTICAL = INDUSTRY_VERTICALS.find((vertical) => vertical.slug === 'auto-repair');

	const BADGE_VARIANTS = Object.keys(badgeVariants.variants.variant) as BadgeVariant[];
	const ALERT_VARIANTS = Object.keys(alertVariants.variants.variant) as AlertVariant[];
	const BUTTON_VARIANTS = Object.keys(buttonVariants.variants.variant) as ButtonVariant[];
	const BUTTON_SIZES = Object.keys(buttonVariants.variants.size) as ButtonSize[];
	const rowCopyFeedback = createCopyFeedback();

	const KINDS = Object.entries(STATUS_VARIANTS) as [keyof typeof STATUS_VARIANTS, Record<string, string>][];
	const UNMAPPED = ['cancelled_subscription', 'provisioning', 'suspended', 'pooled', 'released', 'ready', 'failed'];

	const audioUrl = browser
		? URL.createObjectURL(
				new Blob([Uint8Array.from(atob(AUDIO_WAV_B64), (c) => c.charCodeAt(0))], { type: 'audio/wav' })
			)
		: '';

	let inputValue = $state('Стоматология «Улыбка»');
	let invalidValue = $state('не телефон');
	let textareaValue = $state('Многострочный текст для проверки автоподбора высоты.');
	const HISTORICAL_INSTRUCTIONS =
		'## На момент звонка\n\n- Уточните **имя** и цель обращения\n- Передайте вопрос нужному специалисту';
	let confirmOpen = $state(false);
	let layoutDialogOpen = $state(false);
	let dialogDraft = $state('Позвонить после 15:00');
	let selectValue = $state('a');
	let selectionVoice = $state('Марина');
	let selectionRole = $state('Продажи');
	let selectionMember = $state(true);
	let searchSelectValue = $state('');
	let checkboxOn = $state(true);
	let spendLimitOn = $state(true);
	let consentRowOn = $state(false);
	let callPurposeDemo = $state('informing');
	let learningFilter = $state('all');
	let attestationPeriod = $state('week');
	let consentFootnoteOn = $state(false);
	let checkboxOff = $state(false);
	let switchOn = $state(true);
	let sliderValue = $state(40);
	let phoneValue = $state('+79991234567');
	let emailValue = $state('hello@alloya.ru');
	let emails = $state(['owner@alloya.ru', 'reports.with.a.long.department.name@example-company.test']);
	let passwordValue = $state('секрет');
	let avatarFile = $state<File | null>(null);
	let dateValue = $state('');
	let segment = $state('day');
	let activeTab = $state('profile');
	let disclosureOpen = $state(false);
	let websiteIntroCard = $state(false);
	let advancedDisclosureOpen = $state(false);
	let headerActionsVisible = $state(false);
	let headerLongTitle = $state(false);
	let headerDescription = $state(false);
	let headerBack = $state(false);
	let headerLoading = $state(false);
	const HEADER_CASES = [
		{ id: 'absent', label: 'Без действий' },
		{ id: 'status', label: 'Только статус' },
		{ id: 'buttons', label: 'Кнопки' },
		{ id: 'conditional', label: 'Условные действия' }
	] as const;
	let searchValue = $state('');
	let page = $state(2);
	let demoSortColumn = $state<'number' | 'duration' | null>('duration');
	let demoSortDirection = $state<'asc' | 'desc'>('desc');

	function demoToggle(column: 'number' | 'duration') {
		demoSortDirection = demoSortColumn === column && demoSortDirection === 'asc' ? 'desc' : 'asc';
		demoSortColumn = column;
	}

	const SELECT_OPTIONS = [
		{ value: 'a', label: 'Первый вариант' },
		{ value: 'b', label: 'Второй вариант' },
		{ value: 'c', label: 'Отключённый', disabled: true }
	];
	const SEGMENTS = [
		{ id: 'day', label: 'День' },
		{ id: 'week', label: 'Неделя' },
		{ id: 'month', label: 'Месяц' }
	];
	const TABS = [
		{ id: 'profile', label: 'Профиль' },
		{ id: 'billing', label: 'Оплата' },
		{ id: 'numbers', label: 'Номера' }
	];

	let motionOn = $state(false);
	let replayKey = $state(0);

	function replayMotion() {
		motionOn = !motionOn;
		replayKey += 1;
	}

	const PALETTE = [
		['primary', 'bg-primary'],
		['accent', 'bg-accent'],
		['success', 'bg-success'],
		['warning', 'bg-warning'],
		['error', 'bg-error'],
		['info', 'bg-info'],
		['muted', 'bg-muted'],
		['secondary', 'bg-secondary'],
		['destructive', 'bg-destructive'],
		['border', 'bg-border']
	];
	const TYPE_SCALE = [
		['text-3xl font-bold', 'Заголовок раздела'],
		['text-2xl font-bold', 'Крупная метрика'],
		['text-xl font-semibold', 'Заголовок карточки'],
		['text-base', 'Основной текст интерфейса'],
		['text-sm', 'Второстепенный текст'],
		['text-xs', 'Подписи и метки']
	];

	const LONG_RU =
		'Ассистент для стоматологической клиники «Улыбка» на Ленинском проспекте, отвечает на входящие круглосуточно';
</script>

<div class="space-y-10 pb-16">
	<div>
		<h1 class="text-3xl font-bold">Kitchen sink</h1>
		<p class="text-muted-foreground mt-1 text-sm">
			Dev-only. Compare states side by side — anything that disagrees with its neighbour is the bug.
		</p>
	</div>

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Tokens: palette and type scale</h2>
		<Card>
			<CardContent class="space-y-6 p-6">
				<div class="flex flex-wrap gap-3">
					{#each PALETTE as [name, cls] (name)}
						<div class="flex flex-col items-center gap-1">
							<div class={cls + ' border-border/60 h-12 w-16 rounded-lg border'}></div>
							<span class="text-muted-foreground text-[10px]">{name}</span>
						</div>
					{/each}
				</div>
				<div class="space-y-2">
					{#each TYPE_SCALE as [cls, sample] (cls)}
						<div class="flex flex-col gap-1 sm:flex-row sm:items-baseline sm:gap-4">
							<span class="text-muted-foreground shrink-0 text-[10px] sm:w-44">{cls}</span>
							<span class={cls}>{sample}</span>
						</div>
					{/each}
				</div>
			</CardContent>
		</Card>
	</section>

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Website hero: description and brand aside</h2>
		<div class="grid gap-6 lg:grid-cols-2">
			<Card>
				<CardContent class="p-6 text-center">
					<HeroHeading
						title={websiteMessages.website_partners_hero_title()}
						subtitle={websiteMessages.website_partners_hero_subtitle()}
					/>
				</CardContent>
			</Card>
			<Card>
				<CardContent class="p-6 text-center">
					<HeroHeading
						title={websiteMessages.website_pricing_hero_title()}
						subtitle={websiteMessages.website_pricing_hero_subtitle()}
						subtitleVariant="aside"
					/>
				</CardContent>
			</Card>
		</div>
	</section>

	<section id="website-trust" class="space-y-4">
		<h2 class="text-xl font-semibold">Website trust: concise facts</h2>
		<TrustBar
			items={[
				{ icon: Server, label: websiteMessages.website_trust_152fz() },
				{ icon: Clock3, label: websiteMessages.website_trust_availability() },
				{ icon: AudioLines, label: websiteMessages.website_trust_yandexai() },
				{ icon: Gift, label: websiteMessages.website_trust_zerosetup() }
			]}
		/>
	</section>

	<section id="website-demo" class="space-y-4">
		<h2 class="text-xl font-semibold">Website demo: inbound call</h2>
		<div class="surface border-surface-border shadow-soft-sm rounded-2xl border p-6 text-center sm:p-8">
			<LiveDemoCall class="mt-0" />
		</div>
		<CtaSection
			title={websiteMessages.website_verticals_avtoservisy_cta_title()}
			subtitle={websiteMessages.website_verticals_avtoservisy_cta_subtitle()}
			compact
		>
			<LiveDemoCall class="mt-3">
				<Button href="/register" variant="outline" size="lg" class="px-8">
					{websiteMessages.website_pricing_alt_cta_register()}
				</Button>
			</LiveDemoCall>
		</CtaSection>
	</section>

	<section id="website-typography" class="space-y-4">
		<h2 class="text-xl font-semibold">Website typography: lead, instructions, notes and links</h2>
		<p class="text-muted-foreground text-sm">
			About, MCP and its client guides share an 18/20px introduction, below headings and above 16px instructions and
			14px notes. Contextual links use the same primary fuchsia as the brand, with visible keyboard focus. Its contrast
			on light surfaces remains a deliberate brand exception, not an accessibility pass.
		</p>
		<div class="border-border space-y-10 rounded-2xl border p-6 sm:p-8" data-website-typography>
			<p class="website-lead">{websiteMessages.website_mcp_intro()}</p>
			<div class="mx-auto max-w-3xl space-y-4">
				<h3 class="text-foreground text-lg font-semibold">{websiteMessages.website_mcp_setup_key_title()}</h3>
				<p class="text-muted-foreground text-base leading-relaxed">{websiteMessages.website_mcp_connect_desc()}</p>
				<p class="text-muted-foreground text-sm leading-relaxed">{websiteMessages.website_mcp_client_key_input()}</p>
				<div class="flex flex-wrap gap-x-8 gap-y-4 text-sm">
					<a href="/technology" class="website-text-link inline-flex items-center gap-1">
						{websiteMessages.website_vslegacy_technology_link()}
						<ArrowRight class="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
					</a>
					<a
						href="https://code.claude.com/docs/en/mcp"
						target="_blank"
						rel="noopener noreferrer"
						class="website-text-link inline-flex items-center gap-1"
					>
						{websiteMessages.website_mcp_docs({ client: 'Claude Code' })}
						<ExternalLink class="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
					</a>
				</div>
			</div>
		</div>
	</section>

	<section id="website-composition" class="space-y-4">
		<h2 class="text-xl font-semibold">
			Website composition: hero, introduction, founders, content, FAQ, CTA and footer
		</h2>
		<p class="text-muted-foreground text-sm">
			Real website components and copy, not a miniature. Each section owns the space below it. The hero owns the
			transition into the first section. Major sections have more separation than headings and related content. The
			introduction and founders form one group, without another heading. Resize the window to inspect wrapping and
			rhythm.
		</p>
		<SwitchRow
			title="About introduction in a card"
			description="Compare the previous card with the plain introduction; production uses plain text."
			bind:checked={websiteIntroCard}
		/>
		<div class="bg-background border-border rounded-2xl border" data-website-composition>
			<PageHero
				title={websiteMessages.website_about_hero_title()}
				subtitle={websiteMessages.website_about_hero_subtitle()}
				subtitleVariant="aside"
			/>
			<Section>
				<div class="website-container space-y-16 sm:space-y-20 lg:space-y-24">
					{#if websiteIntroCard}
						<div class="surface border-surface-border shadow-soft-lg mx-auto max-w-3xl rounded-3xl border p-8 sm:p-12">
							<p class="website-lead">
								{websiteMessages.website_about_mission_description()}
							</p>
						</div>
					{:else}
						<p class="website-lead">
							{websiteMessages.website_about_mission_description()}
						</p>
					{/if}
					<div class="mx-auto grid max-w-4xl grid-cols-1 gap-6 md:grid-cols-2">
						<FounderCard
							name={websiteMessages.website_about_founder1_name()}
							role={websiteMessages.website_about_founder1_role()}
							bio={websiteMessages.website_about_founder1_bio()}
							initials="EP"
							photo="/images/team/EP.webp"
							telegram={CONTACTS.CEO_TELEGRAM_URL}
						/>
						<FounderCard
							name={websiteMessages.website_about_founder2_name()}
							role={websiteMessages.website_about_founder2_role()}
							bio={websiteMessages.website_about_founder2_bio()}
							initials="ES"
							photo="/images/team/ES.webp"
							telegram={CONTACTS.CTO_TELEGRAM_URL}
						/>
					</div>
				</div>
			</Section>
			<Section>
				<div class="website-container">
					<SectionHeading>
						{#snippet title()}{websiteMessages.website_about_values_title()}{/snippet}
					</SectionHeading>
					<div class="mx-auto grid max-w-4xl gap-6 md:grid-cols-3">
						{#each [{ key: 'humanity', icon: Heart }, { key: 'simplicity', icon: Zap }, { key: 'reliability', icon: ShieldCheck }] as value (value.key)}
							<FeatureCard
								icon={value.icon}
								title={aboutValueMessages(value.key)?.title() ?? ''}
								description={aboutValueMessages(value.key)?.description() ?? ''}
							/>
						{/each}
					</div>
				</div>
			</Section>
			<FaqSection items={faqItems(PRICING_FAQ_KEYS.slice(0, 2))} idPrefix="composition-faq" />
			<CtaSection
				title={websiteMessages.website_cta_title()}
				subtitle={websiteMessages.website_cta_subtitle()}
				compact
				primaryHref="/register"
				primaryLabel={websiteMessages.website_pricing_alt_cta_register()}
				secondaryHref="/pricing"
				secondaryLabel={websiteMessages.website_cta_primary()}
			/>
			<WebsiteFooter />
		</div>
	</section>

	<section id="website-role-cards" class="space-y-4">
		<h2 class="text-xl font-semibold">Website role cards: shared icon, title and description rows</h2>
		<RoleGrid roles={ASSISTANT_ROLES} />
	</section>

	<section id="workshop-story" class="space-y-4">
		<h2 class="text-xl font-semibold">Website story: work continues while alloya takes the call</h2>
		<p class="text-muted-foreground">
			Hover a card to unfold the request into its result. Touch devices reveal on entry and keep the outcome; reduced
			motion shows the complete composition. Call, result and illustration move as one composition; text stays inside
			its surface. Requests, answers, reminders and outbound results share the same reversible motion.
		</p>
		{#if WORKSHOP_VERTICAL}
			<IndustryStoryCards vertical={WORKSHOP_VERTICAL} />
		{/if}
	</section>

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Motion: two durations for state, one for entrances</h2>
		<Card>
			<CardContent class="space-y-6 p-6">
				<Button variant="outline" size="sm" onclick={replayMotion}>Проиграть</Button>
				<div class="space-y-2">
					{#each [['--motion-fast · feedback', 'duration-fast'], ['--motion-slow · reveals', 'duration-slow'], ['--motion-entrance · entrances', 'duration-entrance']] as [label, cls] (cls)}
						<div class="flex items-center gap-4">
							<span class="text-muted-foreground w-52 shrink-0 text-[10px]">{label}</span>
							<div class="bg-muted h-2 flex-1 rounded-full">
								<div
									class={'bg-primary h-2 rounded-full transition-[width] ' + cls}
									style:width={motionOn ? '100%' : '15%'}
								></div>
							</div>
						</div>
					{/each}
				</div>
				<div class="space-y-2">
					{#each [['--ease-out-expo · decisive stop', 'ease-out-expo'], ['--ease-spring · brand pop', 'ease-spring']] as [label, cls] (cls)}
						<div class="flex items-center gap-4">
							<span class="text-muted-foreground w-52 shrink-0 text-[10px]">{label}</span>
							<div class="bg-muted relative h-6 flex-1 rounded-full">
								<div
									class={'bg-accent duration-slow absolute top-1 left-1 h-4 w-4 rounded-full transition-transform ' +
										cls}
									style:transform={motionOn ? 'translateX(min(16rem, 60cqw))' : 'translateX(0)'}
								></div>
							</div>
						</div>
					{/each}
				</div>
				{#key replayKey}
					<div class="flex flex-wrap items-center gap-3">
						<div class="bg-muted [animation:var(--animate-fade-in)] rounded-lg px-3 py-2 text-xs">fade-in</div>
						<div class="bg-muted [animation:var(--animate-slide-up)] rounded-lg px-3 py-2 text-xs">slide-up</div>
						<div class="bg-muted [animation:var(--animate-lifecycle-pop)] rounded-lg px-3 py-2 text-xs">
							lifecycle-pop
						</div>
					</div>
				{/key}
				<div class="flex flex-wrap items-center gap-6">
					<div class="skeleton-shimmer h-8 w-40 rounded-md"></div>
					<div class="bg-foreground h-4 w-0.5 [animation:var(--animate-caret-blink)]"></div>
					<div class="bg-primary h-3 w-3 [animation:var(--animate-pulse-glow)] rounded-full"></div>
					<span class="text-muted-foreground text-[10px]">ambient: shimmer · caret · pulse — keep their own rhythm</span
					>
				</div>
			</CardContent>
		</Card>
		<p class="text-muted-foreground text-xs">
			Feedback answers the hand (fast), reveals move furniture (slow), entrances greet once (entrance). Anything with
			its own rhythm is ambient and lives on the allowlist in motion-coherence.test.ts.
		</p>
	</section>

	<section id="glass-surfaces" class="space-y-4">
		<h2 class="text-xl font-semibold">Glass surfaces</h2>
		<div class="from-primary/20 to-accent/20 grid gap-4 rounded-2xl bg-linear-to-br p-6 sm:grid-cols-3">
			{#each ['glass', 'glass-frosted', 'lg:glass'] as surface (surface)}
				<div class="{surface} flex h-16 items-center justify-center rounded-xl p-4">
					<code class="text-sm">{surface}</code>
				</div>
			{/each}
		</div>
	</section>

	<section id="selection-controls" class="space-y-4">
		<h2 class="text-xl font-semibold">Selection surfaces</h2>
		<p class="text-muted-foreground text-sm">
			Border + tint + indicator mark selection. The outer ring marks keyboard focus only; content cards keep their panel
			shape, compact choices stay pill-shaped.
		</p>
		<Card>
			<CardContent class="grid gap-6 p-6 md:grid-cols-2">
				<div class="space-y-3">
					<h3 class="font-medium">Compact choices</h3>
					<div class="flex flex-wrap gap-2">
						{#each ['Марина', 'Александр', 'Недоступен'] as voice (voice)}
							<button
								type="button"
								class="selection-surface flex items-center gap-2 rounded-full px-3 py-2 text-sm"
								aria-pressed={selectionVoice === voice}
								disabled={voice === 'Недоступен'}
								onclick={() => (selectionVoice = voice)}
							>
								{voice}
								<Check class="text-primary h-4 w-4 {selectionVoice === voice ? '' : 'invisible'}" aria-hidden="true" />
							</button>
						{/each}
					</div>
				</div>
				<div class="space-y-3">
					<h3 class="font-medium">Compound member row</h3>
					<div class="selection-surface flex min-w-0 items-center gap-1 rounded-lg pr-1">
						<button
							type="button"
							aria-pressed={selectionMember}
							onclick={() => (selectionMember = !selectionMember)}
							class="flex min-w-0 flex-1 items-center gap-3 rounded-[inherit] p-3 text-left focus-visible:outline-none pointer-coarse:min-h-11"
						>
							<Avatar name="Анна" seed="selection-member" size="sm" />
							<span class="min-w-0 flex-1">
								<span class="block truncate text-sm font-medium">Анна</span>
								<span class="text-muted-foreground block truncate text-xs">Поддержка клиентов</span>
							</span>
							{#if selectionMember}<Check class="text-primary h-4 w-4 shrink-0" aria-hidden="true" />{/if}
						</button>
						<Button variant="ghost" size="icon" href="/dashboard/assistants" aria-label="Перейти к ассистентам">
							<ArrowRight />
						</Button>
					</div>
				</div>
				<div class="space-y-3">
					<h3 class="font-medium">Native radio cards</h3>
					<div class="space-y-2" role="radiogroup" aria-label="Роль ассистента — пример">
						{#each ['Продажи', 'Поддержка'] as role (role)}
							<label class="selection-surface flex cursor-pointer items-center justify-between gap-3 rounded-lg p-4">
								<input class="sr-only" type="radio" name="selection-role" value={role} bind:group={selectionRole} />
								<span>{role}</span>
								{#if selectionRole === role}<Check class="text-primary h-4 w-4 shrink-0" aria-hidden="true" />{/if}
							</label>
						{/each}
					</div>
				</div>
				<div class="space-y-3">
					<h3 class="font-medium">Current tariff · status, not a choice</h3>
					<p class="text-muted-foreground text-sm">
						Click or tap the daily call estimate to read its assumptions; Enter opens it and Escape closes it.
					</p>
					<TierCard
						tierKey="sprout"
						price={9900}
						currency="RUB"
						includedMinutes={500}
						overageRatePerMinute={25}
						highlighted
					>
						{#snippet badge()}<Badge variant="outline">Текущий тариф</Badge>{/snippet}
						{#snippet action()}<Button variant="outline" disabled class="w-full">Подключён</Button>{/snippet}
					</TierCard>
				</div>
			</CardContent>
		</Card>
	</section>

	<section id="copy-button" class="space-y-4">
		<h2 class="text-xl font-semibold">Copy button</h2>
		<Card>
			<CardContent class="flex flex-wrap items-center gap-6 p-6">
				<div class="flex flex-col items-center gap-1">
					<CopyButton text="+7 900 123-45-67" />
					<span class="text-muted-foreground text-[10px]">icon only</span>
				</div>
				<div class="flex flex-col items-center gap-1">
					<CopyButton text="+7 900 123-45-67" showLabel />
					<span class="text-muted-foreground text-[10px]">showLabel</span>
				</div>
				<div class="flex flex-col items-center gap-1">
					<CopyButton
						text="https://alloya.ru/join?invite=demo"
						label="Скопировать ссылку"
						variant="default"
						size="default"
					/>
					<span class="text-muted-foreground text-[10px]">custom label</span>
				</div>
			</CardContent>
		</Card>
		<p class="text-muted-foreground text-sm">
			Копирование подтверждается на самой кнопке — галочка на 2 секунды, без тоста. Ширина кнопки сохраняется при смене
			подписи. Тост остаётся только для ошибки. Поведение живёт в createCopyFeedback: повторный клик перезапускает
			таймер, а не копит их.
		</p>
	</section>

	<section id="code-block" class="space-y-4">
		<h2 class="text-xl font-semibold">Code blocks</h2>
		<p class="text-muted-foreground text-sm">
			На мыши копирование появляется при наведении или фокусе внутри блока. На сенсорном устройстве и после копирования
			кнопка остаётся видимой. Длинные строки прокручиваются без переноса. Компактные команды — без отдельной подложки.
		</p>
		<div class="grid min-w-0 gap-4 lg:grid-cols-2">
			{#each MCP_CLIENT_CONFIGS as config (config.id)}
				<CodeBlock code={config.code} language={config.language} label={config.hint} variant="block" />
			{/each}
			{#each MCP_INTEGRATIONS as integration (integration.slug)}
				<CodeBlock
					code={integration.configCode}
					language={integration.configLanguage}
					label={integration.configHint}
					variant="block"
				/>
			{/each}
		</div>
		<Card>
			<CardContent class="space-y-4 p-6">
				<div class="copy-reveal flex min-w-0 items-start gap-4">
					<blockquote class="min-w-0 flex-1 text-base leading-relaxed">
						{websiteMessages.website_mcp_journey_request()}
					</blockquote>
					<CopyButton
						text={websiteMessages.website_mcp_journey_request()}
						variant="ghost"
						size="icon"
						class="text-muted-foreground shrink-0"
					/>
				</div>
				<CodeBlock code="npx @modelcontextprotocol/inspector" language="bash" label="MCP Inspector" variant="inline" />
				<div class="flex min-w-0 items-center gap-2">
					<code class="min-w-0 flex-1 font-mono text-sm break-all">**21*+70001234567#</code>
					<CopyButton text="**21*+70001234567#" title="Скопировать код переадресации" variant="ghost" size="icon" />
				</div>
				<div class="flex min-w-0 items-center gap-2">
					<code class="bg-background/60 min-w-0 flex-1 rounded-md px-3 py-2 font-mono text-sm break-all"
						>alloya_example_not_a_real_key</code
					>
					<CopyButton text="alloya_example_not_a_real_key" title="Скопировать ключ" variant="ghost" size="icon" />
				</div>
			</CardContent>
		</Card>
		<p class="text-muted-foreground text-sm">
			Коды переадресации, ключи и платёжные ссылки — без подсветки. Их кнопки копирования видны всегда.
		</p>
	</section>

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Badge variants</h2>
		<Card>
			<CardContent class="flex flex-wrap items-center gap-3 p-6">
				{#each BADGE_VARIANTS as variant (variant)}
					<div class="flex flex-col items-center gap-1">
						<Badge {variant}>{variant}</Badge>
						<span class="text-muted-foreground text-[10px]">{variant}</span>
					</div>
				{/each}
			</CardContent>
		</Card>
		<p class="text-muted-foreground text-xs">
			<strong>error</strong> is a muted badge and <strong>destructive</strong> is a solid one. Same colour, opposite weight
			— picking the wrong one is how a success rate became an alarm.
		</p>
	</section>

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Every status the app emits</h2>
		<Card>
			<CardContent class="space-y-4 p-6">
				{#each KINDS as [kind, variants] (kind)}
					<div>
						<p class="text-muted-foreground mb-2 text-xs uppercase">{kind}</p>
						<div class="flex flex-wrap gap-2">
							{#each Object.keys(variants) as status (status)}
								<StatusBadge {kind} {status} />
							{/each}
						</div>
					</div>
				{/each}
				<div>
					<p class="text-muted-foreground mb-2 text-xs uppercase">
						Not in the registry — these fall through to grey «secondary»
					</p>
					<div class="flex flex-wrap gap-2">
						{#each UNMAPPED as status (status)}
							<Badge variant={statusVariant('call', status)}>{status}</Badge>
						{/each}
					</div>
				</div>
			</CardContent>
		</Card>
	</section>

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Metric cards, including the states nobody designs</h2>
		<div class="grid gap-4 @xl:grid-cols-2 @4xl:grid-cols-4">
			<StatCard title="Обычное значение" icon={Phone}>
				{#snippet value()}55{/snippet}
				{#snippet subtitle()}<p class="text-muted-foreground text-xs">За последние 30 дней</p>{/snippet}
			</StatCard>
			<StatCard title="Нет данных" icon={CircleCheck}>
				{#snippet value()}-{/snippet}
				{#snippet subtitle()}<p class="text-muted-foreground text-xs">0 звонков</p>{/snippet}
			</StatCard>
			<StatCard title="Очень большое число" icon={Phone}>
				{#snippet value()}1 284 903{/snippet}
				{#snippet subtitle()}<p class="text-muted-foreground text-xs">За всё время</p>{/snippet}
			</StatCard>
			<StatCard title="Длинный русский заголовок в две строки" icon={CircleCheck}>
				{#snippet value()}94,5%{/snippet}
				{#snippet subtitle()}<p class="text-muted-foreground text-xs">{LONG_RU}</p>{/snippet}
			</StatCard>
		</div>
		<div class="grid gap-4 @xl:grid-cols-2 @4xl:grid-cols-4">
			<StatCardSkeleton />
			<StatCard title="Загрузилось" icon={Phone}>
				{#snippet value()}55{/snippet}
				{#snippet subtitle()}<p class="text-muted-foreground text-xs">За последние 30 дней</p>{/snippet}
			</StatCard>
		</div>
		<p class="text-muted-foreground text-xs">
			The skeleton and the loaded card must be the same height — otherwise the whole row jumps when the data lands.
		</p>
	</section>

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Chat bubbles, idle and active</h2>
		<p class="text-muted-foreground text-sm">
			Tap a timestamped bubble to reveal its time; tap again to hide it. Scrolling must not open it. Mouse hover and
			keyboard focus keep the same inspection available.
		</p>
		<Card>
			<CardContent class="space-y-2 p-6">
				<ChatBubble
					role="assistant"
					content="Ассистент, обычное состояние"
					timestamp="12:00:00"
					isFirstInGroup
					isLastInGroup
				/>
				<ChatBubble role="assistant" content="Ассистент, активная реплика" isFirstInGroup isLastInGroup active />
				<ChatBubble role="user" content="Клиент, обычное состояние" timestamp="12:00:08" isFirstInGroup isLastInGroup />
				<ChatBubble role="user" content="Клиент, активная реплика" isFirstInGroup isLastInGroup active />
				<ChatBubble
					role="operator"
					content="Оператор после передачи"
					timestamp="12:01:00"
					isFirstInGroup
					isLastInGroup
				/>
				<ChatBubble role="assistant" content={LONG_RU} isFirstInGroup isLastInGroup />
			</CardContent>
		</Card>
		<p class="text-muted-foreground text-xs">
			Active means «звучит сейчас», not «выделено»: the bubble grows from its tail and an equalizer breathes in the
			gutter. No ring — a stroke turns a message into a form control, and no stroke can follow the pseudo-element tail.
		</p>
	</section>

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Alerts</h2>
		<div class="space-y-2">
			{#each ALERT_VARIANTS as variant (variant)}
				<Alert {variant}>{variant} — сообщение для проверки тона и контраста</Alert>
			{/each}
		</div>
	</section>

	<section class="space-y-4" id="buttons">
		<h2 class="text-xl font-semibold">Buttons, every state</h2>
		<p class="text-muted-foreground text-sm">
			Tab through the enabled buttons: keyboard focus adds a distinct outer ring without replacing the primary button’s
			shadow. Disabled and loading buttons stay outside the tab order.
		</p>
		<Card>
			<CardContent class="space-y-3 p-6">
				{#each BUTTON_VARIANTS as variant (variant)}
					<div class="flex flex-col gap-2 @md:flex-row @md:flex-wrap @md:items-center @md:gap-3">
						<span class="text-muted-foreground text-xs @md:w-24">{variant}</span>
						<Button {variant}>Обычная</Button>
						<Button {variant} disabled>Отключена</Button>
						<Button {variant} loading>Загрузка</Button>
					</div>
				{/each}
				<div class="flex flex-col gap-2 border-t pt-3 @md:flex-row @md:flex-wrap @md:items-center @md:gap-3">
					<span class="text-muted-foreground text-xs @md:w-24">спиннер</span>
					{#each ['sm', 'md', 'lg'] as const as size (size)}
						<Spinner {size} />
					{/each}
				</div>
				<div class="flex flex-col gap-2 border-t pt-3 @md:flex-row @md:flex-wrap @md:items-center @md:gap-3">
					<span class="text-muted-foreground text-xs @md:w-24">размеры</span>
					{#each BUTTON_SIZES as size (size)}
						<Button variant="outline" {size} aria-label={size === 'icon' ? 'Позвонить' : undefined}>
							{#if size === 'icon'}<Phone />{:else}{size}{/if}
						</Button>
					{/each}
				</div>
			</CardContent>
		</Card>
	</section>

	<section class="space-y-4" id="row-actions">
		<h2 class="text-xl font-semibold">Row actions: calm at rest, danger on intent</h2>
		<Card>
			<CardContent class="flex items-center gap-4 p-6">
				<RowActions
					class="justify-start"
					actions={[
						{ label: 'Изменить', icon: Pencil, onclick: () => {} },
						{
							label: 'Копировать',
							feedback: rowCopyFeedback.isCopied('row-actions') ? 'Скопировано' : undefined,
							icon: rowCopyFeedback.isCopied('row-actions') ? Check : Copy,
							onclick: () => rowCopyFeedback.copy('Пример для копирования', 'row-actions')
						},
						{ label: 'Обновить ключ', icon: RotateCcw, busy: true, onclick: () => {} },
						{ label: 'Удалить', icon: Trash2, kind: 'destructive', onclick: () => {} }
					]}
				/>
				<span class="text-muted-foreground text-xs">
					Один компонент RowActions: кнопки h-9 (плотность таблиц; одиночная иконка — h-11), иконки h-4, подписи в
					тултипах. Красный появляется на наведении; сплошной красный живёт только на кнопке подтверждения.
				</span>
			</CardContent>
		</Card>
	</section>

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Section header: one title block, one control slot</h2>
		<p class="text-muted-foreground text-sm">
			Every tab that pairs a title with a filter renders this primitive, so sibling tabs keep the same geometry: the
			text block wraps first, the control keeps its width on desktop and scrolls on narrow screens. Selection and
			resizing reveal only the horizontal control; this below-the-fold example must not move the page or keyboard focus.
		</p>
		<div class="@container space-y-6 rounded-lg border p-4">
			<SectionHeader title="История обучения" description="Правила, которые ассистент вывел из звонков.">
				<SegmentedControl
					segments={[
						{ id: 'all', label: `${m.calls_filters_all()} · 22` },
						{ id: 'active', label: `${m.assistants_learning_status_active()} · 8` },
						{ id: 'reverted', label: `${m.assistants_learning_status_reverted()} · 14` }
					]}
					value={learningFilter}
					onchange={(id) => (learningFilter = id)}
				/>
			</SectionHeader>
			<SectionHeader title={m.assistants_analytics_title()}>
				<SegmentedControl
					segments={[
						{ id: 'week', label: 'Неделя' },
						{ id: 'month', label: 'Месяц' }
					]}
					value={attestationPeriod}
					onchange={(id) => (attestationPeriod = id)}
				/>
			</SectionHeader>
		</div>
	</section>

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Waiting and nothing-yet</h2>
		<div class="grid gap-4 @4xl:grid-cols-2">
			<div class="space-y-2">
				<p class="text-muted-foreground text-xs uppercase">Loading</p>
				<SkeletonRows rows={2} />
			</div>
			<div class="space-y-2">
				<p class="text-muted-foreground text-xs uppercase">Loading — flat list</p>
				<SkeletonRows rows={2} flat />
			</div>
			<div class="space-y-2">
				<p class="text-muted-foreground text-xs uppercase">Empty</p>
				<SectionEmpty icon={Inbox} title="Пока ничего нет" description="Данные появятся после первого звонка." />
			</div>
		</div>
	</section>

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Form controls, filled and failing</h2>
		<p class="text-muted-foreground text-sm">
			A filter shows the selection that produced the visible rows. A failed change can be selected again.
		</p>
		<Card>
			<CardContent class="grid grid-cols-1 gap-6 p-6 lg:grid-cols-2">
				<Field label="Название компании" required hint="Как ассистент представляется клиентам">
					{#snippet control(props)}
						<Input {...props} bind:value={inputValue} />
					{/snippet}
				</Field>
				<Field label="Телефон" error="Это не похоже на номер телефона">
					{#snippet control(props)}
						<Input {...props} bind:value={invalidValue} />
					{/snippet}
				</Field>
				<Field label="Описание">
					{#snippet control(props)}
						<Textarea {...props} bind:value={textareaValue} rows={2} autoResize />
					{/snippet}
				</Field>
				<Field label="Тариф">
					{#snippet control(props)}
						<Select {...props} bind:value={selectValue} options={SELECT_OPTIONS} />
					{/snippet}
				</Field>
				<Field label="Поиск с выбором">
					{#snippet control(props)}
						<SearchSelect
							{...props}
							bind:value={searchSelectValue}
							options={SELECT_OPTIONS}
							placeholder="Выберите ассистента"
						/>
					{/snippet}
				</Field>
				<Field label="Дата и время">
					{#snippet control(props)}
						<DateTimePicker {...props} bind:value={dateValue} />
					{/snippet}
				</Field>
				<Field label="Телефон для звонка">
					{#snippet control(props)}
						<PhoneInput {...props} bind:value={phoneValue} />
					{/snippet}
				</Field>
				<Field label="Почта">
					{#snippet control(props)}
						<EmailInput {...props} bind:value={emailValue} />
					{/snippet}
				</Field>
				<Field label="Пароль">
					{#snippet control(props)}
						<PasswordInput {...props} bind:value={passwordValue} />
					{/snippet}
				</Field>
				<Field label="Получатели отчёта">
					{#snippet control(props)}
						<EmailListInput
							{...props}
							{emails}
							onchange={(next) => (emails = next)}
							placeholder="team@alloya.ru"
							helpText="Добавьте несколько адресов. Длинные адреса переносятся внутри плашки."
						/>
					{/snippet}
				</Field>
			</CardContent>
		</Card>
		<Card>
			<CardContent class="grid grid-cols-1 gap-6 p-6 lg:grid-cols-2">
				<div class="space-y-3">
					<div class="flex items-center gap-2">
						<Checkbox bind:checked={checkboxOn} aria-label="Включено" />
						<Label>Включено</Label>
					</div>
					<div class="flex items-center gap-2">
						<Checkbox bind:checked={checkboxOff} aria-label="Выключено" />
						<Label>Выключено</Label>
					</div>
					<div class="flex items-center gap-2">
						<Checkbox checked disabled aria-label="Заблокировано" />
						<Label>Заблокировано</Label>
					</div>
					<div class="flex items-center gap-3">
						<Switch bind:checked={switchOn} aria-label="Переключатель" />
						<Slider bind:value={sliderValue} min={0} max={100} ariaLabel="Громкость" class="flex-1" />
						<span class="text-muted-foreground w-8 text-right text-xs tabular-nums">{sliderValue}</span>
					</div>
					<Slider value={50} min={0} max={100} disabled ariaLabel="Громкость — недоступно" />
				</div>
				<div class="space-y-3">
					<SwitchRow
						title="Лимит расходов"
						description="Останавливать звонки при достижении лимита"
						bind:checked={spendLimitOn}
					/>
					<SwitchRow loading title="Email-рассылка" description="Новости, обновления и предложения." />
					<CheckboxRow bind:checked={consentRowOn}>Согласие в диалоге — вся карточка кликается.</CheckboxRow>
					<div class="space-y-1.5">
						<p class="text-muted-foreground text-xs">Цель звонков</p>
						<SegmentedControl
							segments={[
								{ id: 'informing', label: 'Информирование' },
								{ id: 'service', label: 'Клиентский отдел' }
							]}
							value={callPurposeDemo}
							onchange={(id) => (callPurposeDemo = id)}
						/>
						<p class="text-muted-foreground text-xs">
							{callPurposeDemo === 'service'
								? 'Ответы на обращения и работа с клиентской базой.'
								: 'Подтверждения, напоминания, статусы заказов.'}
						</p>
					</div>
					<NoticeBanner variant="warning" icon={Mail} title="Подтвердите адрес почты">
						Мы отправили письмо на administrator@example.invalid. Пока адрес не подтверждён, звонки на реальные номера,
						аренда номеров и оплата недоступны.
						{#snippet actions()}
							<Button variant="outline" size="sm">Отправить письмо ещё раз</Button>
						{/snippet}
					</NoticeBanner>
					<NoticeBanner
						variant="error"
						icon={TriangleAlert}
						title="Короткий заголовок"
						onDismiss={() => {}}
						dismissLabel="Скрыть"
					>
						Короткий текст.
						{#snippet actions()}
							<Button variant="outline" size="sm">Действие</Button>
						{/snippet}
					</NoticeBanner>
					<CheckboxRow bind:checked={consentFootnoteOn} variant="compact">
						Сноска под формой: мелкий текст и ссылка на <a href="/privacy" class="website-text-link underline"
							>политику</a
						>.
					</CheckboxRow>
					<FileDropZone
						accept=".pdf,.docx,.txt"
						label="Перетащите документы"
						hint="PDF, DOCX или TXT до 10 МБ"
						onupload={() => {}}
					/>
				</div>
			</CardContent>
		</Card>
	</section>

	<section id="page-headers" class="space-y-4">
		<h2 class="text-xl font-semibold">Page headers</h2>
		<div class="flex flex-wrap gap-4">
			<CheckboxRow bind:checked={headerActionsVisible} variant="compact">Показать условные действия</CheckboxRow>
			<CheckboxRow bind:checked={headerLongTitle} variant="compact">Длинный заголовок</CheckboxRow>
			<CheckboxRow bind:checked={headerDescription} variant="compact">Описание</CheckboxRow>
			<CheckboxRow bind:checked={headerBack} variant="compact">Кнопка назад</CheckboxRow>
			<CheckboxRow bind:checked={headerLoading} variant="compact">Загрузка</CheckboxRow>
		</div>
		{#each HEADER_CASES as example (example.id)}
			{#snippet headerActions()}
				{#if example.id === 'status'}
					<span class="text-success-700 flex items-center gap-2 text-sm">
						<CircleCheck class="h-4 w-4" aria-hidden="true" />{m.live_connected()}
					</span>
				{:else if example.id === 'buttons' || headerActionsVisible}
					<Button loading={headerLoading}>{m.try_conversation()}</Button>
					<Button variant="outline" loading={headerLoading}><Copy />{common_duplicate()}</Button>
				{/if}
			{/snippet}
			<Card>
				<CardHeader><CardTitle>{example.label}</CardTitle></CardHeader>
				<CardContent>
					<div data-header-example={example.id}>
						<PageHeader
							title={headerLongTitle
								? 'Ассистент многопрофильного центра «Сверхвысококвалифицированнаястоматология»'
								: 'Заголовок'}
							backHref={headerBack ? '/dashboard' : undefined}
							description={headerDescription ? 'Профиль ассистента на момент звонка.' : undefined}
							actions={example.id === 'absent' ? undefined : headerActions}
							actionLayout={example.id === 'status' ? 'compact' : 'adaptive'}
						/>
						<div class="bg-muted rounded-lg p-4 text-sm">Содержимое страницы</div>
					</div>
				</CardContent>
			</Card>
		{/each}
	</section>

	<section id="action-groups" class="space-y-4">
		<h2 class="text-xl font-semibold">Action groups</h2>
		<Card>
			<CardContent class="space-y-6 p-6">
				<div data-action-example="single" class="space-y-3">
					<h3 class="font-medium">Одно действие</h3>
					<ActionGroup layout="adaptive">
						<Button size="lg" loading={headerLoading}><Plus />{m.assistants_newassistant()}</Button>
					</ActionGroup>
				</div>
				<div data-action-example="pair" class="space-y-3">
					<h3 class="font-medium">Короткая пара</h3>
					<ActionGroup layout="adaptive">
						<Button loading={headerLoading}>{m.try_conversation()}</Button>
						<Button variant="outline" loading={headerLoading}><Copy />{common_duplicate()}</Button>
					</ActionGroup>
				</div>
				<div data-action-example="stack" class="space-y-3">
					<h3 class="font-medium">Форма и длинные подписи</h3>
					<ActionGroup layout="stack">
						<Button loading={headerLoading}>Сохранить настройки рабочего пространства</Button>
						<Button variant="outline" disabled={headerLoading}>Отмена</Button>
					</ActionGroup>
				</div>
				<div data-action-example="compact" class="space-y-3">
					<h3 class="font-medium">Контекст и статус</h3>
					<ActionGroup layout="compact">
						<Badge variant="success">{m.live_connected()}</Badge>
						<Button variant="outline" size="sm">Повторить</Button>
					</ActionGroup>
				</div>
				<div data-action-example="split-form" class="space-y-3">
					<h3 class="font-medium">Форма с удалением</h3>
					<ActionGroup layout="stack" class="gap-3 sm:justify-between">
						<ActionGroup layout="stack">
							<Button loading={headerLoading}>Сохранить настройки рабочего пространства</Button>
							<Button variant="outline" disabled={headerLoading}>Отмена</Button>
						</ActionGroup>
						<Button
							variant="outline"
							class="text-muted-foreground hover:text-destructive focus-visible:text-destructive focus-visible:ring-destructive"
							disabled={headerLoading}
							onclick={() => (confirmOpen = true)}
						>
							{m.assistants_deleteassistant()}
						</Button>
					</ActionGroup>
				</div>
			</CardContent>
		</Card>
	</section>

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Navigation and structure</h2>
		<p class="text-muted-foreground text-sm">
			The surrounding sidebar is the live specimen: check expanded and collapsed states in a short window, including
			search, theme and account. Icons stay in place while the right edge contracts and labels fade; only the navigation
			scrolls vertically. Website flyouts add delayed mouse hover without replacing touch or keyboard activation.
		</p>
		<Card>
			<CardContent class="space-y-5 p-6">
				<PageHeader backHref="/dashboard" title="Заголовок страницы">
					{#snippet actions()}
						<Button>{m.try_conversation()}</Button>
						<Button variant="outline"><Copy />{common_duplicate()}</Button>
					{/snippet}
				</PageHeader>
				<TabNavigation tabs={TABS} {activeTab} onTabChange={(id) => (activeTab = id)} />
				<div class="flex flex-wrap items-center gap-4">
					<SegmentedControl segments={SEGMENTS} value={segment} onchange={(id) => (segment = id)} />
					<DisclosureButton
						label="Дополнительные настройки"
						expanded={disclosureOpen}
						controls="kitchen-sink-disclosure"
						onclick={() => (disclosureOpen = !disclosureOpen)}
					/>
				</div>
				<div id="kitchen-sink-disclosure" hidden={!disclosureOpen}>
					<MarkdownContent value={HISTORICAL_INSTRUCTIONS} />
				</div>
				<h3>
					<DisclosureButton
						label={m.assistants_form_advancedoptions()}
						variant="card"
						expanded={advancedDisclosureOpen}
						controls="kitchen-sink-advanced"
						onclick={() => (advancedDisclosureOpen = !advancedDisclosureOpen)}
					/>
				</h3>
				<div id="kitchen-sink-advanced" hidden={!advancedDisclosureOpen}>
					<p class="text-muted-foreground text-sm">{m.assistants_form_selfimprovedesc()}</p>
				</div>
				<ConfirmDialog
					bind:open={confirmOpen}
					title={m.assistants_deleteassistanttitle()}
					description={m.assistants_confirmdelete()}
					onConfirm={() => (confirmOpen = false)}
				/>
				<MarkdownEditor value={HISTORICAL_INSTRUCTIONS} />
				<FilterBar
					bind:searchValue
					searchPlaceholder={m.calls_filters_searchplaceholder()}
					pending={headerLoading}
					onClear={() => (searchValue = '')}
				/>
				<Pagination
					currentPage={page}
					totalPages={7}
					totalItems={132}
					pageSize={20}
					onchange={(next) => (page = next)}
				/>
			</CardContent>
		</Card>
	</section>

	<section id="dialog-layout" class="space-y-4">
		<h2 class="text-xl font-semibold">Dialog · resize and scroll</h2>
		<Button variant="outline" onclick={() => (layoutDialogOpen = true)}>Открыть длинный диалог</Button>
		<Dialog bind:open={layoutDialogOpen} title="Настройки ассистента для нескольких филиалов" class="max-w-2xl">
			<div class="space-y-4">
				<Field label="Заметка">
					{#snippet control(props)}
						<Textarea {...props} bind:value={dialogDraft} />
					{/snippet}
				</Field>
				{#each [1, 2, 3, 4] as branch (branch)}
					<Card>
						<CardHeader><CardTitle>Филиал {branch}</CardTitle></CardHeader>
						<CardContent><MarkdownContent value={HISTORICAL_INSTRUCTIONS} /></CardContent>
					</Card>
				{/each}
			</div>
			{#snippet footer()}
				<Button onclick={() => (layoutDialogOpen = false)}>Готово</Button>
				<Button variant="outline" onclick={() => (layoutDialogOpen = false)}>Отмена</Button>
			{/snippet}
		</Dialog>
	</section>

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Table</h2>
		<p class="text-muted-foreground text-sm">
			Сортировка: компактно для мыши, область нажатия не меньше 44 × 44 px для касания
		</p>
		<Card>
			<CardContent class="p-0">
				<Table.Root>
					<Table.Header>
						<Table.Row>
							<Table.SortableHead
								column="number"
								label="Номер"
								sortColumn={demoSortColumn}
								sortDirection={demoSortDirection}
								ontoggle={demoToggle}
							/>
							<Table.Head>Статус</Table.Head>
							<Table.SortableHead
								column="duration"
								label="Длительность"
								sortColumn={demoSortColumn}
								sortDirection={demoSortDirection}
								ontoggle={demoToggle}
							/>
						</Table.Row>
					</Table.Header>
					<Table.Body>
						<Table.Row class="table-row-interactive">
							<Table.LinkCell href="/dashboard/calls" primary>+7 999 123-45-67</Table.LinkCell>
							<Table.LinkCell href="/dashboard/calls"><StatusBadge kind="call" status="completed" /></Table.LinkCell>
							<Table.LinkCell href="/dashboard/calls" class="tabular-nums">03:12</Table.LinkCell>
						</Table.Row>
						<Table.Row>
							<Table.Cell>+7 999 765-43-21</Table.Cell>
							<Table.Cell><StatusBadge kind="call" status="dial_rejected" /></Table.Cell>
							<Table.Cell class="tabular-nums">00:07</Table.Cell>
						</Table.Row>
						<Table.Row>
							<Table.Cell colspan={3}>Связанные действия — под звонком, без дополнительного столбца</Table.Cell>
						</Table.Row>
					</Table.Body>
				</Table.Root>
			</CardContent>
		</Card>
	</section>

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Identity, feedback and voice</h2>
		<Card>
			<CardContent class="flex flex-wrap items-center gap-6 p-6">
				<Logo />
				<Avatar name="Алиса Иванова" />
				<Avatar name="Борис Петров" size="lg" />
				<div class="flex items-center gap-2">
					<ThemeIcon />
					<ThemeLabel />
				</div>
				<Tooltip content="Подсказка при наведении">
					<Button variant="outline" size="sm">Наведи на меня</Button>
				</Tooltip>
				<Equalizer />
			</CardContent>
		</Card>
		<Card>
			<CardContent class="space-y-4 p-6">
				<h3 class="font-semibold">Avatar actions · mouse, keyboard and touch</h3>
				<p class="text-muted-foreground text-sm">
					Stage and remove a local image without saving. Touch actions stay visible below the avatar, with separate 44px
					targets; mouse actions appear over it on hover or keyboard focus.
				</p>
				<div class="flex flex-wrap items-start gap-6">
					<AvatarStageField name="Алиса" bind:file={avatarFile} />
					<AvatarEditable name="Загрузка" busy canRemove onpick={() => {}} />
					<AvatarEditable name="Недоступно" disabled canRemove onpick={() => {}} />
				</div>
			</CardContent>
		</Card>
		<Card>
			<CardContent class="space-y-4 p-6">
				<HandoverDivider variant="teammate" target="Мария из отдела продаж" note="Клиент просит человека" />
				<HandoverDivider variant="failed" target="оператор" />
				<LoadError message="Не удалось загрузить список звонков." onRetry={() => {}} />
			</CardContent>
		</Card>
	</section>

	<MoodExamples />

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Call detail, from one canned call</h2>
		<div class="grid gap-4 @4xl:grid-cols-2">
			<Card>
				<CardHeader><CardTitle>Динамика звонков</CardTitle></CardHeader>
				<CardContent><CallChart data={CHART_DAYS} /></CardContent>
			</Card>
			<div class="space-y-4">
				<SummarySection summary={SUMMARY} />
				<SentimentBreakdown sentiment={SENTIMENT} />
			</div>
		</div>
		<div class="grid gap-4 @4xl:grid-cols-2">
			<MoodSection points={MOOD_POINTS} sentiment="positive" sentimentScore={0.62} />
			<Card>
				<CardHeader><CardTitle>Волна настроения, отдельно</CardTitle></CardHeader>
				<CardContent><MoodWave points={MOOD_POINTS} sentiment="positive" /></CardContent>
			</Card>
		</div>
		<Card>
			<CardHeader><CardTitle>Диалог</CardTitle></CardHeader>
			<CardContent class="p-6">
				<MessageList messages={TRANSCRIPT} class="max-h-72 space-y-2">
					{#each [...TRANSCRIPT, ...TRANSCRIPT, ...TRANSCRIPT] as message, i (i)}
						<ChatBubble role={message.role} content={message.content} isFirstInGroup isLastInGroup />
					{/each}
				</MessageList>
				<div class="mt-4 space-y-2" data-interrupted-speech-examples>
					<ChatBubble role="assistant" content="Консультация стоит три тысячи" interrupted />
					<ChatBubble role="assistant" content="" interrupted />
					<ChatBubble role="assistant" content="" />
				</div>
			</CardContent>
		</Card>
		<div class="grid gap-4 @4xl:grid-cols-2">
			<RecordingSection callId="fixture" peaks={PEAKS} recordingDuration={RECORDING_DURATION} {audioUrl} />
			<RecordingSection recordingEnabled={false}>
				{#snippet action()}
					<a
						href="/dashboard/assistants"
						class="text-muted-foreground hover:text-primary mt-3 inline-flex items-center gap-1 text-xs transition-colors pointer-coarse:min-h-11"
					>
						Включить запись
						<ArrowRight class="h-3 w-3" />
					</a>
				{/snippet}
			</RecordingSection>
			<RecordingSection recordingEnabled={true} />
			<Card>
				<CardHeader><CardTitle>Плеер, отдельно</CardTitle></CardHeader>
				<CardContent>
					<AudioPlayer callId="fixture" peaks={PEAKS} recordingDuration={RECORDING_DURATION} {audioUrl} />
					<div class="mt-4" data-long-recording-example>
						<AudioPlayer recordingDuration={36_065} />
					</div>
				</CardContent>
			</Card>
		</div>
		<div class="grid gap-4 @4xl:grid-cols-2">
			<RunwayCard runway={RUNWAY} pending={false} blocked={false} blockedKey={null} />
		</div>
	</section>

	<section class="space-y-4">
		<h2 class="text-xl font-semibold">Long Russian text, where layouts break</h2>
		<Card>
			<CardHeader>
				<CardTitle>{LONG_RU}</CardTitle>
				<CardDescription>{LONG_RU}</CardDescription>
			</CardHeader>
			<CardContent class="flex flex-wrap gap-2">
				<Badge variant="success">{LONG_RU}</Badge>
				<Button>{LONG_RU}</Button>
			</CardContent>
		</Card>
	</section>
</div>
