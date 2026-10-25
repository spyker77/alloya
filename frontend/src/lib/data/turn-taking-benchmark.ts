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
	measuredOn: '2026-10-25',
	calls: 380,
	callsPerCondition: 20,
	strict: { hits: 320, total: 380 },
	grounded: { hits: 326, total: 360 },
	unknownAssessments: 0,
	unassessedQuestions: 0,
	bystanderReplies: { hits: 14, total: 20 },
	timing: { hits: 406, total: 440 },
	onsetMs: { p50: 3106.5865, p90: 4356.8895 },
	completionMs: { p50: 5720.6515, p90: 7357.4155 },
	conditions: [
		{
			key: 'question/clean',
			label: m.website_technology_row_clean,
			outcome: { hits: 20, total: 20 },
			onsetMs: 2969.1549999999997,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'question/street_10',
			label: m.website_technology_row_street10,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3143.3545000000004,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'question/street_5',
			label: m.website_technology_row_street5,
			outcome: { hits: 19, total: 20 },
			onsetMs: 3228.921,
			timing: { hits: 19, total: 20 }
		},
		{
			key: 'question/street_0',
			label: m.website_technology_row_street0,
			outcome: { hits: 18, total: 20 },
			onsetMs: 3077.343,
			timing: { hits: 18, total: 20 }
		},
		{
			key: 'question/metro_10',
			label: m.website_technology_row_metro10,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3185.91,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'question/metro_5',
			label: m.website_technology_row_metro,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3081.4300000000003,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'question/metro_0',
			label: m.website_technology_row_metro0,
			outcome: { hits: 19, total: 20 },
			onsetMs: 3197.291,
			timing: { hits: 19, total: 20 }
		},
		{
			key: 'question/cafe_10',
			label: m.website_technology_row_cafe10,
			outcome: { hits: 19, total: 20 },
			onsetMs: 3263.261,
			timing: { hits: 19, total: 20 }
		},
		{
			key: 'question/cafe_5',
			label: m.website_technology_row_cafe5,
			outcome: { hits: 16, total: 20 },
			onsetMs: 3578.2015,
			timing: { hits: 16, total: 20 }
		},
		{
			key: 'question/cafe_0',
			label: m.website_technology_row_cafe0,
			outcome: { hits: 6, total: 20 },
			onsetMs: 3514.3370000000004,
			timing: { hits: 6, total: 20 }
		},
		{
			key: 'cafe_question/cafe_5',
			label: m.website_technology_row_cafe,
			outcome: { hits: 11, total: 20 },
			onsetMs: 3339.67,
			timing: { hits: 11, total: 20 }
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
			outcome: { hits: 20, total: 20 },
			onsetMs: 2892.781,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'talkover/clean',
			label: m.website_technology_row_talkover,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3041.314,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'followup/clean',
			label: m.website_technology_row_followup,
			outcome: { hits: 19, total: 20 },
			onsetMs: 2943.779,
			timing: { hits: 39, total: 40 }
		},
		{
			key: 'correction/clean',
			label: m.website_technology_row_correction,
			outcome: { hits: 19, total: 20 },
			onsetMs: 3042.395,
			timing: { hits: 39, total: 40 }
		},
		{
			key: 'correction/street_5',
			label: m.website_technology_row_correction_street,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3109.285,
			timing: { hits: 40, total: 40 }
		},
		{
			key: 'correction/quiet_clean',
			label: m.website_technology_row_correction_quiet,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3207.9480000000003,
			timing: { hits: 40, total: 40 }
		},
		{
			key: 'hold/clean',
			label: m.website_technology_row_hold,
			outcome: { hits: 20, total: 20 },
			onsetMs: 2844.138,
			timing: { hits: 20, total: 20 }
		}
	] satisfies BenchmarkCondition[]
};
