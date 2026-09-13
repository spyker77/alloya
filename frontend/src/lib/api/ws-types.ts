export interface Citation {
	filename: string;
	file_id: string;
}

export interface PlaygroundMessage {
	type: string;
	speaker?: 'user' | 'assistant';
	role?: 'user' | 'assistant';
	assistant?: string;
	text?: string;
	interrupted?: boolean;
	content?: string;
	audio?: string;
	injected?: boolean;
	replaces_open_turn?: boolean;
	sequence?: number;
	message?: string;
	name?: string;
	reason?: string;
	session_id?: string;
	speaking?: boolean;
	done?: boolean;
	filename?: string;
	file_id?: string;
	item_id?: string | null;
}
