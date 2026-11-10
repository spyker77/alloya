import * as m from '#lib/i18n/messages-website.js';

export interface BenchmarkOutcome {
	hits: number;
	total: number;
}

export interface BenchmarkCondition {
	key: string;
	label: () => string;
	outcome: BenchmarkOutcome;
	onsetMs: number | null;
	timing: BenchmarkOutcome;
}

export const TURN_TAKING_BENCHMARK = {
	measuredOn: '2026-11-10',
	calls: 380,
	callsPerCondition: 20,
	strict: { hits: 323, total: 380 },
	grounded: { hits: 318, total: 360 },
	bystanderReplies: { hits: 14, total: 20 },
	unassessedCalls: 9,
	timing: { hits: 398, total: 440 },
	onsetMs: { p50: 2681.0344999999998, p90: 3882.6954 },
	completionMs: { p50: 5274.6669999999995, p90: 6723.2942 },
	conditions: [
		{
			key: 'question/clean',
			label: m.website_technology_row_clean,
			outcome: { hits: 19, total: 20 },
			onsetMs: 2521.049,
			timing: { hits: 19, total: 20 }
		},
		{
			key: 'question/street_10',
			label: m.website_technology_row_street10,
			outcome: { hits: 20, total: 20 },
			onsetMs: 2618.3959999999997,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'question/street_5',
			label: m.website_technology_row_street5,
			outcome: { hits: 19, total: 20 },
			onsetMs: 2654.707,
			timing: { hits: 19, total: 20 }
		},
		{
			key: 'question/street_0',
			label: m.website_technology_row_street0,
			outcome: { hits: 19, total: 20 },
			onsetMs: 2707.666,
			timing: { hits: 19, total: 20 }
		},
		{
			key: 'question/metro_10',
			label: m.website_technology_row_metro10,
			outcome: { hits: 20, total: 20 },
			onsetMs: 2601.5575,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'question/metro_5',
			label: m.website_technology_row_metro,
			outcome: { hits: 19, total: 20 },
			onsetMs: 2779.187,
			timing: { hits: 19, total: 20 }
		},
		{
			key: 'question/metro_0',
			label: m.website_technology_row_metro0,
			outcome: { hits: 19, total: 20 },
			onsetMs: 2746.515,
			timing: { hits: 19, total: 20 }
		},
		{
			key: 'question/cafe_10',
			label: m.website_technology_row_cafe10,
			outcome: { hits: 18, total: 20 },
			onsetMs: 2775.4845,
			timing: { hits: 18, total: 20 }
		},
		{
			key: 'question/cafe_5',
			label: m.website_technology_row_cafe5,
			outcome: { hits: 16, total: 20 },
			onsetMs: 3159.474,
			timing: { hits: 16, total: 20 }
		},
		{
			key: 'question/cafe_0',
			label: m.website_technology_row_cafe0,
			outcome: { hits: 6, total: 20 },
			onsetMs: 3451.7465,
			timing: { hits: 6, total: 20 }
		},
		{
			key: 'cafe_question/cafe_5',
			label: m.website_technology_row_cafe,
			outcome: { hits: 8, total: 20 },
			onsetMs: 2858.0825,
			timing: { hits: 8, total: 20 }
		},
		{
			key: 'bystander_only/cafe_loud',
			label: m.website_technology_row_cafesilent,
			outcome: { hits: 6, total: 20 },
			onsetMs: null,
			timing: { hits: 0, total: 0 }
		},
		{
			key: 'echo/clean',
			label: m.website_technology_row_echo,
			outcome: { hits: 19, total: 20 },
			onsetMs: 2408.584,
			timing: { hits: 19, total: 20 }
		},
		{
			key: 'talkover/clean',
			label: m.website_technology_row_talkover,
			outcome: { hits: 18, total: 20 },
			onsetMs: 2662.8010000000004,
			timing: { hits: 18, total: 20 }
		},
		{
			key: 'followup/clean',
			label: m.website_technology_row_followup,
			outcome: { hits: 19, total: 20 },
			onsetMs: 2355.078,
			timing: { hits: 39, total: 40 }
		},
		{
			key: 'correction/clean',
			label: m.website_technology_row_correction,
			outcome: { hits: 20, total: 20 },
			onsetMs: 2570.647,
			timing: { hits: 40, total: 40 }
		},
		{
			key: 'correction/street_5',
			label: m.website_technology_row_correction_street,
			outcome: { hits: 19, total: 20 },
			onsetMs: 2832.262,
			timing: { hits: 39, total: 40 }
		},
		{
			key: 'correction/quiet_clean',
			label: m.website_technology_row_correction_quiet,
			outcome: { hits: 20, total: 20 },
			onsetMs: 2794.5535,
			timing: { hits: 40, total: 40 }
		},
		{
			key: 'hold/clean',
			label: m.website_technology_row_hold,
			outcome: { hits: 20, total: 20 },
			onsetMs: 2514.383,
			timing: { hits: 20, total: 20 }
		}
	] satisfies BenchmarkCondition[]
};
