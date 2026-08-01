export function toggleBuiltinTool(toolId: string, enabledTools: string[]): string[] {
	if (enabledTools.includes(toolId)) {
		return enabledTools.filter((t) => t !== toolId);
	}
	return [...enabledTools, toolId];
}
