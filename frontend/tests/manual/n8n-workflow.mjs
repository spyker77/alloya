import assert from 'node:assert/strict';
import { createHash, randomUUID } from 'node:crypto';
import { execFile } from 'node:child_process';
import { chmod, copyFile, mkdir, mkdtemp, readFile, writeFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

export const IMAGE = 'n8nio/n8n:2.42.6@sha256:526daa38b68e923cc00c5280d18b4da5d489f115a73bdbf3b8e452b184197a9a';
export const ASSISTANT = '3774bf21-39e0-468f-a35f-710645f31e08';
export const SOURCE = '5e25abec-d63e-45e0-9b1e-d1f98b2dfc34';
export const CALL = '98ac4b09-5a03-41aa-8998-b96bcc0739e3';
export const TOKEN = 'synthetic-n8n-qa-not-a-real-api-key';
const SCRIPT = fileURLToPath(import.meta.url);
const FRONTEND = resolve(dirname(SCRIPT), '../..');
export const TEMPLATE = resolve(FRONTEND, 'static/integrations/n8n/alloya-call.json');
const EXEC = promisify(execFile);

export function request() {
	return {
		mode: 'call',
		assistant_id: ASSISTANT,
		phone_number_id: SOURCE,
		called_number: '+70000000001',
		context: 'Уточнить удобное время доставки тестового заказа',
		client_reference: 'qa:delivery:42',
		approval_expires_at: new Date(Date.now() + 20 * 60000).toISOString()
	};
}

export function catalogs() {
	return {
		assistants: [{ id: ASSISTANT, name: 'Доставка QA', role: 'support', description: null }],
		numbers: [
			{ id: SOURCE, phone_number: '+70000000002', friendly_name: 'QA', status: 'active', can_place_calls: true }
		]
	};
}

export function detail(input, status, outcome) {
	return {
		id: CALL,
		direction: 'outgoing',
		called_number: input.called_number,
		status,
		duration_seconds: 1,
		created_at: '2026-10-11T12:00:00Z',
		summary: null,
		extracted_data: null,
		client_reference: input.client_reference,
		end_call_reason: null,
		outcome,
		sentiment: null,
		actions: [],
		unavailable_actions: [],
		transcript: null,
		recording_url: null
	};
}

const SDK_FIXTURE = `import ast
import json
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path
from typing import Annotated
from uuid import UUID

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AwareDatetime, Field
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from src.schemas.dial import CALL_CONTEXT_MAX_CHARS, ClientReference
from src.schemas.mcp_telephony import AssistantInfo, CallDetail, CallPlaced, PhoneNumberInfo

DATA = json.loads(Path('/qa/sdk-data.json').read_text())
STATE = {'calls': [], 'writes': [], 'reads': 0}
MCP_MAX_TRANSCRIPT_SELECTION = 50
SERVER = MCPServer('alloya-sdk-qa')

def fixture(name, args):
    args = json.loads(json.dumps(args, default=str))
    STATE['calls'].append({'name': name, 'arguments': args})
    if name == 'list_assistants':
        return [AssistantInfo.model_validate(row) for row in DATA['catalogs']['assistants']]
    if name == 'list_phone_numbers':
        return [PhoneNumberInfo.model_validate(row) for row in DATA['catalogs']['numbers']]
    if name == 'make_call':
        assert args['called_number'] == '+70000000001'
        STATE['writes'].append(args)
        return CallPlaced(call_id=DATA['call']['id'], client_reference=args['client_reference'], status='queued', message='Synthetic admission')
    assert args['call_id'] == DATA['call']['id']
    assert not args['include_transcript'] and not args['include_recording']
    STATE['reads'] += 1
    return CallDetail.model_validate(DATA['call'] | {'status': 'processing' if STATE['reads'] == 1 else 'completed', 'outcome': 'partial' if STATE['reads'] >= 3 else None})

source = ast.parse(Path('/app/src/mcp_server.py').read_text())
for node in source.body:
    if isinstance(node, ast.AsyncFunctionDef) and node.name in {'list_assistants', 'list_phone_numbers', 'make_call', 'get_call'}:
        node.decorator_list = []
        node.body = [ast.parse(f'return fixture({node.name!r}, locals())').body[0]]
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), '<current hosted signature>', 'exec'))
        SERVER.add_tool(globals()[node.name])

async def control(request):
    return JSONResponse(STATE)

INNER = SERVER.streamable_http_app(streamable_http_path='/', stateless_http=True, transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=['mcp-sdk:8765']))

async def authenticated(scope, receive, send):
    if dict(scope['headers']).get(b'authorization') != b'Bearer synthetic-n8n-qa-not-a-real-api-key':
        await JSONResponse({'error': 'Unauthorized'}, status_code=401)(scope, receive, send)
        return
    await INNER(scope, receive, send)

@asynccontextmanager
async def lifespan(app):
    async with SERVER.session_manager.run():
        yield

print(json.dumps({'mcp_version': version('mcp')}), flush=True)
APP = Starlette(routes=[Route('/control', control, methods=['GET', 'POST']), Mount('/mcp', app=authenticated)], lifespan=lifespan)
uvicorn.run(APP, host='0.0.0.0', port=8765, log_level='warning')
`;

async function serve() {
	let state = { scenario: 'discover', calls: [], writes: [], reads: 0 };
	const tools = [
		{ name: 'list_assistants', inputSchema: { type: 'object', properties: { limit: { type: 'integer' } } } },
		{ name: 'list_phone_numbers', inputSchema: { type: 'object', properties: { limit: { type: 'integer' } } } },
		{
			name: 'make_call',
			inputSchema: {
				type: 'object',
				required: ['called_number', 'assistant_id', 'phone_number_id', 'context', 'client_reference'],
				properties: Object.fromEntries(
					['called_number', 'assistant_id', 'phone_number_id', 'context', 'client_reference'].map((name) => [
						name,
						{ type: 'string' }
					])
				)
			}
		},
		{
			name: 'get_call',
			inputSchema: {
				type: 'object',
				required: ['call_id'],
				properties: {
					call_id: { type: 'string' },
					include_transcript: { type: 'boolean' },
					include_recording: { type: 'boolean' }
				}
			}
		}
	];
	createServer(async (req, res) => {
		const send = (status, body) => {
			res.writeHead(status, { 'Content-Type': 'application/json' });
			res.end(JSON.stringify(body));
		};
		let raw = '';
		for await (const chunk of req) raw += chunk;
		if (req.url === '/control') {
			if (req.method === 'POST') {
				const next = JSON.parse(raw);
				state = { scenario: next.scenario, calls: [], writes: next.preserve ? state.writes : [], reads: 0 };
			}
			return send(200, state);
		}
		if (
			req.headers.authorization !== `Bearer ${TOKEN}` ||
			state.scenario === 'expired_key' ||
			state.scenario === 'revoked_key'
		)
			return send(401, { error: 'Unauthorized' });
		if (req.method !== 'POST') return send(405, {});
		const message = JSON.parse(raw);
		const reply = (result) => send(200, { jsonrpc: '2.0', id: message.id, result });
		if (message.method === 'initialize')
			return reply({
				protocolVersion: '2025-03-26',
				capabilities: { tools: {} },
				serverInfo: { name: 'alloya-synthetic-contract', version: '1' }
			});
		if (message.id === undefined) {
			res.writeHead(202);
			return res.end();
		}
		if (message.method === 'tools/list') return reply({ tools });
		if (message.method === 'ping') return reply({});
		if (message.method !== 'tools/call') return send(400, {});
		const { name, arguments: args } = message.params;
		state.calls.push({ name, arguments: args });
		const result = (value) =>
			reply({ content: [{ type: 'text', text: JSON.stringify(value) }], structuredContent: value, isError: false });
		const error = (text) => reply({ content: [{ type: 'text', text }], isError: true });
		const catalog = catalogs();
		if (name === 'list_assistants')
			return result({ result: state.scenario === 'empty_catalog' ? [] : catalog.assistants });
		if (name === 'list_phone_numbers') {
			if (state.scenario === 'inactive_source') catalog.numbers[0].can_place_calls = false;
			return result({ result: catalog.numbers });
		}
		if (name === 'make_call') {
			if (state.scenario === 'revoked_before_dial') return send(401, { error: 'Unauthorized' });
			if (state.scenario === 'tool_error') return error('Dial refused');
			if (state.scenario === 'unsafe_destination') return error('Calls to this number are not supported');
			if (args.assistant_id !== ASSISTANT || args.phone_number_id !== SOURCE || args.called_number !== '+70000000001')
				return error('Unexpected synthetic destination');
			const existing = state.writes.find((row) => row.client_reference === args.client_reference);
			if (existing && JSON.stringify(existing) !== JSON.stringify(args))
				return error('Different call under this reference');
			if (!existing) state.writes.push(args);
			if (state.scenario === 'lost_receipt') return send(503, { error: 'Receipt lost after admission' });
			if (state.scenario === 'dial_timeout') return;
			return result({
				call_id: CALL,
				client_reference: args.client_reference,
				status: 'queued',
				message: 'Call registered'
			});
		}
		if (name === 'get_call') {
			assert.equal(args.call_id, CALL);
			assert.equal(args.include_transcript, false);
			assert.equal(args.include_recording, false);
			state.reads++;
			if (state.scenario === 'revoked_after_dial') return send(401, { error: 'Unauthorized' });
			if (state.scenario === 'missing_call') return result({ result: null });
			if (state.scenario === 'read_timeout') return;
			const terminal = ['cancelled', 'rejected', 'error'].includes(state.scenario) ? state.scenario : 'completed';
			const done = state.scenario === 'pending' ? 'processing' : state.reads === 1 ? 'processing' : terminal;
			const call = detail(
				state.writes[0],
				done,
				done === 'completed' && state.scenario !== 'analysis_pending' && state.reads >= 3 ? 'resolved' : null
			);
			if (state.scenario === 'wrong_call') call.id = ASSISTANT;
			if (state.scenario === 'malformed_receipt') call.actions = [{ sequence: 1, outcome: 'booked' }];
			if (state.scenario === 'uncertain_receipts') {
				call.actions = ['accepted', 'unknown', 'confirmed'].map((outcome, index) => ({
					assistant_id: ASSISTANT,
					assistant_name: 'Доставка QA',
					tool_name: 'delivery_request',
					outcome,
					summary: 'Recorded result',
					sequence: index + 1,
					created_at: '2026-10-11T12:00:00Z'
				}));
				call.unavailable_actions = [{ sequence: 5, created_at: '2026-10-11T12:00:00Z' }];
			}
			return result({ result: call });
		}
		return error('Unknown tool');
	}).listen(8765, '127.0.0.1');
}

async function run() {
	const sdk = process.argv[2] === 'sdk';
	const workflow = JSON.parse(await readFile(TEMPLATE, 'utf8'));
	const outputBase = resolve(FRONTEND, '../backend/output');
	await mkdir(outputBase, { recursive: true });
	const output = await mkdtemp(`${outputBase}/n8n-qa-`);
	await chmod(output, 0o777);
	const container = `alloya-n8n-qa-${randomUUID().slice(0, 8)}`;
	const network = `${container}-network`;
	const server = `${container}-sdk`;
	const endpoint = sdk ? 'http://mcp-sdk:8765' : 'http://127.0.0.1:8765';
	const docker = async (...args) => EXEC('docker', args, { maxBuffer: 20 * 1024 * 1024, timeout: 180000 });
	const credential = [
		{ id: 'synthetic-alloya', name: 'Synthetic alloya only', type: 'httpBearerAuth', data: { token: TOKEN } }
	];
	await writeFile(resolve(output, 'credentials.json'), JSON.stringify(credential));
	await copyFile(SCRIPT, resolve(output, 'n8n-workflow.mjs'));
	const report = {
		image: IMAGE,
		workflow_sha256: createHash('sha256')
			.update(await readFile(TEMPLATE))
			.digest('hex'),
		cases: [],
		planned: [],
		unstarted: [],
		completed: 0,
		failed: 0,
		errors: [],
		limitations: [
			'Synthetic MCP server, not production backend or PSTN',
			'Wait intervals shortened to 0.01 seconds except the paced_wait case',
			'No RU hosting, customer permissions or voice-quality certification'
		]
	};
	try {
		if (sdk) {
			const backend = (await docker('image', 'inspect', 'alloya-backend', '--format', '{{.Id}}')).stdout.trim();
			report.backend_image = backend;
			report.hosted_source_sha256 = createHash('sha256')
				.update(await readFile(resolve(FRONTEND, '../backend/src/mcp_server.py')))
				.digest('hex');
			const catalog = catalogs();
			catalog.assistants[0].role = 'support_agent';
			const call = detail(request(), 'completed', 'partial');
			call.extracted_data = {
				callback_time: 'лучше в четыре',
				scheduled_callback_at: '2026-11-17T13:00:00Z',
				email: 'client@example.com'
			};
			call.actions = ['accepted', 'unknown'].map((outcome, sequence) => ({
				assistant_id: ASSISTANT,
				assistant_name: 'QA',
				tool_name: 'delivery_request',
				outcome,
				summary: 'Synthetic result',
				sequence,
				created_at: call.created_at
			}));
			await writeFile(resolve(output, 'sdk-data.json'), JSON.stringify({ catalogs: catalog, call }));
			await writeFile(resolve(output, 'sdk.py'), SDK_FIXTURE);
			await docker('network', 'create', '--internal', network);
			await docker(
				'run',
				'-d',
				'--name',
				server,
				'--network',
				network,
				'--network-alias',
				'mcp-sdk',
				'--cpus',
				'1',
				'--memory',
				'512m',
				'-v',
				`${output}:/qa:ro`,
				'-v',
				`${resolve(FRONTEND, '../backend/src')}:/app/src:ro`,
				'-e',
				'PYTHONPATH=/app',
				'--entrypoint',
				'python',
				backend,
				'/qa/sdk.py'
			);
		}
		await docker(
			'run',
			'-d',
			'--name',
			container,
			'--network',
			sdk ? network : 'none',
			'--cpus',
			'1',
			'--memory',
			'2g',
			'-v',
			`${output}:/qa`,
			'-e',
			'N8N_DIAGNOSTICS_ENABLED=false',
			'-e',
			'N8N_VERSION_NOTIFICATIONS_ENABLED=false',
			'-e',
			'N8N_TEMPLATES_ENABLED=false',
			'--entrypoint',
			'sh',
			IMAGE,
			'-c',
			sdk ? 'exec tail -f /dev/null' : 'node /qa/n8n-workflow.mjs serve & exec tail -f /dev/null'
		);
		await docker('exec', container, 'n8n', 'import:credentials', '--input=/qa/credentials.json');
		const control = async (body) => {
			const expression = `fetch('${endpoint}/control', ${body ? JSON.stringify({ method: 'POST', body: JSON.stringify(body) }) : '{}'}).then(r=>r.text()).then(console.log)`;
			const response = await docker('exec', container, 'node', '-e', expression);
			return JSON.parse(response.stdout);
		};
		const cases = [
			{ name: 'discover', input: { mode: 'discover' }, writes: 0 },
			{ name: 'empty_catalog', input: { mode: 'discover' }, writes: 0 },
			{ name: 'invalid_input', input: { called_number: '' }, fails: true, writes: 0 },
			{ name: 'expired_approval', input: { approval_expires_at: '2020-01-01T00:00:00Z' }, fails: true, writes: 0 },
			{ name: 'inactive_source', fails: true, writes: 0 },
			{ name: 'expired_key', fails: true, writes: 0 },
			{ name: 'revoked_key', fails: true, writes: 0 },
			{ name: 'revoked_before_dial', fails: true, writes: 0 },
			{ name: 'unsafe_destination', fails: true, writes: 0 },
			{ name: 'tool_error', fails: true, writes: 0 },
			{ name: 'paced_wait', writes: 1, reads: 3 },
			{ name: 'uncertain_receipts', writes: 1, reads: 3 },
			...['cancelled', 'rejected', 'error'].map((name) => ({ name, writes: 1, reads: 2 })),
			{ name: 'pending', writes: 1, reads: 20 },
			{ name: 'analysis_pending', writes: 1, reads: 20 },
			{ name: 'wrong_call', fails: true, writes: 1, reads: 1 },
			{ name: 'missing_call', fails: true, writes: 1, reads: 1 },
			{ name: 'malformed_receipt', fails: true, writes: 1, reads: 1 },
			{ name: 'revoked_after_dial', fails: true, writes: 1, reads: 1 },
			{ name: 'read_timeout', fails: true, writes: 1, reads: 1 },
			{ name: 'dial_timeout', fails: true, writes: 1, reads: 0 },
			{ name: 'lost_receipt', fails: true, writes: 1, reads: 0 },
			{ name: 'manual_same_reference_retry', preserve: true, writes: 1, reads: 3 },
			{
				name: 'changed_reference_parameters',
				preserve: true,
				input: { context: 'Другая цель' },
				fails: true,
				writes: 1,
				reads: 0
			}
		];
		const selected = process.argv.slice(3);
		const planned = sdk
			? [{ name: 'current_sdk_contract', writes: 1, reads: 3 }]
			: cases.filter((test) => !selected.length || selected.includes(test.name));
		report.planned = planned.map((test) => test.name);
		report.unstarted = [...report.planned];
		await writeFile(resolve(output, 'results.json'), JSON.stringify(report, null, 2));
		for (const test of planned) {
			const candidate = structuredClone(workflow);
			candidate.id = `qa-${test.name}`;
			candidate.nodes.find((node) => node.id === 'request').parameters.jsonOutput = JSON.stringify({
				...request(),
				...test.input
			});
			for (const node of candidate.nodes.filter((node) => node.type.endsWith('.mcpClient'))) {
				node.parameters.endpointUrl = `${endpoint}/mcp`;
				node.credentials = { httpBearerAuth: { id: 'synthetic-alloya', name: 'Synthetic alloya only' } };
			}
			if (test.name !== 'paced_wait') candidate.nodes.find((node) => node.id === 'wait').parameters.amount = 0.01;
			await control({ scenario: test.name, preserve: test.preserve });
			await writeFile(resolve(output, 'workflow.json'), JSON.stringify(candidate));
			await docker('exec', container, 'n8n', 'import:workflow', '--input=/qa/workflow.json');
			const start = Date.now();
			let execution;
			try {
				execution = await docker('exec', container, 'n8n', 'execute', `--id=${candidate.id}`, '--rawOutput');
			} catch (error) {
				execution = { stdout: error.stdout ?? '', stderr: error.stderr ?? '', error: error.message };
			}
			await writeFile(resolve(output, `${test.name}.log`), execution.stdout + '\n' + execution.stderr);
			const state = await control();
			await writeFile(resolve(output, `${test.name}.wire.json`), JSON.stringify(state, null, 2));
			let verdict;
			try {
				assert.equal(state.writes.length, test.writes, 'admitted writes');
				if (test.reads !== undefined) assert.equal(state.reads, test.reads, 'status reads');
				assert.ok(state.calls.filter((call) => call.name === 'make_call').length <= 1, 'no automatic redial');
				const jsonStart = execution.stdout.indexOf('{\n  "');
				let end = execution.stdout.lastIndexOf('}');
				let result;
				while (end > jsonStart) {
					try {
						result = JSON.parse(execution.stdout.slice(jsonStart, end + 1));
						break;
					} catch {
						end = execution.stdout.lastIndexOf('}', end - 1);
					}
				}
				assert.ok(result?.data?.resultData, 'complete n8n execution result');
				const failure = result.data?.resultData?.error;
				assert.equal(Boolean(failure), Boolean(test.fails), failure?.message);
				const runs = result.data?.resultData?.runData ?? {};
				const observations = runs['Результат наблюдения'];
				const observed = observations?.at(-1)?.data?.main?.[0]?.[0]?.json;
				if (!test.fails && test.writes) {
					assert.equal(observed.observation, test.reads === 20 ? 'observation_timeout' : 'observed_terminal');
					if (test.name === 'uncertain_receipts') {
						assert.deepEqual(
							observed.actions.map((action) => action.outcome),
							['accepted', 'unknown', 'confirmed']
						);
						assert.equal(observed.unavailable_actions.length, 1);
						assert.equal(observed.booking_success, undefined);
					}
					if (sdk) {
						assert.deepEqual(observed.extracted_data, {
							callback_time: 'лучше в четыре',
							scheduled_callback_at: '2026-11-17T13:00:00Z',
							appointment_time: null,
							appointment_type: null,
							email: 'client@example.com',
							promised_payment_amount: null
						});
						assert.equal(observed.booking_success, undefined);
						assert.deepEqual(
							observed.actions.map((action) => action.outcome),
							['accepted', 'unknown']
						);
					}
				}
				if (test.name === 'paced_wait') assert.ok(Date.now() - start >= 30000, 'real wait nodes');
				verdict = {
					name: test.name,
					passed: true,
					writes: state.writes.length,
					reads: state.reads,
					seconds: (Date.now() - start) / 1000
				};
			} catch (error) {
				verdict = { name: test.name, passed: false, error: error.message };
			}
			report.cases.push(verdict);
			report.unstarted = report.planned.slice(report.cases.length);
			report.completed = report.cases.length;
			report.failed = report.cases.filter((test) => !test.passed).length;
			await writeFile(resolve(output, 'results.json'), JSON.stringify(report, null, 2));
			console.log(JSON.stringify(verdict));
			if (!verdict.passed) break;
		}
	} catch (error) {
		report.errors.push(error.message);
		await writeFile(resolve(output, 'results.json'), JSON.stringify(report, null, 2));
		throw error;
	} finally {
		if (sdk) {
			const logs = await docker('logs', server).catch(() => ({ stdout: '', stderr: '' }));
			await writeFile(resolve(output, 'sdk.log'), logs.stdout + logs.stderr);
			await docker('rm', '-f', server).catch(() => {});
		}
		await docker('rm', '-f', container).catch(() => {});
		if (sdk) await docker('network', 'rm', network).catch(() => {});
		console.log(`Evidence: ${output}`);
	}
	assert.ok(
		report.cases.length && !report.unstarted.length && report.cases.every((test) => test.passed),
		'n8n qualification failed'
	);
}

if (process.argv[1] && resolve(process.argv[1]) === SCRIPT) {
	if (process.argv[2] === 'serve') await serve();
	else if (['run', 'sdk'].includes(process.argv[2])) await run();
	else throw new Error('Usage: node frontend/tests/manual/n8n-workflow.mjs run [case ...] | sdk');
}
