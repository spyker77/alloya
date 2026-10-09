import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const UI = resolve(__dirname, '../src/lib/components/ui');
const read = (rel: string) => readFileSync(resolve(UI, rel), 'utf8');
const TOUCH_BUMPED: Record<string, string> = {
	'button/button.svelte': 'sm sits at 40px — pagination, filter bars and dialog footers all use it',
	'row-actions/row-actions.svelte': 'icon actions were 36px and sat 4px from a destructive delete',
	'email-list-input/email-list-input.svelte': 'recipient removal was a bare 16px icon',
	'mobile-sort-selector/mobile-sort-selector.svelte': 'the sort control was 36px on every list page',
	'tab-navigation/tab-navigation.svelte': 'text-only client tabs were 38px on touch as well as mouse',
	'segmented-control/segmented-control.svelte':
		'segments were 32px tall in all 11 usages — height comes from py-1.5, not from the container width'
};

describe('touch target coherence', () => {
	it('keeps the pointer-coarse bump on every control that was measured under the touch floor', () => {
		const missing = Object.keys(TOUCH_BUMPED).filter((rel) => !/pointer-coarse:(min-)?h-11/.test(read(rel)));

		expect(missing).toEqual([]);
	});

	it('keeps the default and icon button sizes at the touch floor without needing a bump', () => {
		const src = read('button/button.svelte');
		const sizes = src.slice(src.indexOf('size: {'), src.indexOf('defaultVariants'));

		expect(sizes).toMatch(/default: 'h-11/);
		expect(sizes).toMatch(/icon: 'h-11 w-11'/);
	});

	it('never shrinks a row action below the size the button component would give it', () => {
		const src = read('row-actions/row-actions.svelte');

		// size="icon" is h-11; RowActions deliberately overrides to h-9 for table density on a mouse.
		expect(src).toMatch(/size="icon"/);
		expect(src).toMatch(/h-9 w-9 pointer-coarse:h-11 pointer-coarse:w-11/);
	});
});
