import { computeTierCost, findBestTier, PRICING_TIERS } from '../../../../frontend/src/lib/data/pricing.ts';
import { pricingTierMessages } from '../../../../frontend/src/lib/i18n/lookups-website.ts';

export function quoteMonth(monthlyMinutes: number) {
	if (!Number.isSafeInteger(monthlyMinutes) || monthlyMinutes <= 0) {
		throw new RangeError('Укажите положительное целое число минут');
	}

	const best = findBestTier(monthlyMinutes);
	const options = PRICING_TIERS.map((tier) => {
		const cost = computeTierCost(tier, monthlyMinutes);
		if (!Number.isSafeInteger(cost)) throw new RangeError('Объём слишком велик для точного расчёта');
		return [pricingTierMessages(tier.key).name(), cost] as const;
	});

	return {
		минуты: monthlyMinutes,
		тариф: options[best.index][0],
		стоимость_за_месяц_руб: best.cost,
		варианты_руб: Object.fromEntries(options),
		аренда_номера: 'оплачивается отдельно'
	};
}
