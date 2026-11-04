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
	measuredOn: '2026-11-04',
	calls: 380,
	callsPerCondition: 20,
	strict: { hits: 314, total: 380 },
	grounded: { hits: 328, total: 360 },
	bystanderReplies: { hits: 16, total: 20 },
	timing: { hits: 405, total: 440 },
	onsetMs: { p50: 3690.166, p90: 5341.621800000001 },
	completionMs: { p50: 6502.158, p90: 8230.702000000001 },
	conditions: [
		{
			key: 'question/clean',
			label: m.website_technology_row_clean,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3592.4305000000004,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'question/street_10',
			label: m.website_technology_row_street10,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3488.035,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'question/street_5',
			label: m.website_technology_row_street5,
			outcome: { hits: 19, total: 20 },
			onsetMs: 3576.051,
			timing: { hits: 19, total: 20 }
		},
		{
			key: 'question/street_0',
			label: m.website_technology_row_street0,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3924.5405,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'question/metro_10',
			label: m.website_technology_row_metro10,
			outcome: { hits: 18, total: 20 },
			onsetMs: 3953.0535,
			timing: { hits: 18, total: 20 }
		},
		{
			key: 'question/metro_5',
			label: m.website_technology_row_metro,
			outcome: { hits: 20, total: 20 },
			onsetMs: 4083.7575,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'question/metro_0',
			label: m.website_technology_row_metro0,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3713.1234999999997,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'question/cafe_10',
			label: m.website_technology_row_cafe10,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3840.8360000000002,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'question/cafe_5',
			label: m.website_technology_row_cafe5,
			outcome: { hits: 14, total: 20 },
			onsetMs: 3716.792,
			timing: { hits: 14, total: 20 }
		},
		{
			key: 'question/cafe_0',
			label: m.website_technology_row_cafe0,
			outcome: { hits: 11, total: 20 },
			onsetMs: 4821.222,
			timing: { hits: 11, total: 20 }
		},
		{
			key: 'cafe_question/cafe_5',
			label: m.website_technology_row_cafe,
			outcome: { hits: 12, total: 20 },
			onsetMs: 4912.793,
			timing: { hits: 12, total: 20 }
		},
		{
			key: 'bystander_only/cafe_loud',
			label: m.website_technology_row_cafesilent,
			outcome: { hits: 4, total: 20 },
			onsetMs: null,
			timing: { hits: 0, total: 0 }
		},
		{
			key: 'echo/clean',
			label: m.website_technology_row_echo,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3452.9085,
			timing: { hits: 20, total: 20 }
		},
		{
			key: 'talkover/clean',
			label: m.website_technology_row_talkover,
			outcome: { hits: 17, total: 20 },
			onsetMs: 3680.882,
			timing: { hits: 17, total: 20 }
		},
		{
			key: 'followup/clean',
			label: m.website_technology_row_followup,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3440.5745,
			timing: { hits: 40, total: 40 }
		},
		{
			key: 'correction/clean',
			label: m.website_technology_row_correction,
			outcome: { hits: 19, total: 20 },
			onsetMs: 3760.156,
			timing: { hits: 38, total: 40 }
		},
		{
			key: 'correction/street_5',
			label: m.website_technology_row_correction_street,
			outcome: { hits: 19, total: 20 },
			onsetMs: 3690.7965,
			timing: { hits: 38, total: 40 }
		},
		{
			key: 'correction/quiet_clean',
			label: m.website_technology_row_correction_quiet,
			outcome: { hits: 19, total: 20 },
			onsetMs: 3752.1405,
			timing: { hits: 38, total: 40 }
		},
		{
			key: 'hold/clean',
			label: m.website_technology_row_hold,
			outcome: { hits: 20, total: 20 },
			onsetMs: 3465.6745,
			timing: { hits: 20, total: 20 }
		}
	] satisfies BenchmarkCondition[]
};
