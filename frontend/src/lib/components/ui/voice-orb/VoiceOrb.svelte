<script lang="ts">
	import type { Renderer, Vec3 } from 'ogl';
	import { cn } from '#lib/utils/index.js';
	import { prefersReducedMotion } from '#lib/motion.js';

	interface Props {
		class?: string;
		amplitude?: number;
		scale?: number;
		reactive?: boolean;
	}

	let { class: className, amplitude = 0, scale = 1, reactive = false }: Props = $props();

	let canvas: HTMLCanvasElement | undefined = $state();
	let wrapper: HTMLDivElement | undefined = $state();
	let webglOk = $state(true);

	const ORB_FRAME_MS = 1000 / 60;
	const ORB_MAX_DPR = 1;

	const VERT = /* glsl */ `
		attribute vec2 position;
		attribute vec2 uv;
		varying vec2 vUv;
		void main() {
			vUv = uv;
			gl_Position = vec4(position, 0.0, 1.0);
		}
	`;

	const FRAG = /* glsl */ `
		precision highp float;

		uniform float uTime;
		uniform vec2  uResolution;
		uniform vec3  uPrimary;
		uniform vec3  uAccent;
		uniform float uAmplitude;
		uniform float uReduced;
		uniform float uScale;

		varying vec2 vUv;

		vec3 permute(vec3 x){return mod(((x*34.0)+1.0)*x,289.0);}
		float snoise(vec2 v){
			const vec4 C = vec4(0.211324865405187, 0.366025403784439,
			                   -0.577350269189626, 0.024390243902439);
			vec2 i  = floor(v + dot(v, C.yy));
			vec2 x0 = v -   i + dot(i, C.xx);
			vec2 i1 = (x0.x > x0.y) ? vec2(1.0, 0.0) : vec2(0.0, 1.0);
			vec4 x12 = x0.xyxy + C.xxzz;
			x12.xy -= i1;
			i = mod(i, 289.0);
			vec3 p = permute(permute(i.y + vec3(0.0, i1.y, 1.0))
			                + i.x + vec3(0.0, i1.x, 1.0));
			vec3 m = max(0.5 - vec3(dot(x0,x0), dot(x12.xy,x12.xy),
			                        dot(x12.zw,x12.zw)), 0.0);
			m = m*m; m = m*m;
			vec3 x = 2.0 * fract(p * C.www) - 1.0;
			vec3 h = abs(x) - 0.5;
			vec3 ox = floor(x + 0.5);
			vec3 a0 = x - ox;
			m *= 1.79284291400159 - 0.85373472095314 * (a0*a0 + h*h);
			vec3 g;
			g.x  = a0.x  * x0.x  + h.x  * x0.y;
			g.yz = a0.yz * x12.xz + h.yz * x12.yw;
			return 130.0 * dot(m, g);
		}

		float fbm(vec2 p) {
			float v = 0.0;
			float a = 0.5;
			for (int i = 0; i < 4; i++) {
				v += a * snoise(p);
				p *= 2.0;
				a *= 0.5;
			}
			return v;
		}

		void main() {
			vec2 uv = vUv * 2.0 - 1.0;
			float aspect = uResolution.x / uResolution.y;
			uv.x *= aspect;
			uv /= uScale;  // <1 shrinks the orb, leaving margin so the aura fades before the canvas edge

			float t = mix(uTime, 0.0, uReduced);

			vec2 warp = vec2(
				fbm(uv * 1.1 + t * 0.14),
				fbm(uv * 1.1 + t * 0.14 + 5.7)
			);
			vec2 q = uv + warp * 0.55;

			float n = fbm(q * 1.0 + t * 0.10);

			float r = length(uv);
			float blobR = 1.05
			            + 0.03 * sin(t * 1.4)
			            + uAmplitude * 0.32
			            + n * 0.10;
			float blob = smoothstep(blobR, blobR - 0.55, r);

			float mixT = smoothstep(-0.5, 0.5, n) * 0.65;
			vec3 col = mix(uPrimary, uAccent, mixT);
			col = mix(col, vec3(1.0), 0.18);

			float aura = smoothstep(blobR + 0.5, blobR + 0.02, r);
			vec3 auraCol = mix(uPrimary, uAccent, 0.35) * 0.65;
			auraCol = mix(auraCol, vec3(1.0), 0.10);

			vec3 finalCol = col * blob + auraCol * aura * (1.0 - blob);
			float alpha = clamp(blob * 0.55 + aura * 0.3, 0.0, 1.0);

			gl_FragColor = vec4(finalCol, alpha);
		}
	`;

	function cssColorToRgb(cssColor: string): [number, number, number] {
		const c = document.createElement('canvas');
		c.width = 1;
		c.height = 1;
		const ctx = c.getContext('2d');
		if (!ctx) return [0.5, 0.5, 0.5];
		ctx.fillStyle = cssColor;
		ctx.fillRect(0, 0, 1, 1);
		const d = ctx.getImageData(0, 0, 1, 1).data;
		return [d[0] / 255, d[1] / 255, d[2] / 255];
	}

	function readBrandColors() {
		const probe = document.createElement('div');
		probe.style.position = 'absolute';
		probe.style.visibility = 'hidden';
		document.body.appendChild(probe);
		probe.style.color = 'var(--color-primary)';
		const primary = cssColorToRgb(getComputedStyle(probe).color);
		probe.style.color = 'var(--color-accent)';
		const accent = cssColorToRgb(getComputedStyle(probe).color);
		document.body.removeChild(probe);
		return { primary, accent };
	}

	$effect(() => {
		if (!canvas || !wrapper) return;
		const surface = canvas;
		const onContextLost = () => (webglOk = false);
		surface.addEventListener('webglcontextlost', onContextLost);
		let cleanup: (() => void) | undefined;
		let disposed = false;
		void import('ogl')
			.then((ogl) => {
				if (disposed || !canvas || !wrapper) return;
				cleanup = startWebGL(ogl);
			})
			.catch(() => {
				if (!disposed) webglOk = false;
			});
		return () => {
			disposed = true;
			surface.removeEventListener('webglcontextlost', onContextLost);
			cleanup?.();
		};
	});

	function startWebGL(ogl: typeof import('ogl')): (() => void) | undefined {
		const { Renderer, Program, Mesh, Triangle, Vec2, Vec3 } = ogl;
		if (!canvas || !wrapper) return;
		const reduceMotion = prefersReducedMotion.current;

		let renderer: Renderer;
		try {
			renderer = new Renderer({
				canvas,
				dpr: Math.min(window.devicePixelRatio || 1, ORB_MAX_DPR),
				alpha: true,
				antialias: false
			});
		} catch {
			webglOk = false;
			return;
		}

		const gl = renderer.gl;
		gl.clearColor(0, 0, 0, 0);

		let colors = readBrandColors();

		const geometry = new Triangle(gl);
		const program = new Program(gl, {
			vertex: VERT,
			fragment: FRAG,
			uniforms: {
				uTime: { value: 0 },
				uResolution: { value: new Vec2() },
				uPrimary: { value: new Vec3(colors.primary[0], colors.primary[1], colors.primary[2]) },
				uAccent: { value: new Vec3(colors.accent[0], colors.accent[1], colors.accent[2]) },
				uAmplitude: { value: 0 },
				uReduced: { value: reduceMotion ? 1 : 0 },
				uScale: { value: scale }
			},
			transparent: true
		});

		const mesh = new Mesh(gl, { geometry, program });

		let raf = 0;
		const start = performance.now();
		let amp = 0;
		let inView = true;
		let tabVisible = !document.hidden;
		let lastDraw = 0;

		const draw = (now: number) => {
			const t = (now - start) / 1000;
			const baseline = reduceMotion ? 0 : 0.1 + 0.1 * Math.sin(t * 2.5);
			const gate = reduceMotion ? 0 : Math.max(0, Math.sin(t * 0.9) * Math.sin(t * 1.3) * 2.0);
			const syllables = (Math.sin(t * 4.5) * 0.5 + 0.5) * (Math.sin(t * 7.0) * 0.5 + 0.5);
			const speech = reactive ? baseline : baseline + gate * (0.3 + 0.4 * syllables);
			const driven = reduceMotion ? 0 : amplitude;
			amp += (Math.max(speech, driven) - amp) * 0.35;
			program.uniforms.uTime.value = t;
			program.uniforms.uAmplitude.value = amp;
			renderer.render({ scene: mesh });
		};

		const resize = () => {
			if (!wrapper) return;
			const { width, height } = wrapper.getBoundingClientRect();
			renderer.setSize(width, height);
			program.uniforms.uResolution.value.set(width, height);
			if (reduceMotion) draw(performance.now());
		};
		resize();

		const ro = new ResizeObserver(resize);
		ro.observe(wrapper);

		const themeObserver = new MutationObserver(() => {
			colors = readBrandColors();
			const p = program.uniforms.uPrimary.value as Vec3;
			const a = program.uniforms.uAccent.value as Vec3;
			p.set(colors.primary[0], colors.primary[1], colors.primary[2]);
			a.set(colors.accent[0], colors.accent[1], colors.accent[2]);
			if (reduceMotion) draw(performance.now());
		});
		themeObserver.observe(document.documentElement, {
			attributes: true,
			attributeFilter: ['class']
		});

		const loop = (now: number) => {
			raf = requestAnimationFrame(loop);
			if (now - lastDraw < ORB_FRAME_MS) return;
			lastDraw = now;
			draw(now);
		};

		const start_ = () => {
			if (!tabVisible || !inView) return;
			if (reduceMotion) {
				draw(performance.now());
				return;
			}
			if (!raf) raf = requestAnimationFrame(loop);
		};
		const stop_ = () => {
			if (raf) {
				cancelAnimationFrame(raf);
				raf = 0;
			}
		};

		start_();

		const onVis = () => {
			tabVisible = !document.hidden;
			if (tabVisible) start_();
			else stop_();
		};
		document.addEventListener('visibilitychange', onVis);

		const io = new IntersectionObserver(
			([entry]) => {
				inView = entry.isIntersecting;
				if (inView) start_();
				else stop_();
			},
			{ rootMargin: '100px' }
		);
		io.observe(wrapper);

		return () => {
			stop_();
			document.removeEventListener('visibilitychange', onVis);
			io.disconnect();
			ro.disconnect();
			themeObserver.disconnect();
			geometry.remove();
			program.remove();
			if (!gl.isContextLost()) gl.getExtension('WEBGL_lose_context')?.loseContext();
		};
	}
</script>

<div
	bind:this={wrapper}
	class={cn('pointer-events-none relative', className)}
	data-orb-mode={reactive ? 'reactive' : 'ambient'}
	aria-hidden="true"
>
	{#if webglOk}
		<canvas bind:this={canvas} class="block h-full w-full"></canvas>
	{:else}
		<div
			class="from-primary/40 via-accent/30 to-primary/20 absolute inset-1/4 rounded-full bg-gradient-to-br blur-3xl"
		></div>
	{/if}
</div>
