export function isMac(): boolean {
	if (typeof navigator === 'undefined') return false;
	// Modern Chromium API (Chrome 93+, Edge 93+, Opera 79+)
	if ('userAgentData' in navigator) {
		return (navigator as Navigator & { userAgentData: { platform: string } }).userAgentData.platform === 'macOS';
	}
	return /Mac|iPhone|iPad|iPod/.test(navigator.platform);
}

export function downloadBlob(blob: Blob, filename: string): void {
	const url = URL.createObjectURL(blob);
	const link = document.createElement('a');
	link.href = url;
	link.download = filename;
	document.body.appendChild(link);
	link.click();
	document.body.removeChild(link);
	URL.revokeObjectURL(url);
}

export function downloadJson(filename: string, data: unknown): void {
	downloadBlob(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }), filename);
}
