import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const WORKFLOW = JSON.parse(readFileSync(resolve('static/integrations/n8n/alloya-call.json'), 'utf8'));
const ASSISTANT = '3774bf21-39e0-468f-a35f-710645f31e08';
const SOURCE = '5e25abec-d63e-45e0-9b1e-d1f98b2dfc34';
const CALL = '98ac4b09-5a03-41aa-8998-b96bcc0739e3';
const ASSISTANTS = [{ id: ASSISTANT, name: 'QA' }];
const NUMBERS = [{ id: SOURCE, phone_number: '+70000000002', can_place_calls: true }];

function request() {
	return {
		mode: 'call',
		assistant_id: ASSISTANT,
		phone_number_id: SOURCE,
		called_number: '+70000000001',
		context: 'Уточнить время доставки',
		client_reference: 'order:42:delivery',
		approval_expires_at: new Date(Date.now() + 600000).toISOString()
	};
}

function code(id: string, input: unknown, previous: Record<string, unknown>, runIndex = 0) {
	const source = WORKFLOW.nodes.find((node: { id: string }) => node.id === id).parameters.jsCode;
	return new Function('$input', '$', '$runIndex', source)(
		{ first: () => ({ json: input }) },
		(name: string) => ({ first: () => ({ json: previous[name] }) }),
		runIndex
	)[0].json;
}

function review(input: Record<string, unknown>, numbers = NUMBERS, assistants = ASSISTANTS) {
	return code(
		'review',
		{ structuredContent: { result: numbers } },
		{
			'Параметры звонка': input,
			Ассистенты: { structuredContent: { result: assistants } }
		}
	);
}

describe('the downloadable n8n workflow is a bounded operator-authorized call', () => {
	it('imports inactive and read-only, with no secrets, event triggers or automatic write retries', () => {
		expect(WORKFLOW.active).toBe(false);
		expect(
			JSON.parse(WORKFLOW.nodes.find((node: { id: string }) => node.id === 'request').parameters.jsonOutput).mode
		).toBe('discover');
		expect(WORKFLOW.pinData).toEqual({});
		const clients = WORKFLOW.nodes.filter((node: { type: string }) => node.type.endsWith('.mcpClient'));
		expect(clients).toHaveLength(4);
		for (const node of clients) {
			expect(node.typeVersion).toBe(1.1);
			expect(node.parameters).toMatchObject({
				serverTransport: 'httpStreamable',
				authentication: 'bearerAuth',
				endpointUrl: 'https://alloya.ru/mcp',
				inputMode: 'json',
				options: { timeout: 10000 }
			});
			expect(node.retryOnFail).toBe(false);
			expect(node.credentials).toBeUndefined();
			expect(node.continueOnFail).toBeUndefined();
		}
		expect(clients.map((node: { parameters: { tool: { value: string } } }) => node.parameters.tool.value)).toEqual([
			'list_assistants',
			'list_phone_numbers',
			'make_call',
			'get_call'
		]);
		expect(
			WORKFLOW.nodes
				.filter((node: { type: string }) => /trigger/i.test(node.type))
				.map((node: { type: string }) => node.type)
		).toEqual(['n8n-nodes-base.manualTrigger']);
		expect(WORKFLOW.connections['Звонок подтверждён'].main[1]).toEqual([]);
		expect(WORKFLOW.connections['Подождать 15 секунд'].main[0][0].node).toBe('Статус звонка');
		expect(WORKFLOW.settings.executionTimeout).toBe(600);
	});

	it('exposes discovered choices without selecting an arbitrary assistant or dialing an empty catalog', () => {
		expect(review({ mode: 'discover' })).toMatchObject({
			should_dial: false,
			assistants: ASSISTANTS,
			phone_numbers: NUMBERS
		});
		expect(review({ mode: 'discover' }, [], [])).toMatchObject({
			should_dial: false,
			assistants: [],
			phone_numbers: []
		});
		expect(() => review(request(), [], [])).toThrow();
		expect(() => review(request(), [{ ...NUMBERS[0], can_place_calls: false }])).toThrow();
	});

	it('requires current reviewed fields and rejects missing, malformed, expired or unrelated selections', () => {
		const invalid = [
			{ mode: 'CALL' },
			{ mode: undefined },
			{ assistant_id: SOURCE },
			{ phone_number_id: ASSISTANT },
			{ assistant_id: '' },
			{ called_number: '' },
			{ called_number: '+10000000000' },
			{ called_number: '+70000000001;other' },
			{ context: '' },
			{ context: ' ' },
			{ context: 'x'.repeat(1001) },
			{ client_reference: '' },
			{ client_reference: ' ' },
			{ client_reference: 'order:42 ' },
			{ client_reference: 'x'.repeat(256) },
			{ approval_expires_at: '' },
			{ approval_expires_at: 'not-a-dateZ' },
			{ approval_expires_at: '2020-01-01T00:00:00Z' },
			{ approval_expires_at: '2030-01-01T00:00:00' },
			{ approval_expires_at: new Date(Date.now() + 3600000).toISOString() }
		];
		for (const change of invalid) expect(() => review({ ...request(), ...change }), JSON.stringify(change)).toThrow();
		const accepted = review(request());
		expect(accepted.request).toEqual({
			called_number: '+70000000001',
			assistant_id: ASSISTANT,
			phone_number_id: SOURCE,
			context: 'Уточнить время доставки',
			client_reference: 'order:42:delivery'
		});
		expect(accepted.review).toMatchObject({
			assistant: 'QA',
			source: '+70000000002',
			destination: '+70000000001',
			purpose: 'Уточнить время доставки'
		});
	});

	it('keeps the registered identity and refuses malformed or mismatched write receipts', () => {
		const previous = { 'Проверить запрос': { request: request() } };
		const receipt = { call_id: CALL, client_reference: 'order:42:delivery', status: 'queued' };
		expect(code('registered', { structuredContent: receipt }, previous)).toEqual({
			call_id: CALL,
			client_reference: 'order:42:delivery',
			called_number: '+70000000001'
		});
		for (const invalid of [null, {}, { ...receipt, call_id: 'bad' }, { ...receipt, client_reference: 'other' }]) {
			expect(() => code('registered', { structuredContent: invalid }, previous)).toThrow();
		}
	});

	it('distinguishes lifecycle, analysis and receipt uncertainty through the last allowed read', () => {
		const previous = {
			'Начать наблюдение': { call_id: CALL, client_reference: 'order:42:delivery', called_number: '+70000000001' }
		};
		const call = {
			id: CALL,
			client_reference: 'order:42:delivery',
			called_number: '+70000000001',
			status: 'completed',
			outcome: null,
			actions: [],
			unavailable_actions: []
		};
		const observe = (value: object, index: number) =>
			code('observe', { structuredContent: { result: value } }, previous, index);
		for (const status of ['queued', 'processing', 'scheduled', 'completed']) {
			expect(observe({ ...call, status }, 18)).toMatchObject({
				observation: 'waiting',
				continue_polling: true,
				attempts: 19
			});
			expect(observe({ ...call, status }, 19)).toMatchObject({
				observation: 'observation_timeout',
				continue_polling: false,
				attempts: 20
			});
		}
		for (const status of ['cancelled', 'rejected', 'error'])
			expect(observe({ ...call, status }, 0)).toMatchObject({
				observation: 'observed_terminal',
				transport_status: status
			});
		const actions = ['accepted', 'unknown', 'confirmed'].map((outcome, sequence) => ({ outcome, sequence }));
		const result = observe({ ...call, outcome: 'analysis_failed', actions, unavailable_actions: [{ sequence: 5 }] }, 2);
		expect(result).toMatchObject({
			observation: 'observed_terminal',
			outcome: 'analysis_failed',
			actions,
			unavailable_actions: [{ sequence: 5 }]
		});
		expect(result).not.toHaveProperty('booking_success');
		const extracted_data = {
			callback_time: 'лучше в четыре',
			scheduled_callback_at: null,
			appointment_time: 'завтра после трёх',
			appointment_type: 'диагностика подвески'
		};
		const enquiry = observe({ ...call, outcome: 'partial', summary: 'Собеседник оставил заявку', extracted_data }, 0);
		expect(enquiry).toMatchObject({ extracted_data, actions: [], observation: 'observed_terminal' });
		expect(enquiry).not.toHaveProperty('booking_success');
		for (const change of [
			{ id: ASSISTANT },
			{ called_number: '+70000000003' },
			{ client_reference: 'other' },
			{ status: 'booked' },
			{ actions: null },
			{ actions: [{ sequence: 1, outcome: 'booked' }] }
		]) {
			expect(() => observe({ ...call, ...change }, 0)).toThrow();
		}
		expect(() => code('observe', { structuredContent: { result: null } }, previous)).toThrow();
	});
});
