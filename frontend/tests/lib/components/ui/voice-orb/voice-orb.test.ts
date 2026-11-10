import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import VoiceOrb from '#lib/components/ui/voice-orb/VoiceOrb.svelte';

const gpu = vi.hoisted(() => ({ contexts: 0, buffers: 0, programs: 0, frames: 0, unavailable: false }));
const reduced = vi.hoisted(() => ({ current: false }));
vi.mock('#lib/motion.js', () => ({ prefersReducedMotion: reduced }));
vi.mock('ogl', () => {
	return {
		Vec2: class {
			set() {}
		},
		Vec3: class {
			set() {}
		},
		Renderer: class {
			gl: { clearColor: () => void; isContextLost: () => boolean; getExtension: () => object };
			constructor({ canvas }: { canvas: HTMLCanvasElement }) {
				if (gpu.unavailable || gpu.contexts >= 2) throw new Error('No available WebGL context');
				gpu.contexts++;
				let lost = false;
				canvas.addEventListener('webglcontextlost', () => {
					if (!lost) gpu.contexts--;
					lost = true;
				});
				this.gl = {
					clearColor: () => {},
					isContextLost: () => lost,
					getExtension: () => ({
						loseContext: () => canvas.dispatchEvent(new Event('webglcontextlost'))
					})
				};
			}
			setSize() {}
			render() {
				if (this.gl.isContextLost()) throw new Error('Rendered after context loss');
				gpu.frames++;
			}
		},
		Triangle: class {
			constructor() {
				gpu.buffers++;
			}
			remove() {
				gpu.buffers--;
			}
		},
		Program: class {
			uniforms: Record<string, { value: unknown }>;
			constructor(_gl: unknown, { uniforms }: { uniforms: Record<string, { value: unknown }> }) {
				this.uniforms = uniforms;
				gpu.programs++;
			}
			remove() {
				gpu.programs--;
			}
		},
		Mesh: class {}
	};
});

const mounted = new Set<ReturnType<typeof mount>>();
const frames = new Map<number, FrameRequestCallback>();
let frameId = 0;

async function renderOrb() {
	const target = document.createElement('div');
	document.body.appendChild(target);
	const component = mount(VoiceOrb, { target });
	mounted.add(component);
	flushSync();
	await vi.dynamicImportSettled();
	flushSync();
	return { target, component };
}

beforeEach(() => {
	Object.assign(gpu, { contexts: 0, buffers: 0, programs: 0, frames: 0, unavailable: false });
	reduced.current = false;
	vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
	for (const observer of ['ResizeObserver', 'IntersectionObserver']) {
		vi.stubGlobal(
			observer,
			class {
				observe() {}
				disconnect() {}
			}
		);
	}
	vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => {
		frames.set(++frameId, callback);
		return frameId;
	});
	vi.stubGlobal('cancelAnimationFrame', (id: number) => frames.delete(id));
});

afterEach(async () => {
	for (const component of mounted) await unmount(component);
	mounted.clear();
	frames.clear();
	document.body.replaceChildren();
	vi.unstubAllGlobals();
});

it('keeps a sibling orb alive across repeated navigation without exhausting GPU resources', async () => {
	const sibling = await renderOrb();
	for (let visit = 0; visit < 24; visit++) {
		const { target, component } = await renderOrb();
		expect(target.querySelector('canvas'), `visit ${visit}`).not.toBeNull();
		await unmount(component);
		mounted.delete(component);
		target.remove();
		expect(gpu.contexts).toBe(1);
		expect(gpu.buffers).toBe(1);
		expect(gpu.programs).toBe(1);
		expect(frames.size).toBe(1);
	}
	expect(sibling.target.querySelector('canvas')).not.toBeNull();
});

it('replaces a lost context with the brand fallback and stops rendering until a fresh mount', async () => {
	const { target, component } = await renderOrb();
	target.querySelector('canvas')!.dispatchEvent(new Event('webglcontextlost'));
	flushSync();
	expect(target.querySelector('canvas')).toBeNull();
	expect(target.querySelector('.bg-gradient-to-br')).not.toBeNull();
	expect(gpu.contexts + gpu.buffers + gpu.programs).toBe(0);
	document.dispatchEvent(new Event('visibilitychange'));
	expect(frames.size).toBe(0);
	await unmount(component);
	mounted.delete(component);
	const next = await renderOrb();
	expect(next.target.querySelector('canvas')).not.toBeNull();
	expect(gpu.contexts).toBe(1);
});

it('shows the fallback when graphics are unavailable and draws a static orb with reduced motion', async () => {
	gpu.unavailable = true;
	const unavailable = await renderOrb();
	expect(unavailable.target.querySelector('canvas')).toBeNull();
	expect(unavailable.target.querySelector('.bg-gradient-to-br')).not.toBeNull();
	expect(frames.size).toBe(0);
	gpu.unavailable = false;
	reduced.current = true;
	const still = await renderOrb();
	expect(still.target.querySelector('canvas')).not.toBeNull();
	expect(gpu.frames).toBeGreaterThan(0);
	expect(frames.size).toBe(0);
});
