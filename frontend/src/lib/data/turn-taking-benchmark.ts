import * as m from '$lib/i18n/messages-website';

export interface BenchmarkOutcome {
	hits: number;
	total: number;
}

export interface BenchmarkCondition {
	key: string;
	label: () => string;
	callerSilent: boolean;
	alloya: BenchmarkOutcome;
	baseline: BenchmarkOutcome;
	soonerMs: number | null;
}

export interface TurnTakingBenchmark {
	run: string;
	measuredOn: string;
	calls: number;
	callsPerCondition: number;
	soonerMs: number;
	cafeBystanderRepliesPerCall: { alloya: number; baseline: number };
	conditions: BenchmarkCondition[];
}

export const TURN_TAKING_BENCHMARK: TurnTakingBenchmark = {
	run: 'benchmark-20260926-083835',
	measuredOn: '2026-09-26',
	calls: 546,
	callsPerCondition: 39,
	soonerMs: 101,
	cafeBystanderRepliesPerCall: { alloya: 0.72, baseline: 1.23 },
	conditions: [
		{
			key: 'clean',
			label: m.website_technology_row_clean,
			callerSilent: false,
			alloya: { hits: 39, total: 39 },
			baseline: { hits: 39, total: 39 },
			soonerMs: 439
		},
		{
			key: 'street10',
			label: m.website_technology_row_street10,
			callerSilent: false,
			alloya: { hits: 39, total: 39 },
			baseline: { hits: 39, total: 39 },
			soonerMs: null
		},
		{
			key: 'street0',
			label: m.website_technology_row_street0,
			callerSilent: false,
			alloya: { hits: 38, total: 39 },
			baseline: { hits: 35, total: 39 },
			soonerMs: null
		},
		{
			key: 'metro',
			label: m.website_technology_row_metro,
			callerSilent: false,
			alloya: { hits: 38, total: 39 },
			baseline: { hits: 37, total: 39 },
			soonerMs: null
		},
		{
			key: 'cafe',
			label: m.website_technology_row_cafe,
			callerSilent: false,
			alloya: { hits: 22, total: 39 },
			baseline: { hits: 15, total: 39 },
			soonerMs: null
		},
		{
			key: 'talkover',
			label: m.website_technology_row_talkover,
			callerSilent: false,
			alloya: { hits: 39, total: 39 },
			baseline: { hits: 39, total: 39 },
			soonerMs: 198
		},
		{
			key: 'cafeSilent',
			label: m.website_technology_row_cafesilent,
			callerSilent: true,
			alloya: { hits: 6, total: 39 },
			baseline: { hits: 4, total: 39 },
			soonerMs: null
		}
	]
};

export function benchmarkCondition(key: string): BenchmarkCondition {
	const condition = TURN_TAKING_BENCHMARK.conditions.find((entry) => entry.key === key);
	if (!condition) throw new Error(`Unknown benchmark condition: ${key}`);
	return condition;
}
