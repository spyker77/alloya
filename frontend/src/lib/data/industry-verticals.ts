import type { IconComponent } from '#lib/types.js';
import {
	Scissors,
	Stethoscope,
	Car,
	Wrench,
	Hotel,
	UtensilsCrossed,
	GraduationCap,
	Building2,
	ShoppingCart
} from '@lucide/svelte';
import type { VerticalLossConfig } from './loss-calculator';

export interface SourceLink {
	name: string;
	url: string;
}

export interface IndustryVertical {
	slug: string;
	icon: IconComponent;
	i18nKey: string;
	colorClass: string;
	relevantRoles: string[];
	statCount: 3;
	useCaseCount: number;
	comparisonCount: 3;
	sourceLinks: SourceLink[];
	lossCalc: VerticalLossConfig;
}

export const INDUSTRY_VERTICALS: IndustryVertical[] = [
	{
		slug: 'beauty',
		icon: Scissors,
		i18nKey: 'byuti',
		colorClass: 'bg-pink-500',
		relevantRoles: ['appointment', 'reminder', 'satisfaction', 'support'],
		statCount: 3,
		useCaseCount: 4,
		comparisonCount: 3,
		sourceLinks: [
			{
				name: 'Callibri — «Как обрабатывают лиды на B2C рынке» (12.09.2025)',
				url: 'https://callibri.ru/blog/issledovanie-klientskih-obrashchenij-rynka-uslug-b2c-2025'
			},
			{
				name: '«Коммерсантъ» по данным Росстата — «Красоте урезали бюджет» (27.02.2026)',
				url: 'https://www.kommersant.ru/doc/8476333'
			},
			{
				name: 'BusinesStat на РБК Магазин исследований — парикмахерские и салоны красоты (01.09.2025)',
				url: 'https://marketing.rbc.ru/articles/16029/'
			}
		],
		lossCalc: {
			missedPerMonth: { min: 20, max: 400, step: 10, default: 70 },
			avgCheck: { min: 1000, max: 10000, step: 250, default: 2500 },
			bookingShare: 0.55
		}
	},
	{
		slug: 'clinics',
		icon: Stethoscope,
		i18nKey: 'kliniki',
		colorClass: 'bg-rose-500',
		relevantRoles: ['appointment', 'reminder', 'qualification', 'support'],
		statCount: 3,
		useCaseCount: 4,
		comparisonCount: 3,
		sourceLinks: [
			{
				name: 'Callibri — «Как обрабатывают лиды на рынке медицины» (18.09.2025)',
				url: 'https://callibri.ru/blog/issledovanie-klientskih-obrashchenij-rynka-mediciny-2025'
			},
			{
				name: 'OneLink для Callibri — «Как клиники работают с заявками» (02.07.2026)',
				url: 'https://callibri.ru/blog/kak-kliniki-rabotayut-s-zayavkami'
			}
		],
		lossCalc: {
			missedPerMonth: { min: 20, max: 400, step: 10, default: 90 },
			avgCheck: { min: 1500, max: 50000, step: 500, default: 4000 },
			bookingShare: 0.6
		}
	},
	{
		slug: 'auto-dealers',
		icon: Car,
		i18nKey: 'avtosalony',
		colorClass: 'bg-sky-500',
		relevantRoles: ['sales', 'appointment', 'reminder', 'qualification'],
		statCount: 3,
		useCaseCount: 4,
		comparisonCount: 3,
		sourceLinks: [
			{
				name: 'Callibri — «Как обрабатывают лиды на рынке автобизнеса» (16.09.2025)',
				url: 'https://callibri.ru/blog/issledovanie-klientskih-obrashchenij-rynka-avtobiznesa-2025'
			}
		],
		lossCalc: {
			missedPerMonth: { min: 20, max: 400, step: 10, default: 70 },
			avgCheck: { min: 20000, max: 500000, step: 10000, default: 80000 },
			bookingShare: 0.12
		}
	},
	{
		slug: 'auto-repair',
		icon: Wrench,
		i18nKey: 'avtoservisy',
		colorClass: 'bg-amber-500',
		relevantRoles: ['appointment', 'support', 'reminder', 'qualification'],
		statCount: 3,
		useCaseCount: 4,
		comparisonCount: 3,
		sourceLinks: [
			{
				name: 'Callibri — «Как обрабатывают лиды на рынке автобизнеса» (16.09.2025)',
				url: 'https://callibri.ru/blog/issledovanie-klientskih-obrashchenij-rynka-avtobiznesa-2025'
			},
			{
				name: 'АВТОСТАТ — число точек автосервиса (29.12.2025)',
				url: 'https://www.autostat.ru/infographics/61553/'
			},
			{
				name: 'АВТОСТАТ — ёмкость рынка автосервиса (12.01.2026)',
				url: 'https://www.autostat.ru/infographics/61565/'
			}
		],
		lossCalc: {
			missedPerMonth: { min: 20, max: 400, step: 10, default: 70 },
			avgCheck: { min: 1500, max: 30000, step: 500, default: 6000 },
			bookingShare: 0.55
		}
	},
	{
		slug: 'hotels',
		icon: Hotel,
		i18nKey: 'oteli',
		colorClass: 'bg-purple-500',
		relevantRoles: ['appointment', 'support', 'satisfaction', 'qualification'],
		statCount: 3,
		useCaseCount: 4,
		comparisonCount: 3,
		sourceLinks: [
			{
				name: 'Calltouch — дозваниваемость в индустрии туризма (04.05.2023)',
				url: 'https://www.calltouch.ru/blog/v-sfere-turizma-do-51-klientov-ne-dozvanivayutsya-do-kompanij-issledovanie-calltouch/'
			},
			{
				name: 'Profi.Travel по данным Института Гайдара — каналы бронирования (13.02.2026)',
				url: 'https://profi.travel/news/64140/details'
			},
			{
				name: '«Ведомости» — дефицит кадров у отельеров (05.08.2025)',
				url: 'https://www.vedomosti.ru/society/news/2025/08/05/1129407-s-defitsitom-kadrov'
			}
		],
		lossCalc: {
			missedPerMonth: { min: 20, max: 400, step: 10, default: 90 },
			avgCheck: { min: 2000, max: 40000, step: 1000, default: 8000 },
			bookingShare: 0.5
		}
	},
	{
		slug: 'restaurants',
		icon: UtensilsCrossed,
		i18nKey: 'restorany',
		colorClass: 'bg-orange-500',
		relevantRoles: ['appointment', 'support', 'satisfaction', 'reminder'],
		statCount: 3,
		useCaseCount: 4,
		comparisonCount: 3,
		sourceLinks: [
			{
				name: 'Data Insight и ФРиО — доставка из ресторанов (03.09.2025)',
				url: 'https://datainsight.ru/DI_Restaurant_Delivery_2025'
			},
			{
				name: 'РИА Новости по данным «Контур.Фокуса» — число заведений общепита (20.01.2026)',
				url: 'https://ria.ru/20260120/obschepit-2069036986.html'
			},
			{
				name: 'BusinesStat на РБК Магазин исследований — оборот общепита (03.02.2026)',
				url: 'https://marketing.rbc.ru/articles/16377/'
			}
		],
		lossCalc: {
			missedPerMonth: { min: 20, max: 400, step: 10, default: 110 },
			avgCheck: { min: 1000, max: 15000, step: 250, default: 3000 },
			bookingShare: 0.45
		}
	},
	{
		slug: 'education',
		icon: GraduationCap,
		i18nKey: 'obrazovanie',
		colorClass: 'bg-indigo-500',
		relevantRoles: ['sales', 'reminder', 'qualification', 'satisfaction'],
		statCount: 3,
		useCaseCount: 4,
		comparisonCount: 3,
		sourceLinks: [
			{
				name: 'Smart Ranking — «Edtech-рынок вырос в 2025 году на 12%» (04.02.2026)',
				url: 'https://smartranking.ru/ru/analytics/edtechs/edtech-rynok-vyros-v-2025-godu-na-12/'
			},
			{
				name: '«СенатИнформ» по данным Минобрнауки — сколько людей учатся онлайн (23.06.2025)',
				url: 'https://senatinform.ru/news/rynok_onlayn_obrazovaniya_vyros_v_10_raz_za_pyat_let/'
			},
			{
				name: 'РБК Тренды по опросу «Нетологии» — намерение учиться (24.11.2025)',
				url: 'https://trends.rbc.ru/trends/education/692412399a79474b2d95a90f'
			}
		],
		lossCalc: {
			missedPerMonth: { min: 20, max: 400, step: 10, default: 70 },
			avgCheck: { min: 3000, max: 100000, step: 1000, default: 25000 },
			bookingShare: 0.5
		}
	},
	{
		slug: 'real-estate',
		icon: Building2,
		i18nKey: 'nedvizhimost',
		colorClass: 'bg-blue-500',
		relevantRoles: ['qualification', 'sales', 'appointment', 'support'],
		statCount: 3,
		useCaseCount: 4,
		comparisonCount: 3,
		sourceLinks: [
			{
				name: 'Callibri — «Как обрабатывают лиды на рынке недвижимости» (23.09.2025)',
				url: 'https://callibri.ru/blog/issledovanie-klientskih-obrashcheniy-rynka-nedvizhimosti-2025'
			}
		],
		lossCalc: {
			missedPerMonth: { min: 20, max: 400, step: 10, default: 70 },
			avgCheck: { min: 10000, max: 600000, step: 10000, default: 100000 },
			bookingShare: 0.1
		}
	},
	{
		slug: 'ecommerce',
		icon: ShoppingCart,
		i18nKey: 'internetmagaziny',
		colorClass: 'bg-teal-500',
		relevantRoles: ['support', 'confirmation', 'sales', 'reminder'],
		statCount: 3,
		useCaseCount: 4,
		comparisonCount: 3,
		sourceLinks: [
			{
				name: 'Callibri — «Как обрабатывают заявки в региональном e-commerce» (29.09.2025)',
				url: 'https://callibri.ru/blog/issledovanie-klientskih-obrashcheniy-regionalnogo-rynka-e-commerce-2025'
			},
			{
				name: 'АКИТ — итоги интернет-торговли за 2025 год (19.02.2026)',
				url: 'https://akit.ru/news/11-5-trln-rublej-akit-podvela-itogi-internet-torgovli-za-2025-god'
			},
			{
				name: 'Retail.ru по данным E-Promo — стоимость конверсии в e-commerce (02.06.2026)',
				url: 'https://www.retail.ru/news/stoimost-konversii-vyrosla-na-26-a-cpa-v-e-commerce-pochti-na-40-sostoyanie-rekl-2-iyunya-2026-278412/'
			}
		],
		lossCalc: {
			missedPerMonth: { min: 20, max: 400, step: 10, default: 90 },
			avgCheck: { min: 1000, max: 20000, step: 250, default: 4000 },
			bookingShare: 0.5
		}
	}
];

export function getVerticalBySlug(slug: string): IndustryVertical | undefined {
	return INDUSTRY_VERTICALS.find((v) => v.slug === slug);
}
