import { readFileSync, readdirSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';

import { describe, expect, it, vi } from 'vitest';

import { createConsentGate } from '#lib/utils/consent-gate.svelte.js';
import { RESOURCE_TIMEOUT_MS, createResource } from '#lib/utils/resource.svelte.js';

const SRC = resolve(__dirname, '../../../src');
const DIALING_SDK_CALLS = ['startCampaign', 'rerunCampaign'];
const GATED_CALL_SITES = ['routes/dashboard/campaigns/[id]/+page.svelte'];

function svelteFiles(dir: string = SRC): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return entry.name === 'generated' ? [] : svelteFiles(path);
		return entry.name.endsWith('.svelte') || entry.name.endsWith('.ts') ? [path] : [];
	});
}

describe('createConsentGate', () => {
	it('resolves false when the user dismisses, so the action aborts', async () => {
		const commit = vi.fn();
		const gate = createConsentGate(commit);

		const granted = gate.require(null);
		gate.cancel();

		expect(await granted).toBe(false);
		expect(commit).not.toHaveBeenCalled();
	});

	it('treats closing the dialog as a refusal', async () => {
		const gate = createConsentGate(async () => {});

		const granted = gate.require(null);
		gate.open = false;

		expect(await granted).toBe(false);
	});

	it('resolves true only after the commit succeeds', async () => {
		const commit = vi.fn().mockResolvedValue(undefined);
		const gate = createConsentGate(commit);

		const granted = gate.require(null);
		gate.accepted = true;
		await gate.confirm();

		expect(await granted).toBe(true);
		expect(commit).toHaveBeenCalledTimes(1);
	});

	it('refuses to confirm while the box is unchecked', async () => {
		const commit = vi.fn();
		const gate = createConsentGate(commit);

		gate.require(null);
		await gate.confirm();

		expect(commit).not.toHaveBeenCalled();
	});

	it('keeps the dialog open when the commit fails, so the user can retry', async () => {
		const gate = createConsentGate(async () => {
			throw new Error('network');
		});

		gate.require(null);
		gate.accepted = true;
		await expect(gate.confirm()).rejects.toThrow('network');

		expect(gate.open).toBe(true);
		expect(gate.accepted, 'the box was cleared, so retry needs a second read of the text').toBe(true);
	});

	it('lets the caller retry after a failed commit', async () => {
		let attempts = 0;
		const gate = createConsentGate(async () => {
			if (++attempts === 1) throw new Error('network');
		});

		const granted = gate.require(null);
		gate.accepted = true;
		await expect(gate.confirm()).rejects.toThrow('network');
		await gate.confirm();

		expect(await granted).toBe(true);
		expect(attempts).toBe(2);
	});

	it('keeps a departed campaign’s attestation from authorizing the next campaign', async () => {
		const first = Promise.withResolvers<void>();
		const gate = createConsentGate(() => first.promise);
		const dial = vi.fn();
		const action = gate.guard(null, createResource(dial));
		const departed = action.run();
		gate.accepted = true;
		const confirming = gate.confirm();
		gate.cancel();

		const next = action.run();
		first.resolve();
		await confirming;
		expect(gate.open).toBe(true);
		expect(gate.accepted).toBe(false);
		gate.cancel();
		await Promise.all([departed, next]);
		expect(dial).not.toHaveBeenCalled();
	});

	it('keeps the human wait off the resource timeout clock', async () => {
		vi.useFakeTimers();
		try {
			const gate = createConsentGate(async () => {});
			const dial = vi.fn().mockResolvedValue(undefined);
			const action = gate.guard(null, createResource(dial));

			const run = action.run();
			await vi.advanceTimersByTimeAsync(RESOURCE_TIMEOUT_MS + 1_000);
			expect(action.error, 'the dialog timed out while the user was reading the legal text').toBe('');

			gate.accepted = true;
			await gate.confirm();
			await run;
			expect(dial, 'consent landed after the deadline and the dial never happened').toHaveBeenCalledTimes(1);
		} finally {
			vi.useRealTimers();
		}
	});

	it('never dials when consent is refused', async () => {
		const gate = createConsentGate(async () => {});
		const dial = vi.fn().mockResolvedValue(undefined);
		const action = gate.guard(null, createResource(dial));

		const run = action.run();
		gate.cancel();

		expect(await run).toBeUndefined();
		expect(dial).not.toHaveBeenCalled();
	});

	it('carries the action note into the same dialog', () => {
		const gate = createConsentGate(async () => {});

		gate.require('перезапуск сбросит счётчики');
		expect(gate.note).toBe('перезапуск сбросит счётчики');

		gate.cancel();
		gate.require(null);
		expect(gate.note, 'a note from the previous action leaked into the next one').toBeNull();
	});

	it('starts every request unchecked — consent is never pre-affirmed', async () => {
		const gate = createConsentGate(async () => {});

		gate.require(null);
		gate.accepted = true;
		gate.cancel();
		gate.require(null);

		expect(gate.accepted).toBe(false);
	});
});

describe('outbound dialing cannot bypass the gate', () => {
	it('calls the dialing SDK only from gated call sites', () => {
		const offenders = svelteFiles()
			.map((file) => ({ path: relative(SRC, file), text: readFileSync(file, 'utf8') }))
			.filter(({ text }) => DIALING_SDK_CALLS.some((fn) => new RegExp(`\\b${fn}\\b`).test(text)))
			.map(({ path }) => path.replace(/\\/g, '/'))
			.filter((path) => !GATED_CALL_SITES.includes(path));

		expect(offenders).toEqual([]);
	});

	it('hands out only guarded handles for the actions that dial', () => {
		const page = readFileSync(resolve(SRC, GATED_CALL_SITES[0]), 'utf8');
		const declarations = [...page.matchAll(/const (startAction|rerunAction) = (\w+(?:\.\w+)?)\(/g)];

		expect(declarations).toHaveLength(2);
		for (const [, name, factory] of declarations) {
			expect(factory, `${name} is a bare resource — pressing its button dials without consent`).toBe(
				'consentGate.guard'
			);
		}
	});

	it('launches a gated action directly, never from a second dialog', () => {
		const page = readFileSync(resolve(SRC, GATED_CALL_SITES[0]), 'utf8');
		const launchers = [...page.matchAll(/function (\w+)\(\)\s*\{[^}]*\b(?:startAction|rerunAction)\.run\(\)/g)].map(
			([, name]) => name
		);
		const dialogs = [...page.matchAll(/<ConfirmDialog[\s\S]*?\/>/g)].map(([tag]) => tag);

		expect(launchers.length).toBeGreaterThan(0);
		const stacked = dialogs.filter((tag) => launchers.some((fn) => new RegExp(`onConfirm=\\{${fn}\\}`).test(tag)));
		expect(stacked, 'a confirm dialog opens before the consent gate — two modals for one decision').toEqual([]);
	});
});

describe('the declared call purpose comes from the customer', () => {
	const PAGE = resolve(SRC, GATED_CALL_SITES[0]);

	it('hardcodes no purpose at the attest call site', () => {
		const page = readFileSync(PAGE, 'utf8');
		const attest = page.match(/apiAttestCampaign\(\{[\s\S]*?\}\)/)?.[0] ?? '';

		expect(attest, 'the attest call must send the picked purpose').toContain('call_purpose: callPurpose');
		expect(attest, 'a literal purpose is a declaration made on the customer behalf').not.toMatch(
			/call_purpose:\s*['"]/
		);
	});

	it('offers exactly the purposes the API accepts self-serve', () => {
		const constants = readFileSync(resolve(SRC, 'lib/constants.ts'), 'utf8');
		const list = constants.match(/SELF_SERVE_CALL_PURPOSES = \[([^\]]+)\]/)?.[1] ?? '';

		expect(list).toContain('CallPurpose.INFORMING');
		expect(list).toContain('CallPurpose.SERVICE');
		expect(list, 'SALES needs explicit ad consent — the API rejects it').not.toContain('SALES');
	});

	it('renders the picker from that list, not a hand-written pair', () => {
		const page = readFileSync(PAGE, 'utf8');

		expect(page).toMatch(/segments=\{SELF_SERVE_CALL_PURPOSES\.map/);
	});
});
