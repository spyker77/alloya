import type { CodeLanguage } from '#lib/components/ui/code-block/index.js';

export interface McpIntegration {
	slug: string;
	name: string;
	i18nKey: string;
	envHint: string | null;
	configHint: string;
	configCode: string;
	configLanguage: CodeLanguage;
	verifyCommand: string | null;
	docsUrl: string;
}

export const MCP_API_KEY_ENV = 'ALLOYA_API_KEY="<ваш ключ>"';

export const CLAUDE_CALL_APPROVAL = `{
  "permissions": {
    "defaultMode": "default",
    "ask": [
      "mcp__alloya__make_call",
      "mcp__alloya__cancel_call"
    ]
  }
}`;

export const MCP_INTEGRATIONS: McpIntegration[] = [
	{
		slug: 'yandex-ai-studio',
		name: 'Yandex AI Studio',
		i18nKey: 'aistudio',
		envHint: null,
		configHint: 'Agent Atelier → MCP-серверы',
		configLanguage: 'yaml',
		configCode: `URL: https://alloya.ru/mcp
Транспорт: Streamable HTTP
Тип авторизации: Токен доступа
Заголовок: X-API-Key
Значение: <ваш ключ>`,
		verifyCommand: null,
		docsUrl: 'https://aistudio.yandex.ru/ru/docs/ai-studio/operations/mcp-servers/connect-external'
	},
	{
		slug: 'openclaw',
		name: 'OpenClaw',
		i18nKey: 'openclaw',
		envHint: '~/.openclaw/.env',
		configHint: '~/.openclaw/openclaw.json',
		configLanguage: 'json5',
		configCode: `{
  mcp: {
    servers: {
      alloya: {
        url: "https://alloya.ru/mcp",
        transport: "streamable-http",
        headers: { Authorization: "Bearer \${ALLOYA_API_KEY}" }
      }
    }
  }
}`,
		verifyCommand: 'openclaw mcp probe alloya',
		docsUrl: 'https://docs.openclaw.ai/cli/mcp'
	},
	{
		slug: 'hermes',
		name: 'Hermes Agent',
		i18nKey: 'hermes',
		envHint: '~/.hermes/.env',
		configHint: '~/.hermes/config.yaml',
		configLanguage: 'yaml',
		configCode: `mcp_servers:
  alloya:
    url: "https://alloya.ru/mcp"
    headers:
      Authorization: "Bearer \${ALLOYA_API_KEY}"`,
		verifyCommand: '/reload-mcp',
		docsUrl: 'https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp'
	},
	{
		slug: 'n8n',
		name: 'n8n',
		i18nKey: 'n8n',
		envHint: null,
		configHint: 'MCP Client',
		configLanguage: 'yaml',
		configCode: `Server Transport: HTTP Streamable
MCP Endpoint URL: https://alloya.ru/mcp
Authentication: Bearer Auth`,
		verifyCommand: null,
		docsUrl: 'https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-langchain.mcpClient'
	}
];

export function getIntegrationBySlug(slug: string): McpIntegration | undefined {
	return MCP_INTEGRATIONS.find((i) => i.slug === slug);
}

export interface McpClientConfig {
	id: string;
	label: string;
	hint: string;
	code: string;
	language: CodeLanguage;
	keySetup: { value: string; hint: string } | null;
}

export const MCP_CLIENT_CONFIGS: McpClientConfig[] = [
	{
		id: 'claude-code',
		label: 'Claude Code',
		hint: '.mcp.json',
		language: 'json',
		keySetup: { value: `export ${MCP_API_KEY_ENV}`, hint: 'Bash / zsh перед запуском Claude Code' },
		code: `{
  "mcpServers": {
    "alloya": {
      "type": "http",
      "url": "https://alloya.ru/mcp",
      "headers": { "Authorization": "Bearer \${ALLOYA_API_KEY}" }
    }
  }
}`
	},
	{
		id: 'vscode',
		label: 'VS Code',
		hint: '.vscode/mcp.json',
		language: 'json',
		keySetup: null,
		code: `{
  "inputs": [
    {
      "type": "promptString",
      "id": "alloya-api-key",
      "description": "API-ключ аллоя",
      "password": true
    }
  ],
  "servers": {
    "alloya": {
      "type": "http",
      "url": "https://alloya.ru/mcp",
      "headers": { "Authorization": "Bearer \${input:alloya-api-key}" }
    }
  }
}`
	},
	{
		id: 'gemini-cli',
		label: 'Gemini CLI',
		hint: 'Терминал',
		language: 'bash',
		keySetup: { value: `export ${MCP_API_KEY_ENV}`, hint: 'Bash / zsh перед запуском Gemini CLI' },
		code: "gemini mcp add --transport http --header 'Authorization: Bearer ${ALLOYA_API_KEY}' alloya https://alloya.ru/mcp"
	},
	{
		id: 'deepseek-harness',
		label: 'DeepSeek Harness',
		hint: 'cordis.yml',
		language: 'yaml',
		keySetup: { value: `export ${MCP_API_KEY_ENV}`, hint: 'Bash / zsh перед запуском DeepSeek Harness' },
		code: `- id: mcp-alloya
  name: '@deepseek-ai/dsh-mcp-client'
  config:
    serverName: alloya
    transport: streamable-http
    url: https://alloya.ru/mcp
    headers:
      Authorization: !!js '\`Bearer \${process.env.ALLOYA_API_KEY}\`'`
	}
];
