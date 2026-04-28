/**
 * Returns `true` when the browser is running on macOS / iOS.
 * Uses the modern `navigator.userAgentData` API with a fallback to
 * `navigator.platform` for older browsers.  SSR-safe: returns `false`
 * on the server where `navigator` is undefined.
 */
export function isMac(): boolean {
	if (typeof navigator === 'undefined') return false;
	// Modern Chromium API (Chrome 93+, Edge 93+, Opera 79+)
	if ('userAgentData' in navigator) {
		return (navigator as Navigator & { userAgentData: { platform: string } }).userAgentData.platform === 'macOS';
	}
	return /Mac|iPhone|iPad|iPod/.test(navigator.platform);
}

/**
 * Trigger a browser download for an in-memory Blob.
 * Creates and clicks a temporary anchor element, then revokes the object URL.
 */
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
