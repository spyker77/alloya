export const toolsJsonExample = `[
  {
    "type": "function",
    "function": {
      "name": "get_weather",
      "description": "Get weather for a city",
      "parameters": {
        "type": "object",
        "properties": {
          "city": { "type": "string" }
        },
        "required": ["city"]
      }
    },
    "server": {
      "url": "https://api.example.com/weather"
    }
  }
]`;

export function toggleBuiltinTool(toolId: string, enabledTools: string[]): string[] {
	if (enabledTools.includes(toolId)) {
		return enabledTools.filter((t) => t !== toolId);
	}
	return [...enabledTools, toolId];
}

export function validateToolsJson(
	toolsJson: string,
	errorMessages: { mustBeArray: string; invalid: string }
): { valid: boolean; error: string } {
	if (!toolsJson.trim()) {
		return { valid: true, error: '' };
	}
	try {
		const parsed = JSON.parse(toolsJson);
		if (!Array.isArray(parsed)) {
			return { valid: false, error: errorMessages.mustBeArray };
		}
		return { valid: true, error: '' };
	} catch {
		return { valid: false, error: errorMessages.invalid };
	}
}

export function formatFileSize(bytes: number): string {
	if (bytes < 1024) return `${bytes} B`;
	if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
	if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
	return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}
