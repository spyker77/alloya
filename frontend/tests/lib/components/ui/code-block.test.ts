import { afterEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import { toast } from 'svelte-sonner';
import { CodeBlock, type CodeLanguage } from '#lib/components/ui/code-block/index.js';
import { CopyButton } from '#lib/components/ui/copy-button/index.js';
import { MCP_API_KEY_ENV, MCP_CLIENT_CONFIGS, MCP_INTEGRATIONS } from '#lib/data/mcp-integrations.js';
import { COPY_FEEDBACK_DURATION_MS } from '#lib/constants.js';
import * as m from '#lib/i18n/messages-shared.js';
import * as browser from '#lib/utils/browser.js';

const mounted: ReturnType<typeof mount>[] = [];

afterEach(async () => {
	for (const component of mounted.splice(0)) await unmount(component);
	document.body.replaceChildren();
	vi.useRealTimers();
});

function render(code: string, language: CodeLanguage, variant: 'block' | 'inline') {
	const target = document.createElement('div');
	document.body.append(target);
	mounted.push(mount(CodeBlock, { target, props: { code, language, variant, label: 'Example' } }));
	flushSync();
	return target;
}

it('preserves every published configuration and command byte-for-byte through highlighting and copying', async () => {
	const copy = vi.spyOn(browser, 'copyText').mockResolvedValue(true);
	const examples = [
		...MCP_CLIENT_CONFIGS,
		...MCP_INTEGRATIONS.flatMap((integration) => [
			{ code: integration.configCode, language: integration.configLanguage },
			...(integration.verifyCommand === null ? [] : [{ code: integration.verifyCommand, language: 'bash' as const }])
		]),
		{ code: MCP_API_KEY_ENV, language: 'bash' as const },
		{ code: 'npx @modelcontextprotocol/inspector', language: 'bash' as const }
	];
	for (const { code, language } of examples) {
		const target = render(code, language, 'block');
		expect(target.querySelector('code')?.textContent).toBe(code);
		const button = target.querySelector('button')!;
		expect(button.getAttribute('aria-label')).toBe(`${m.common_copy()}: Example`);
		expect(button.textContent?.trim()).toBe('');
		button.click();
		await vi.waitFor(() => expect(button.dataset.copied).toBe('true'));
		expect(button.getAttribute('aria-label')).toBe(m.common_copied());
		expect(copy).toHaveBeenLastCalledWith(code);
	}
});

it('distinguishes keys, strings and simple CLI commands without interpreting markup', () => {
	for (const language of ['json', 'json5', 'yaml'] as const) {
		const code = language === 'yaml' ? 'url: "<script>alert(1)</script>"' : '{"url": "<script>alert(1)</script>"}';
		const target = render(code, language, 'block');
		expect(target.querySelector('.token.property, .token.key')?.textContent).toMatch(/url/);
		expect(target.querySelector('.token.string')?.textContent).toContain('<script>');
		expect(target.querySelector('script')).toBeNull();
		expect(target.querySelector('code')?.textContent).toBe(code);
	}
	for (const command of ['npx', 'gemini', 'openclaw', '/reload-mcp']) {
		const target = render(`${command} --header "Bearer <ваш ключ>"`, 'bash', 'inline');
		expect(target.querySelector('.token.command')?.textContent).toBe(command);
		expect(target.querySelector('.token.string')?.textContent).toContain('Bearer');
	}
});

it('keeps empty, malformed, escaped and oversized text readable and exactly copyable', async () => {
	const copy = vi.spyOn(browser, 'copyText').mockResolvedValue(true);
	const malformed = JSON.stringify({ key: 'quotes " &amp; new\nline' }).slice(0, -1) + '\r\n\t';
	for (const code of ['', malformed, 'a'.repeat(40_000)]) {
		const target = render(code, 'json', 'inline');
		expect(target.querySelector('code')?.textContent).toBe(code);
		target.querySelector('button')!.click();
		await vi.waitFor(() => expect(copy).toHaveBeenLastCalledWith(code));
	}
});

it('retains a named keyboard scroll target and an icon-sized copy button in both layouts', () => {
	for (const variant of ['block', 'inline'] as const) {
		const target = render('a'.repeat(300), 'bash', variant);
		const container = target.querySelector<HTMLElement>('.code-block')!;
		expect(container.classList.contains('copy-reveal')).toBe(true);
		if (variant === 'inline') {
			expect([...container.classList].filter((name) => name.startsWith('bg-'))).toEqual([]);
		} else {
			expect(container.classList.contains('surface')).toBe(true);
		}
		const region = target.querySelector<HTMLElement>('[role="region"]')!;
		expect(region.tabIndex).toBe(0);
		expect(region.getAttribute('aria-label')).toBe('Example');
		region.focus();
		expect(document.activeElement).toBe(region);
		const button = target.querySelector('button')!;
		expect(button.classList.contains('h-11')).toBe(true);
		expect(button.classList.contains('w-11')).toBe(true);
	}
});

it('keeps confirmation alive after a repeated copy and resets it for a changed example', async () => {
	vi.useFakeTimers();
	vi.spyOn(browser, 'copyText').mockResolvedValue(true);
	const code = fromStore(writable('first'));
	mounted.push(
		mount(CodeBlock, {
			target: document.body,
			props: {
				get code() {
					return code.current;
				},
				language: 'bash',
				label: 'Example',
				variant: 'block'
			}
		})
	);
	flushSync();
	const button = document.querySelector('button')!;
	button.click();
	await vi.advanceTimersByTimeAsync(0);
	flushSync();
	expect(button.dataset.copied).toBe('true');
	await vi.advanceTimersByTimeAsync(COPY_FEEDBACK_DURATION_MS - 100);
	button.click();
	await vi.advanceTimersByTimeAsync(150);
	flushSync();
	expect(button.dataset.copied).toBe('true');
	code.current = 'second';
	flushSync();
	expect(button.dataset.copied).toBe('false');
	button.click();
	await vi.advanceTimersByTimeAsync(COPY_FEEDBACK_DURATION_MS + 1);
	flushSync();
	expect(button.dataset.copied).toBe('false');
});

it('reports a rejected clipboard write without showing success', async () => {
	vi.spyOn(browser, 'copyText').mockResolvedValue(false);
	const error = vi.spyOn(toast, 'error');
	const target = render('url: example.com', 'yaml', 'block');
	const button = target.querySelector('button')!;
	button.click();
	await vi.waitFor(() => expect(error).toHaveBeenCalledWith(m.errors_copy_failed()));
	expect(button.dataset.copied).toBe('false');
	expect(button.getAttribute('aria-label')).toBe(`${m.common_copy()}: Example`);
});

it('does not attach optional-copy visibility rules to standalone copy actions', () => {
	mounted.push(mount(CopyButton, { target: document.body, props: { text: 'payment-link', showLabel: true } }));
	flushSync();
	const button = document.querySelector('button')!;
	expect(button.closest('.code-block')).toBeNull();
	expect(button.closest('.copy-reveal')).toBeNull();
	expect(button.textContent).toContain(m.common_copy());
	expect(button.getAttribute('aria-label')).toBe(m.common_copy());
});
