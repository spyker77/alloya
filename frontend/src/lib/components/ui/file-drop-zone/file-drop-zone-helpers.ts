export type FileRejectionReason = 'type' | 'size' | 'count';

export type FileValidationResult = { ok: true; files: File[] } | { ok: false; reason: FileRejectionReason };

export interface FileConstraints {
	/** Comma-separated MIME/extension list, e.g. ".pdf,.png" or "image/*". */
	accept: string;
	/** Max size per file, in bytes. */
	maxSize?: number;
	/** Max files per selection. */
	maxFiles?: number;
}

export function isAccepted(file: File, accept: string): boolean {
	const tokens = accept
		.split(',')
		.map((t) => t.trim().toLowerCase())
		.filter(Boolean);
	if (tokens.length === 0) return true;
	const name = file.name.toLowerCase();
	const type = file.type.toLowerCase();
	return tokens.some((token) => {
		if (token.startsWith('.')) return name.endsWith(token);
		if (token.endsWith('/*')) return type.startsWith(token.slice(0, -1));
		return type === token;
	});
}

export function validateFiles(files: File[], { accept, maxSize, maxFiles }: FileConstraints): FileValidationResult {
	if (files.some((f) => !isAccepted(f, accept))) return { ok: false, reason: 'type' };
	if (maxSize !== undefined && files.some((f) => f.size > maxSize)) return { ok: false, reason: 'size' };
	if (maxFiles !== undefined && files.length > maxFiles) return { ok: false, reason: 'count' };
	return { ok: true, files };
}
