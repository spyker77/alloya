import { describe, expect, it } from 'vitest';

import * as m from '$lib/i18n/messages';

/**
 * Integration tests for every message in ``messages.ts`` that uses the
 * ``plural()`` helper. These lock in the actual Russian wordings against
 * CLDR boundary counts (1 vs 11, 21 vs 11, 2 vs 12, 5 vs 25) so a future
 * edit to any plural message that silently drops a form or swaps two forms
 * fails the test suite instead of shipping.
 *
 * Adding a new plural message? Add a ``describe`` block here with at least
 * one ``one`` / ``few`` / ``many`` / ``other`` count each. The linter (see
 * ``detect-orphan-messages`` for the pattern) can't verify grammar — tests
 * are the gate.
 */

/** Helper: assert that four boundary counts pick four grammatically distinct forms. */
function assertAllFourFormsDistinct(fn: (p: { count: number }) => string) {
	const oneForm = fn({ count: 1 }); // "one" category
	const fewForm = fn({ count: 2 }); // "few" category
	const manyForm = fn({ count: 5 }); // "many" category
	// In our current messages ``other`` form intentionally mirrors ``many`` (integer-only
	// real-world counts), so we don't assert distinctness against it — that's a grammar
	// choice, not a code bug.
	expect(oneForm).not.toBe(fewForm);
	expect(fewForm).not.toBe(manyForm);
	expect(oneForm).not.toBe(manyForm);
}

describe('plural messages — "teen trap" boundaries', () => {
	it('common_callsCount: 1/11/21 pick correct forms (not just trailing digit)', () => {
		expect(m.common_callsCount({ count: 1 })).toBe('1 звонок');
		expect(m.common_callsCount({ count: 11 })).toBe('11 звонков'); // many, not one
		expect(m.common_callsCount({ count: 21 })).toBe('21 звонок'); // one, not many
		expect(m.common_callsCount({ count: 2 })).toBe('2 звонка');
		expect(m.common_callsCount({ count: 12 })).toBe('12 звонков'); // many, not few
		expect(m.common_callsCount({ count: 22 })).toBe('22 звонка'); // few
		expect(m.common_callsCount({ count: 5 })).toBe('5 звонков');
	});

	it('campaigns_form_contactsloaded: past-tense agreement', () => {
		expect(m.campaigns_form_contactsloaded({ count: 1 })).toBe('1 контакт загружен');
		expect(m.campaigns_form_contactsloaded({ count: 2 })).toBe('2 контакта загружено');
		expect(m.campaigns_form_contactsloaded({ count: 5 })).toBe('5 контактов загружено');
		expect(m.campaigns_form_contactsloaded({ count: 11 })).toBe('11 контактов загружено');
		expect(m.campaigns_form_contactsloaded({ count: 21 })).toBe('21 контакт загружен');
	});

	it('dashboard_completedCount / dashboard_errorCount / dashboard_failedcalls / dashboard_sentimentanalyzed', () => {
		expect(m.dashboard_completedCount({ count: 1 })).toBe('1 завершён');
		expect(m.dashboard_completedCount({ count: 2 })).toBe('2 завершено');
		expect(m.dashboard_completedCount({ count: 5 })).toBe('5 завершено');

		expect(m.dashboard_errorCount({ count: 1 })).toBe('1 ошибка');
		expect(m.dashboard_errorCount({ count: 2 })).toBe('2 ошибки');
		expect(m.dashboard_errorCount({ count: 5 })).toBe('5 ошибок');
		expect(m.dashboard_errorCount({ count: 11 })).toBe('11 ошибок');
		expect(m.dashboard_errorCount({ count: 21 })).toBe('21 ошибка');

		expect(m.dashboard_failedcalls({ count: 1 })).toBe('1 неуспешный звонок');
		expect(m.dashboard_failedcalls({ count: 2 })).toBe('2 неуспешных звонка');
		expect(m.dashboard_failedcalls({ count: 5 })).toBe('5 неуспешных звонков');

		expect(m.dashboard_sentimentanalyzed({ count: 1 })).toBe('1 завершённый звонок');
		expect(m.dashboard_sentimentanalyzed({ count: 2 })).toBe('2 завершённых звонка');
		expect(m.dashboard_sentimentanalyzed({ count: 5 })).toBe('5 завершённых звонков');
	});

	it('settings_teammembersdesc: sentence form with terminator preserved across all categories', () => {
		expect(m.settings_teammembersdesc({ count: 1 })).toBe('1 участник в вашем рабочем пространстве.');
		expect(m.settings_teammembersdesc({ count: 2 })).toBe('2 участника в вашем рабочем пространстве.');
		expect(m.settings_teammembersdesc({ count: 5 })).toBe('5 участников в вашем рабочем пространстве.');
	});

	it('dashboard_chartbar_aria: pluralizes internally, appends date', () => {
		expect(m.dashboard_chartbar_aria({ count: 1, date: 'пн' })).toBe('1 звонок пн');
		expect(m.dashboard_chartbar_aria({ count: 3, date: 'вт' })).toBe('3 звонка вт');
		expect(m.dashboard_chartbar_aria({ count: 5, date: 'ср' })).toBe('5 звонков ср');
		// Teen-trap regression guard.
		expect(m.dashboard_chartbar_aria({ count: 11, date: 'чт' })).toBe('11 звонков чт');
	});
});

describe('plural messages — all four forms are distinct where grammar demands', () => {
	// Catches the regression "someone copy-pasted the same form into two categories".
	const pluralMessages: Array<[string, (p: { count: number }) => string]> = [
		['common_callsCount', m.common_callsCount],
		['campaigns_form_contactsloaded', m.campaigns_form_contactsloaded],
		['dashboard_completedCount', m.dashboard_completedCount],
		['dashboard_errorCount', m.dashboard_errorCount],
		['dashboard_failedcalls', m.dashboard_failedcalls],
		['dashboard_sentimentanalyzed', m.dashboard_sentimentanalyzed],
		['settings_teammembersdesc', m.settings_teammembersdesc]
	];

	it.each(pluralMessages)('%s: one/few/many pick grammatically different forms', (_name, fn) => {
		assertAllFourFormsDistinct(fn);
	});
});
