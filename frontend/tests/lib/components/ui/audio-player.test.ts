import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import AudioPlayer from '#lib/components/ui/audio-player/audio-player.svelte';
import * as api from '#lib/api/generated/index.js';
import * as m from '#lib/i18n/messages-dashboard.js';
import { AudioPlayerFake } from './audio-player-fake';

vi.mock('wavesurfer.js', async () => ({ default: (await import('./audio-player-fake')).AudioPlayerFake }));
vi.mock('#lib/api/generated/index.js', async (original) => ({
	...(await original<typeof api>()),
	getCallRecording: vi.fn()
}));
let component: ReturnType<typeof AudioPlayer> | undefined;
let target: HTMLDivElement;
let callId: ReturnType<typeof writable<string>>;
async function show() {
	callId = writable('first');
	const current = fromStore(callId);
	component = mount(AudioPlayer, {
		target,
		props: {
			get callId() {
				return current.current;
			},
			peaks: [0.1, 0.5],
			recordingDuration: 65
		},
		intro: false
	});
	flushSync();
	await vi.waitFor(() => expect(AudioPlayerFake.instances).toHaveLength(1));
	return AudioPlayerFake.instances[0];
}
function ready(player: AudioPlayerFake) {
	player.emit('ready');
	flushSync();
}
beforeEach(() => {
	AudioPlayerFake.instances = [];
	target = document.createElement('div');
	document.body.append(target);
	vi.mocked(api.getCallRecording).mockResolvedValue({ url: 'https://media.example/first.mp3' });
});
afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	document.body.replaceChildren();
});

it('shows errors emitted after peaks are ready and retries with a fresh recording URL', async () => {
	const first = await show();
	ready(first);
	first.emit('error');
	flushSync();
	expect(target.querySelector('[role="alert"]')?.textContent).toContain(m.audioplayer_loaderror());
	vi.mocked(api.getCallRecording).mockResolvedValue({ url: 'https://media.example/fresh.mp3' });
	[...target.querySelectorAll('button')]
		.find((button) => button.textContent?.trim() === m.audioplayer_retry())!
		.click();
	await vi.waitFor(() => expect(AudioPlayerFake.instances).toHaveLength(2));
	const second = AudioPlayerFake.instances[1];
	ready(second);
	expect(second.options.url).toBe('https://media.example/fresh.mp3');
	expect(second.options.media).toBeUndefined();
	expect(first.destroy).toHaveBeenCalled();
	expect(second.playPause).not.toHaveBeenCalled();
	expect(target.querySelector('[role="alert"]')).toBeNull();
});

it('handles play promise rejection through button, keyboard and exported controls', async () => {
	for (const control of ['button', 'keyboard', 'exported']) {
		const player = await show();
		ready(player);
		player.playPause.mockRejectedValueOnce(
			new DOMException('The element has no supported sources', 'NotSupportedError')
		);
		if (control === 'button')
			target.querySelector<HTMLButtonElement>(`[aria-label="${m.audioplayer_play()}"]`)!.click();
		else if (control === 'keyboard')
			target
				.querySelector('[role="application"]')!
				.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true }));
		else await component!.playPause();
		await vi.waitFor(() =>
			expect(target.querySelector('[role="alert"]')?.textContent).toContain(m.audioplayer_loaderror())
		);
		expect(target.textContent).not.toContain('NotSupportedError');
		expect(player.destroy).toHaveBeenCalled();
		await unmount(component!);
		component = undefined;
		AudioPlayerFake.instances = [];
	}
});

it('keeps normal playback and seeking functional without autoplay', async () => {
	const player = await show();
	ready(player);
	expect(player.playPause).not.toHaveBeenCalled();
	component!.seekTo(22);
	flushSync();
	expect(target.textContent).toContain('0:22');
	await component!.playPause();
	flushSync();
	expect(target.querySelector(`[aria-label="${m.audioplayer_pause()}"]`)).not.toBeNull();
	await component!.playPause();
	flushSync();
	expect(target.querySelector(`[aria-label="${m.audioplayer_play()}"]`)).not.toBeNull();
});

it('tracks media time and the final pause position without animation frames', async () => {
	const player = await show();
	ready(player);
	player.position = 31;
	player.emit('timeupdate', 31);
	flushSync();
	expect(target.textContent).toContain('0:31');
	player.position = 32;
	player.emit('pause');
	flushSync();
	expect(target.textContent).toContain('0:32');
});

it('does not let an old play rejection poison a replacement call', async () => {
	const first = await show();
	ready(first);
	let reject!: (reason: Error) => void;
	first.playPause.mockReturnValueOnce(
		new Promise<void>((_resolve, fail) => {
			reject = fail;
		})
	);
	const pending = component!.playPause();
	callId.set('second');
	flushSync();
	await vi.waitFor(() => expect(AudioPlayerFake.instances).toHaveLength(2));
	const second = AudioPlayerFake.instances[1];
	ready(second);
	reject(new Error('late failure'));
	await pending;
	flushSync();
	expect(first.destroy).toHaveBeenCalled();
	expect(target.querySelector('[role="alert"]')).toBeNull();
	expect(target.textContent).toContain('0:00');
});

it('does not construct a player after unmount while the recording URL is loading', async () => {
	let resolve!: (value: { url: string }) => void;
	vi.mocked(api.getCallRecording).mockReturnValueOnce(
		new Promise((done) => {
			resolve = done;
		})
	);
	component = mount(AudioPlayer, {
		target,
		props: { callId: 'pending', peaks: [0.2], recordingDuration: 65 },
		intro: false
	});
	await vi.waitFor(() => expect(api.getCallRecording).toHaveBeenCalled());
	await unmount(component);
	component = undefined;
	resolve({ url: 'https://media.example/late.mp3' });
	await new Promise((done) => setTimeout(done, 0));
	expect(AudioPlayerFake.instances).toEqual([]);
});
