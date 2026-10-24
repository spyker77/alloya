import { describe, expect, it } from 'vitest';

import { scrollHints } from '#lib/components/ui/bottom-tab-bar/helpers.js';

describe('scrollHints', () => {
	it('points right when the bar has only just started', () => {
		expect(scrollHints(0, 341, 920)).toEqual({ left: false, right: true });
	});

	it('points both ways in the middle', () => {
		expect(scrollHints(250, 341, 920)).toEqual({ left: true, right: true });
	});

	it('points left once the end is reached, so a finished bar looks finished', () => {
		expect(scrollHints(579, 341, 920)).toEqual({ left: true, right: false });
	});

	it('shows nothing when every tab already fits', () => {
		expect(scrollHints(0, 900, 900)).toEqual({ left: false, right: false });
	});

	it('tolerates the sub-pixel scroll positions a real browser reports', () => {
		expect(scrollHints(578.6, 341, 920)).toEqual({ left: true, right: false });
	});
});
