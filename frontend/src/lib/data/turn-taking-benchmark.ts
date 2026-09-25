import * as m from '$lib/i18n/messages-website';

export interface BenchmarkOutcome {
	hits: number;
	total: number;
}

export interface BenchmarkCondition {
	key: string;
	label: () => string;
	alloya: BenchmarkOutcome;
	baseline: BenchmarkOutcome;
	soonerMs: number | null;
}

export interface TurnTakingBenchmark {
	run: string;
	measuredOn: string;
	calls: number;
	pairs: number;
	callsPerCondition: number;
	soonerMs: number;
	silentCallerAnsweredBystander: { alloya: BenchmarkOutcome; baseline: BenchmarkOutcome };
	cafeBystanderRepliesPerCall: { alloya: number; baseline: number };
	conditions: BenchmarkCondition[];
}

export const TURN_TAKING_BENCHMARK: TurnTakingBenchmark = {
	run: 'benchmark-20260926-083835',
	measuredOn: '2026-09-26',
	calls: 546,
	pairs: 273,
	callsPerCondition: 39,
	soonerMs: 101,
	silentCallerAnsweredBystander: { alloya: { hits: 33, total: 39 }, baseline: { hits: 35, total: 39 } },
	cafeBystanderRepliesPerCall: { alloya: 0.38, baseline: 1.05 },
	conditions: [
		{
			key: 'clean',
			label: m.website_technology_row_clean,
			alloya: { hits: 39, total: 39 },
			baseline: { hits: 39, total: 39 },
			soonerMs: 439
		},
		{
			key: 'street10',
			label: m.website_technology_row_street10,
			alloya: { hits: 39, total: 39 },
			baseline: { hits: 39, total: 39 },
			soonerMs: null
		},
		{
			key: 'street0',
			label: m.website_technology_row_street0,
			alloya: { hits: 38, total: 39 },
			baseline: { hits: 35, total: 39 },
			soonerMs: null
		},
		{
			key: 'metro',
			label: m.website_technology_row_metro,
			alloya: { hits: 38, total: 39 },
			baseline: { hits: 37, total: 39 },
			soonerMs: null
		},
		{
			key: 'cafe',
			label: m.website_technology_row_cafe,
			alloya: { hits: 22, total: 39 },
			baseline: { hits: 15, total: 39 },
			soonerMs: null
		},
		{
			key: 'talkover',
			label: m.website_technology_row_talkover,
			alloya: { hits: 39, total: 39 },
			baseline: { hits: 39, total: 39 },
			soonerMs: 198
		}
	]
};

export function benchmarkCondition(key: string): BenchmarkCondition {
	const condition = TURN_TAKING_BENCHMARK.conditions.find((entry) => entry.key === key);
	if (!condition) throw new Error(`Unknown benchmark condition: ${key}`);
	return condition;
}
