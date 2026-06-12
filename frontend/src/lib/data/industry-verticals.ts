import type { IconComponent } from '$lib/types';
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
} from 'lucide-svelte';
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
				name: 'Росстат — Бытовые услуги 2024',
				url: 'https://rosstat.gov.ru/statistics/price'
			},
			{
				name: 'BusinesStat — Рынок салонов красоты 2025',
				url: 'https://businesstat.ru/russia/services/beauty_salons/'
			},
			{
				name: 'Контур.Фокус — Аналитика бизнеса 2024',
				url: 'https://focus.kontur.ru/site/stats'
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
				name: 'Callibri — Аналитика медицинских клиник 2024',
				url: 'https://callibri.ru/blog/analitika-klinik'
			},
			{
				name: 'НРА / Росстат — Рынок платных медуслуг 2024',
				url: 'https://rosstat.gov.ru/statistics/health'
			},
			{
				name: 'Минздрав РФ — Кадровый дефицит 2025',
				url: 'https://minzdrav.gov.ru/'
			}
		],
		lossCalc: {
			missedPerMonth: { min: 20, max: 400, step: 10, default: 90 },
			avgCheck: { min: 1500, max: 50000, step: 1000, default: 4000 },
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
				name: 'Автостат — Продажи новых автомобилей 2025',
				url: 'https://www.autostat.ru/tags/1/'
			},
			{
				name: 'Ringostat — Аналитика автобизнеса 2024',
				url: 'https://ringostat.com/blog/'
			},
			{
				name: 'Автостат — Рынок автомобилей с пробегом 2025',
				url: 'https://www.autostat.ru/tags/19/'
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
				name: 'АВТОСТАТ — Реестр СТО 2025',
				url: 'https://www.autostat.ru/tags/25/'
			},
			{
				name: 'АВТОСТАТ — Рынок автосервиса 2024',
				url: 'https://www.autostat.ru/infographics/'
			},
			{
				name: 'Avito Работа / Autonews — Спрос на механиков 2025',
				url: 'https://www.autonews.ru/news/'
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
				name: 'Росстат — Гостиничный сектор 2025',
				url: 'https://rosstat.gov.ru/statistics/turizm'
			},
			{
				name: 'Bnovo / BusinesStat — Рынок гостиничных услуг 2025',
				url: 'https://bnovo.ru/blog/hotel-market-in-russia-grew-to-242-million-nights/'
			},
			{
				name: 'Коммерсантъ — Прогноз гостиничного рынка 2026',
				url: 'https://www.kommersant.ru/doc/8379325'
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
				name: 'Контур.Фокус / РИА Новости — Общепит 2026',
				url: 'https://ria.ru/economy/'
			},
			{
				name: 'Коммерсантъ — Кадровый дефицит в HoReCa 2025',
				url: 'https://www.kommersant.ru/theme/3295'
			},
			{
				name: 'BusinesStat / TAdviser — Рынок общепита 2025',
				url: 'https://www.tadviser.ru/index.php/Статья:Общественное_питание_(рынок_России)'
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
				name: 'Smart Ranking — EdTech рынок 2025',
				url: 'https://smartranking.ru/'
			},
			{
				name: 'Коммерсантъ / Smart Ranking — Рост EdTech',
				url: 'https://www.kommersant.ru/theme/3087'
			},
			{
				name: 'Forbes / EdTech Club — Онлайн-образование 2024',
				url: 'https://www.forbes.ru/education'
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
				name: 'Callibri — Коллтрекинг недвижимости 2024',
				url: 'https://callibri.ru/blog/analitika-nedvizhimosti'
			},
			{
				name: 'ДОМ.РФ — Итоги рынка жилья 2025',
				url: 'https://domrf.ru/analytics/'
			},
			{
				name: 'MACON / ЕРЗ.РФ — Нераспроданные новостройки 2025',
				url: 'https://erz.ru/news'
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
				name: 'АКИТ — Интернет-торговля 2025',
				url: 'https://akit.ru/analytics'
			},
			{
				name: 'Data Insight — E-commerce 2025',
				url: 'https://datainsight.ru/ecommerce'
			},
			{
				name: 'E-Promo / Sostav — Стоимость привлечения 2024',
				url: 'https://www.sostav.ru/publication/'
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
