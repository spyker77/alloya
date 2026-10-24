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
	measuredOn: '2026-10-18',
	calls: 380,
	callsPerCondition: 20,
	strict: { hits: 295, total: 380 },
	grounded: { hits: 299, total: 360 },
	unknownAssessments: 20,
	unassessedQuestions: 21,
	bystanderReplies: { hits: 12, total: 20 },
	timing: { hits: 378, total: 440 },
	onsetMs: { p50: 3748.8950000000004, p90: 5152.5348 },
	completionMs: { p50: 6477.911, p90: 8144.972699999999 },
	conditions: [
		{
			key: 'question/clean',
			label: m.website_technology_row_clean,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3558.648,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'question/street_10',
			label: m.website_technology_row_street10,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3939.6315,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'question/street_5',
			label: m.website_technology_row_street5,
			outcome: { hits: 16, total: 20 },
			onsetMs: 3931.01,
			timing: { hits: 16, total: 20 }
		},
		{
			key: 'question/street_0',
			label: m.website_technology_row_street0,
			outcome: { hits: 14, total: 20 },
			onsetMs: 3724.6935,
			timing: { hits: 14, total: 20 }
		},
		{
			key: 'question/metro_10',
			label: m.website_technology_row_metro10,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3761.3334999999997,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'question/metro_5',
			label: m.website_technology_row_metro,
			outcome: { hits: 17, total: 20 },
			onsetMs: 3746.827,
			timing: { hits: 17, total: 20 }
		},
		{
			key: 'question/metro_0',
			label: m.website_technology_row_metro0,
			outcome: { hits: 19, total: 20 },
			onsetMs: 3958.367,
			timing: { hits: 19, total: 20 }
		},
		{
			key: 'question/cafe_10',
			label: m.website_technology_row_cafe10,
			outcome: { hits: 16, total: 20 },
			onsetMs: 3779.1835,
			timing: { hits: 16, total: 20 }
		},
		{
			key: 'question/cafe_5',
			label: m.website_technology_row_cafe5,
			outcome: { hits: 13, total: 20 },
			onsetMs: 4218.847,
			timing: { hits: 13, total: 20 }
		},
		{
			key: 'question/cafe_0',
			label: m.website_technology_row_cafe0,
			outcome: { hits: 4, total: 20 },
			onsetMs: 4007.5305,
			timing: { hits: 4, total: 20 }
		},
		{
			key: 'cafe_question/cafe_5',
			label: m.website_technology_row_cafe,
			outcome: { hits: 10, total: 20 },
			onsetMs: 3998.3805,
			timing: { hits: 10, total: 20 }
		},
		{
			key: 'bystander_only/cafe_loud',
			label: m.website_technology_row_cafesilent,
			outcome: { hits: 8, total: 20 },
			onsetMs: null,
			timing: { hits: 0, total: 0 }
		},
		{
			key: 'echo/clean',
			label: m.website_technology_row_echo,
			outcome: { hits: 19, total: 20 },
			onsetMs: 3589.248,
			timing: { hits: 19, total: 20 }
		},
		{
			key: 'talkover/clean',
			label: m.website_technology_row_talkover,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3607.202,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'followup/clean',
			label: m.website_technology_row_followup,
			outcome: { hits: 18, total: 20 },
			onsetMs: 3685.3275,
			timing: { hits: 38, total: 40 }
		},
		{
			key: 'correction/clean',
			label: m.website_technology_row_correction,
			outcome: { hits: 17, total: 20 },
			onsetMs: 3744.492,
			timing: { hits: 37, total: 40 }
		},
		{
			key: 'correction/street_5',
			label: m.website_technology_row_correction_street,
			outcome: { hits: 18, total: 20 },
			onsetMs: 3854.382,
			timing: { hits: 38, total: 40 }
		},
		{
			key: 'correction/quiet_clean',
			label: m.website_technology_row_correction_quiet,
			outcome: { hits: 18, total: 20 },
			onsetMs: 3809.552,
			timing: { hits: 37, total: 40 }
		},
		{
			key: 'hold/clean',
			label: m.website_technology_row_hold,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3455.9804999999997,
			timing: { hits: 20, total: 20 }
		}
	] satisfies BenchmarkCondition[]
};
