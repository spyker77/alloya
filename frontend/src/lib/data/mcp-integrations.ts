import type { CodeLanguage } from '$lib/components/ui/code-block';

export interface McpIntegration {
	slug: string;
	name: string;
	i18nKey: string;
	envHint: string | null;
	configHint: string;
	configCode: string;
	configLanguage: CodeLanguage;
	verifyCommand: string | null;
	docsLabel: string;
	docsUrl: string;
}

export const MCP_API_KEY_ENV = 'ALLOYA_API_KEY="<ваш ключ>"';

export const MCP_INTEGRATIONS: McpIntegration[] = [
	{
		slug: 'yandex-ai-studio',
		name: 'Yandex AI Studio',
		i18nKey: 'aistudio',
		envHint: null,
		configHint: 'MCP Hub → Внешний MCP-сервер',
		configLanguage: 'yaml',
		configCode: `URL: https://alloya.ru/mcp
Транспорт: Streamable HTTP
Тип авторизации: Токен доступа
Заголовок: X-API-Key
Значение: <ваш ключ>`,
		verifyCommand: null,
		docsLabel: 'внешний MCP-сервер в Yandex AI Studio',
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
		docsLabel: 'OpenClaw MCP',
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
		docsLabel: 'Hermes Agent MCP',
		docsUrl: 'https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp'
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
}

export const MCP_CLIENT_CONFIGS: McpClientConfig[] = [
	{
		id: 'claude-desktop',
		label: 'Claude Desktop',
		hint: 'claude_desktop_config.json',
		language: 'json',
		code: `{
  "mcpServers": {
    "alloya": {
      "url": "https://alloya.ru/mcp",
      "headers": { "Authorization": "Bearer <ваш ключ>" }
    }
  }
}`
	},
	{
		id: 'vscode',
		label: 'VS Code',
		hint: '.vscode/mcp.json',
		language: 'json',
		code: `{
  "servers": {
    "alloya": {
      "type": "http",
      "url": "https://alloya.ru/mcp",
      "headers": { "Authorization": "Bearer <ваш ключ>" }
    }
  }
}`
	},
	{
		id: 'gemini-cli',
		label: 'Gemini CLI',
		hint: 'Терминал',
		language: 'bash',
		code: 'gemini mcp add --transport http --header "Authorization: Bearer <ваш ключ>" alloya https://alloya.ru/mcp'
	},
	{
		id: 'deepseek-harness',
		label: 'DeepSeek Harness',
		hint: 'cordis.yml',
		language: 'yaml',
		code: `- id: mcp-alloya
  name: '@deepseek-ai/dsh-mcp-client'
  config:
    serverName: alloya
    transport: streamable-http
    url: https://alloya.ru/mcp
    headers:
      Authorization: 'Bearer <ваш ключ>'`
	}
];
