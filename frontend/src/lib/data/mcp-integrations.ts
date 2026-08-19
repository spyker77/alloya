export interface McpIntegration {
	slug: string;
	name: string;
	i18nKey: string;
	configHint: string;
	configCode: string;
	docsLabel: string;
	docsUrl: string;
}

export const MCP_INTEGRATIONS: McpIntegration[] = [
	{
		slug: 'openclaw',
		name: 'OpenClaw',
		i18nKey: 'openclaw',
		configHint: '~/.openclaw/openclaw.json',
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
		docsLabel: 'OpenClaw MCP',
		docsUrl: 'https://docs.openclaw.ai/cli/mcp'
	},
	{
		slug: 'hermes',
		name: 'Hermes Agent',
		i18nKey: 'hermes',
		configHint: '~/.hermes/config.yaml',
		configCode: `mcp_servers:
  alloya:
    url: "https://alloya.ru/mcp"
    headers:
      Authorization: "Bearer <ваш ключ>"`,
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
}

// Generic MCP clients shown as config tabs on the landing page (the named integrations above get their own page).
export const MCP_CLIENT_CONFIGS: McpClientConfig[] = [
	{
		id: 'claude-desktop',
		label: 'Claude Desktop',
		hint: 'claude_desktop_config.json',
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
		code: 'gemini mcp add --transport http --header "Authorization: Bearer <ваш ключ>" alloya https://alloya.ru/mcp'
	},
	{
		id: 'deepseek-harness',
		label: 'DeepSeek Harness',
		hint: 'cordis.yml',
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
