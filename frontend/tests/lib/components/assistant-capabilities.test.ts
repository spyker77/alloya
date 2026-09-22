import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount, type ComponentProps } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import * as api from '$lib/api/generated';
import AssistantCapabilities from '$lib/components/assistant-form/AssistantCapabilities.svelte';
import AssistantForm from '$lib/components/assistant-form/AssistantForm.svelte';
import * as m from '$lib/i18n/messages-dashboard';
import * as shared from '$lib/i18n/messages-shared';

vi.mock('$lib/stores/auth.svelte', () => ({ auth: { activeRole: 'viewer' } }));
vi.mock('$lib/api/generated', async (original) => ({
	...(await original<typeof api>()),
	getAssistantCapabilities: vi.fn(),
	listDocuments: vi.fn().mockResolvedValue({ items: [] }),
	listConnections: vi.fn().mockResolvedValue({ items: [] }),
	listProviders: vi.fn().mockResolvedValue({ items: [] }),
	listMcpConnections: vi.fn().mockResolvedValue({ items: [] })
}));
const result: api.AssistantCapabilities = {
	tools: [],
	issues: [],
	catalog_bytes: 100,
	max_catalog_bytes: 65536,
	max_tools: 64,
	max_concurrent_calls: 4,
	max_attempts_per_call: 32,
	max_writes_per_call: 3,
	max_unclassified_calls_per_call: 12
};
const nativeScrollIntoView = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView');
let target: HTMLDivElement;
let component: ReturnType<typeof mount> | undefined;
function button(label: string) {
	return [...target.querySelectorAll('button')].find((button) => button.textContent?.trim() === label)!;
}
beforeEach(() => {
	vi.clearAllMocks();
	Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
	vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
	vi.stubGlobal(
		'ResizeObserver',
		class {
			observe() {}
			disconnect() {}
		}
	);
	vi.stubGlobal(
		'IntersectionObserver',
		class {
			observe() {}
			disconnect() {}
		}
	);
	target = document.createElement('div');
	document.body.append(target);
	vi.mocked(api.getAssistantCapabilities).mockResolvedValue(result);
});
afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	document.body.replaceChildren();
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
	if (nativeScrollIntoView) Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', nativeScrollIntoView);
	else Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView');
});

it('checks only on demand and preserves reads, writes, unclassified actions and every issue', async () => {
	vi.mocked(api.getAssistantCapabilities).mockResolvedValue({
		...result,
		tools: [false, true, null].map((writes_external, index) => ({
			name: `tool_${index}`,
			description: '<img src=x onerror=alert(1)>',
			writes_external
		})),
		issues: Object.values(api.CapabilityIssueEnum).map((reason) => ({ source: 'MCP <b>remote</b>', reason }))
	});
	component = mount(AssistantCapabilities, {
		target,
		props: { assistantId: 'saved-id', disabled: false, hasUnsavedChanges: false }
	});
	flushSync();
	expect(api.getAssistantCapabilities).not.toHaveBeenCalled();
	button(m.assistants_capabilities_inventory()).click();
	await vi.waitFor(() => expect(target.textContent).toContain('tool_2'));
	for (const label of [
		m.assistants_capabilities_reads(),
		m.assistants_capabilities_writes(),
		m.assistants_capabilities_may_write(),
		m.assistants_capabilities_unavailable(),
		m.assistants_capabilities_unsupported(),
		m.assistants_capabilities_ambiguous(),
		m.assistants_capabilities_connection_limit(),
		m.assistants_capabilities_catalog_limit()
	])
		expect(target.textContent).toContain(label);
	expect(target.querySelectorAll('img, b')).toHaveLength(0);
	expect(target.textContent).toContain('<img src=x onerror=alert(1)>');
	expect(target.textContent).toContain(m.assistants_capabilities_write_limits({ writes: 3, unclassified: 12 }));
	const limits = button(m.assistants_capabilities_limits());
	expect(limits.getAttribute('aria-expanded')).toBe('false');
	const panel = document.getElementById(limits.getAttribute('aria-controls')!)!;
	expect(panel.hidden).toBe(true);
	limits.click();
	flushSync();
	expect(panel.hidden).toBe(false);
	expect(api.getAssistantCapabilities).toHaveBeenCalledWith(
		expect.objectContaining({ path: { assistant_id: 'saved-id' }, throwOnError: true })
	);
});

it('shows a retryable failure and an honest empty inventory without an automatic replacement request', async () => {
	vi.mocked(api.getAssistantCapabilities).mockRejectedValueOnce(new Error('Проверка недоступна'));
	component = mount(AssistantCapabilities, {
		target,
		props: { assistantId: 'saved-id', disabled: false, hasUnsavedChanges: false }
	});
	flushSync();
	button(m.assistants_capabilities_inventory()).click();
	await vi.waitFor(() => expect(target.textContent).toContain('Проверка недоступна'));
	expect(api.getAssistantCapabilities).toHaveBeenCalledOnce();
	expect(target.textContent).not.toContain(m.assistants_capabilities_empty());
	button(shared.common_retry()).click();
	await vi.waitFor(() => expect(target.textContent).toContain(m.assistants_capabilities_empty()));
	expect(api.getAssistantCapabilities).toHaveBeenCalledTimes(2);
	expect(button(m.assistants_capabilities_limits())).toBeUndefined();
});

it('the form previews saved identity only, retains draft separation and invalidates after a new saved revision', async () => {
	const id = fromStore(writable<string | null>(null));
	const revision = fromStore(writable('first'));
	const draft = fromStore(writable('Saved name'));
	const dirty = fromStore(writable(false));
	const disabled = fromStore(writable(false));
	const props: ComponentProps<typeof AssistantForm> = {
		get disabled() {
			return disabled.current;
		},
		get hasUnsavedChanges() {
			return dirty.current;
		},
		showAdvanced: false,
		get assistantId() {
			return id.current;
		},
		get savedRevision() {
			return revision.current;
		},
		get name() {
			return draft.current;
		},
		description: '',
		systemPrompt: '',
		voice: 'alexander',
		amplua: 'neutral',
		sendFirstMessage: false,
		firstMessage: '',
		enabledBuiltinTools: [],
		recordingEnabled: false,
		recordingConsentMessage: '',
		transcriptEmails: ['reports@example.com'],
		forwardPhoneNumber: '',
		selectedKnowledgeDocIds: [],
		selfImproveEnabled: false,
		selectedIntegrationConnectionIds: [],
		selectedMcpConnectionIds: []
	};
	const form = mount(AssistantForm, { target, props });
	component = form;
	flushSync();
	expect(target.querySelector('label[for="transferEnabled"]')?.textContent).toBe(
		'Разрешить перевод звонка на человека'
	);
	expect(target.textContent).not.toContain('Разрешить ассистенту переводить звонок на человека.');
	expect(target.textContent).not.toContain(m.assistants_form_transcriptemails());
	const advanced = button(m.assistants_form_advancedoptions());
	expect(advanced.closest('h2')).not.toBeNull();
	expect(advanced.getAttribute('aria-expanded')).toBe('false');
	advanced.click();
	flushSync();
	expect(advanced.getAttribute('aria-expanded')).toBe('true');
	const headings = [...target.querySelectorAll('h2')].map((heading) => heading.textContent?.trim());
	expect(headings.indexOf(m.assistants_form_transcriptemails())).toBe(
		headings.indexOf(m.assistants_form_selfimprove()) + 1
	);
	expect(target.textContent).toContain('reports@example.com');
	const emailInput = target.querySelector<HTMLInputElement>('input[type="email"]')!;
	const longEmail = 'reports.with.a.long.department.name@example-company.test';
	for (const [value, error] of [
		['invalid', m.assistants_form_transcriptemailinvalid()],
		['reports@example.com', m.assistants_form_transcriptemailduplicate()],
		['reports@EXAMPLE.com', m.assistants_form_transcriptemailduplicate()],
		[longEmail, null]
	] as const) {
		emailInput.value = value;
		emailInput.dispatchEvent(new Event('input', { bubbles: true }));
		emailInput.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
		flushSync();
		expect(target.querySelector('[role="alert"]')?.textContent ?? null).toBe(error);
	}
	advanced.click();
	flushSync();
	expect(target.textContent).not.toContain('reports@example.com');
	advanced.click();
	flushSync();
	expect(target.textContent).toContain('reports@example.com');
	expect(target.textContent).toContain(longEmail);
	const remove = target.querySelector<HTMLButtonElement>(
		`button[aria-label="${shared.common_remove()}: ${longEmail}"]`
	)!;
	disabled.current = true;
	flushSync();
	expect(advanced.disabled).toBe(true);
	expect(target.querySelector<HTMLInputElement>('input[type="email"]')!.disabled).toBe(true);
	expect(remove.disabled).toBe(true);
	disabled.current = false;
	flushSync();
	remove.click();
	flushSync();
	expect(target.textContent).not.toContain(longEmail);
	expect(target.textContent).toContain('reports@example.com');
	const pending = target.querySelector<HTMLInputElement>('input[type="email"]')!;
	pending.value = 'manager@example.com';
	pending.dispatchEvent(new Event('input', { bubbles: true }));
	flushSync();
	advanced.click();
	flushSync();
	expect(await form.validate()).toBe(true);
	flushSync();
	expect(target.textContent).toContain('manager@example.com');
	expect(target.querySelector<HTMLInputElement>('input[type="email"]')!.value).toBe('');
	const invalid = target.querySelector<HTMLInputElement>('input[type="email"]')!;
	invalid.value = 'bad-address';
	invalid.dispatchEvent(new Event('input', { bubbles: true }));
	flushSync();
	expect(await form.validate()).toBe(false);
	flushSync();
	expect(invalid.getAttribute('aria-invalid')).toBe('true');
	invalid.value = '';
	invalid.dispatchEvent(new Event('input', { bubbles: true }));
	flushSync();
	const manage = target.querySelector<HTMLAnchorElement>('a[href="/dashboard/integrations"]');
	expect(manage?.textContent?.trim()).toBe(m.assistants_form_integrationsmanage());
	await vi.waitFor(() =>
		expect(target.querySelector('a[href="/dashboard/knowledge"]')?.className).toBe(manage?.className)
	);
	expect(target.querySelector('#assistant-integrations-heading')?.textContent).toBe(m.integrations_catalog_title());
	expect(target.textContent).toContain(m.integrations_title());
	expect(button(m.assistants_capabilities_inventory())).toBeUndefined();
	id.current = 'saved-id';
	flushSync();
	button(m.assistants_capabilities_inventory()).click();
	await vi.waitFor(() => expect(target.textContent).toContain(m.assistants_capabilities_empty()));
	draft.current = 'Unsaved name';
	dirty.current = true;
	flushSync();
	expect(target.textContent).toContain(m.assistants_capabilities_save_first());
	expect(target.textContent).not.toContain(m.assistants_capabilities_empty());
	expect(api.getAssistantCapabilities).toHaveBeenCalledOnce();
	expect(vi.mocked(api.getAssistantCapabilities).mock.calls[0][0]).not.toHaveProperty('body');
	revision.current = 'second';
	dirty.current = false;
	flushSync();
	expect(target.textContent).not.toContain(m.assistants_capabilities_empty());
	expect(api.getAssistantCapabilities).toHaveBeenCalledOnce();
	button(m.assistants_capabilities_inventory()).click();
	await vi.waitFor(() => expect(api.getAssistantCapabilities).toHaveBeenCalledTimes(2));
});
