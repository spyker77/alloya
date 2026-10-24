import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount, type ComponentProps } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import * as api from '#lib/api/generated/index.js';
import AssistantForm from '#lib/components/assistant-form/AssistantForm.svelte';
import * as m from '#lib/i18n/messages-dashboard.js';
import * as shared from '#lib/i18n/messages-shared.js';
import { integrationStatusLabel } from '#lib/i18n/lookups-dashboard.js';

vi.mock('#lib/stores/auth.svelte.js', () => ({ auth: { activeRole: 'viewer' } }));
vi.mock('#lib/api/generated/index.js', async (original) => ({
	...(await original<typeof api>()),
	getAssistantCapabilities: vi.fn(),
	listDocuments: vi.fn().mockResolvedValue({ items: [] }),
	listConnections: vi.fn().mockResolvedValue({ items: [] }),
	listProviders: vi.fn().mockResolvedValue({ items: [] }),
	listVoices: vi.fn().mockResolvedValue(['sofia', 'vera', 'denis']),
	listMcpConnections: vi.fn().mockResolvedValue({ items: [] })
}));
const nativeScrollIntoView = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView');
let target: HTMLDivElement;
let component: ReturnType<typeof mount> | undefined;
function button(label: string) {
	return [...target.querySelectorAll('button')].find((button) => button.textContent?.trim() === label)!;
}
function formProps(): ComponentProps<typeof AssistantForm> {
	return {
		name: 'Saved name',
		description: '',
		systemPrompt: '## Роль\nПомогай клиентам',
		voice: api.YandexVoiceEnum.DENIS,
		amplua: api.YandexAmpluaEnum.NEUTRAL,
		sendFirstMessage: false,
		firstMessage: '',
		enabledBuiltinTools: [],
		recordingEnabled: false,
		recordingConsentMessage: '',
		transcriptEmails: [],
		forwardPhoneNumber: '',
		selectedKnowledgeDocIds: [],
		selfImproveEnabled: false,
		showAdvanced: true,
		selectedIntegrationConnectionIds: null,
		selectedMcpConnectionIds: null
	};
}
function connection(status: api.IntegrationStatusEnum): api.IntegrationConnectionResponse {
	return {
		id: status,
		workspace_id: 'workspace',
		provider: api.IntegrationProviderEnum.BITRIX24,
		display_name: `CRM ${status}`,
		external_account_id: status,
		external_account_name: null,
		auth_type: api.IntegrationAuthTypeEnum.STATIC_TOKEN,
		config: {},
		status,
		last_error: null,
		last_health_check_at: null,
		created_at: '2026-10-07T00:00:00Z',
		updated_at: '2026-10-07T00:00:00Z'
	};
}
beforeEach(() => {
	vi.clearAllMocks();
	vi.mocked(api.listConnections).mockResolvedValue({ items: [] });
	vi.mocked(api.listMcpConnections).mockResolvedValue({ items: [] });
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

it('inspects missing configuration without committing a pending email, expanding sections or moving focus', async () => {
	const props = {
		...formProps(),
		name: '',
		sendFirstMessage: true,
		recordingEnabled: true,
		enabledBuiltinTools: [api.BuiltinToolEnum.TRANSFER],
		systemPrompt: 'ЗАПОЛНИТЕ перед запуском',
		transcriptEmailDraft: 'pending@example.com',
		showAdvanced: false
	};
	const form = mount(AssistantForm, { target, props });
	component = form;
	flushSync();
	await vi.waitFor(() => expect(api.listMcpConnections).toHaveBeenCalled());
	await vi.waitFor(() => expect(form.inspect().warnings).not.toContain(m.assistants_form_configurationloading()));
	flushSync();
	const before = target.innerHTML;
	const focused = document.activeElement;
	expect(form.inspect()).toMatchObject({
		issues: {
			name: m.assistants_form_namerequired(),
			first_message: m.assistants_form_firstmessagerequired(),
			recording_consent_message: m.assistants_form_consentmessagerequired(),
			forward_phone_number: m.assistants_form_forwardnumberrequired()
		},
		warnings: [m.assistants_form_promptplaceholderwarning(), m.assistants_form_pendingemailreview()]
	});
	flushSync();
	expect(target.innerHTML).toBe(before);
	expect(document.activeElement).toBe(focused);
	expect(props.transcriptEmailDraft).toBe('pending@example.com');
	expect(props.transcriptEmails).toEqual([]);
});

it('reports missing instructions through inspection and the normal save validation', async () => {
	const form = mount(AssistantForm, { target, props: { ...formProps(), systemPrompt: '😀'.repeat(5) } });
	component = form;
	flushSync();
	expect(form.inspect().issues.system_prompt).toBeTruthy();
	expect(await form.validate()).toBe(false);
	flushSync();
	expect(target.querySelector('[data-invalid="true"]')?.getAttribute('role')).toBe('group');
	expect(target.querySelector('[role="alert"]')?.textContent).toContain(form.inspect().issues.system_prompt);
});

it('keeps advanced settings and integration setup free of action diagnostics', async () => {
	const draft = fromStore(writable('Saved name'));
	const disabled = fromStore(writable(false));
	const props: ComponentProps<typeof AssistantForm> = {
		...formProps(),
		get disabled() {
			return disabled.current;
		},
		showAdvanced: false,
		get name() {
			return draft.current;
		},
		transcriptEmails: ['reports@example.com'],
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
	expect(target.textContent).not.toContain('Доступные действия');
	draft.current = 'Unsaved name';
	flushSync();
	expect(target.textContent).not.toContain('Доступные действия');
	expect(api.getAssistantCapabilities).not.toHaveBeenCalled();
});

it('preserves all, selected and empty connection scopes without exposing tool diagnostics', async () => {
	vi.mocked(api.listConnections).mockResolvedValue({ items: Object.values(api.IntegrationStatusEnum).map(connection) });
	vi.mocked(api.listMcpConnections).mockResolvedValue({
		items: [
			{
				id: 'mcp',
				workspace_id: 'workspace',
				display_name: 'Запись клиентов',
				server_url: 'https://example.test/mcp',
				transport: api.McpTransportEnum.STREAMABLE_HTTP,
				auth_type: api.McpAuthTypeEnum.NONE,
				created_at: '2026-10-07T00:00:00Z',
				updated_at: '2026-10-07T00:00:00Z'
			}
		]
	});
	const integrations = fromStore(writable<string[] | null>(null));
	const mcp = fromStore(writable<string[] | null>(null));
	component = mount(AssistantForm, {
		target,
		props: {
			...formProps(),
			get selectedIntegrationConnectionIds() {
				return integrations.current;
			},
			set selectedIntegrationConnectionIds(value) {
				integrations.current = value;
			},
			get selectedMcpConnectionIds() {
				return mcp.current;
			},
			set selectedMcpConnectionIds(value) {
				mcp.current = value;
			}
		}
	});
	await vi.waitFor(() => expect(target.querySelector('#useAllIntegrations')).not.toBeNull());
	await vi.waitFor(() => expect(target.querySelector('#useAllMcp')).not.toBeNull());
	const toggle = (id: string) => {
		target.querySelector<HTMLButtonElement>(`#${id}`)!.click();
		flushSync();
	};
	toggle('useAllIntegrations');
	toggle('useAllMcp');
	expect(integrations.current).toEqual([api.IntegrationStatusEnum.ACTIVE]);
	expect(mcp.current).toEqual(['mcp']);
	for (const status of Object.values(api.IntegrationStatusEnum)) {
		const control = target.querySelector<HTMLButtonElement>(`#integration-toggle-${status}`)!;
		expect(control.disabled).toBe(status !== api.IntegrationStatusEnum.ACTIVE);
		expect(target.textContent).toContain(integrationStatusLabel(status));
	}
	toggle('integration-toggle-active');
	toggle('mcp-toggle-mcp');
	expect(integrations.current).toEqual([]);
	expect(mcp.current).toEqual([]);
	toggle('useAllIntegrations');
	toggle('useAllMcp');
	expect(integrations.current).toBeNull();
	expect(mcp.current).toBeNull();
	expect(target.textContent).not.toMatch(/Доступные действия|Технические ограничения/);
	expect(api.getAssistantCapabilities).not.toHaveBeenCalled();
});

it('retains retryable connection failures without clearing existing access selections', async () => {
	vi.spyOn(console, 'error').mockImplementation(() => {});
	vi.mocked(api.listConnections).mockRejectedValueOnce(new Error('Connections unavailable'));
	vi.mocked(api.listMcpConnections).mockRejectedValueOnce(new Error('MCP unavailable'));
	const integrations = fromStore(writable<string[] | null>(['saved-crm']));
	const mcp = fromStore(writable<string[] | null>(['saved-mcp']));
	component = mount(AssistantForm, {
		target,
		props: {
			...formProps(),
			get selectedIntegrationConnectionIds() {
				return integrations.current;
			},
			set selectedIntegrationConnectionIds(value) {
				integrations.current = value;
			},
			get selectedMcpConnectionIds() {
				return mcp.current;
			},
			set selectedMcpConnectionIds(value) {
				mcp.current = value;
			}
		}
	});
	await vi.waitFor(() => expect(target.querySelectorAll('section button[disabled][role="switch"]')).toHaveLength(2));
	for (const id of ['assistant-integrations-heading', 'assistant-mcp-heading']) {
		const section = target.querySelector(`#${id}`)!.closest('section')!;
		expect(section.textContent).toContain(shared.errors_loadingdata());
		expect(section.querySelector<HTMLButtonElement>('[role="switch"]')!.disabled).toBe(true);
		const retry = [...section.querySelectorAll('button')].find(
			(control) => control.textContent?.trim() === shared.common_retry()
		)!;
		retry.click();
	}
	await vi.waitFor(() => expect(target.textContent).toContain(m.assistants_form_integrationsnone()));
	await vi.waitFor(() => expect(target.textContent).toContain(m.assistants_form_mcpserversnone()));
	expect(api.listConnections).toHaveBeenCalledTimes(2);
	expect(api.listMcpConnections).toHaveBeenCalledTimes(2);
	expect(integrations.current).toEqual(['saved-crm']);
	expect(mcp.current).toEqual(['saved-mcp']);
	expect(api.getAssistantCapabilities).not.toHaveBeenCalled();
});
