export type RecordingState = 'player' | 'disabled' | 'missing';

export function recordingState(
	recordingDuration: number | null | undefined,
	recordingEnabled: boolean
): RecordingState {
	if (typeof recordingDuration === 'number') return 'player';
	return recordingEnabled ? 'missing' : 'disabled';
}
