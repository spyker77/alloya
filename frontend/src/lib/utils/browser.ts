export function isMac(): boolean {
	if (typeof navigator === 'undefined') return false;
	if ('userAgentData' in navigator) {
		return (navigator as Navigator & { userAgentData: { platform: string } }).userAgentData.platform === 'macOS';
	}
	return /Mac|iPhone|iPad|iPod/.test(navigator.platform);
}

export function activateOnKey(activate: () => void): (event: KeyboardEvent) => void {
	return (event: KeyboardEvent) => {
		if (event.key !== 'Enter' && event.key !== ' ') return;
		event.preventDefault();
		activate();
	};
}

export async function copyText(text: string): Promise<boolean> {
	try {
		await navigator.clipboard.writeText(text);
		return true;
	} catch {
		return false;
	}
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
