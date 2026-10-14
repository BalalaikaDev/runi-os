/*
 * Runi avatar — VRM character (three.js + @pixiv/three-vrm, vendored).
 * Same API as the orb (avatar.js): window.RuniAvatar.mount(canvas) / .setState(name) / .unmount().
 * The orb renders while the model loads and stays as the fallback if WebGL or the load fails.
 * States: idle · listening (Shell.micAnalyser) · thinking · speaking (mouth ← Shell.voiceAnalyser).
 * Model: modules/vendor/models/runi.vrm (VRoid sample "Sendagaya Shino", CC0 — see LICENSE.txt).
 */
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { VRMLoaderPlugin, VRMUtils } from '/modules/vendor/three/three-vrm.module.min.js';

const MODEL_URL = '/modules/vendor/models/runi.vrm';
const RM = matchMedia('(prefers-reduced-motion: reduce)').matches;
const RIM = { idle: 0x18e0ff, listening: 0x18e0ff, thinking: 0xc6ff2e, speaking: 0xff2e97 };
const Orb = window.RuniAvatar;              // avatar.js, loaded first by manifest.js

let vrmPromise = null;                      // cached across module re-mounts
let vrm = null, renderer = null, scene, camera, rim, lookTarget, clock, raf = null;
let cv = null, state = 'idle', mountId = 0, onResize = null;
let mouth = 0, blinkT = 2 + Math.random() * 3, blinkV = 0, sign = 1, headY = 1.3;

function loadVRM() {
    if (!vrmPromise) {
        const loader = new GLTFLoader();
        loader.register(p => new VRMLoaderPlugin(p));
        vrmPromise = loader.loadAsync(MODEL_URL).then(gltf => {
            const v = gltf.userData.vrm;
            VRMUtils.removeUnnecessaryVertices(gltf.scene);
            VRMUtils.combineSkeletons(gltf.scene);
            VRMUtils.rotateVRM0(v);             // VRM0 faces -Z; turn her toward the camera
            v.scene.traverse(o => { o.frustumCulled = false; });
            return v;
        });
        vrmPromise.catch(() => { vrmPromise = null; });   // allow a retry on next mount
    }
    return vrmPromise;
}

function level(an) {                        // 0..1 loudness from an AnalyserNode (voice band)
    if (!an) return 0;
    const d = new Uint8Array(an.frequencyBinCount);
    an.getByteFrequencyData(d);
    let s = 0; const n = Math.min(48, d.length);
    for (let i = 2; i < n; i++) s += d[i];
    return Math.min(1, s / (n - 2) / 140);
}

function bone(name) { return vrm.humanoid.getNormalizedBoneNode(name); }

function frame() {
    raf = requestAnimationFrame(frame);
    const dt = Math.min(clock.getDelta(), 0.1), t = clock.elapsedTime;
    const em = vrm.expressionManager, m = RM ? 0.3 : 1;

    // mouth: voice amplitude while speaking, smoothed so it doesn't flicker
    const target = state === 'speaking' ? level(window.Shell?.voiceAnalyser) : 0;
    mouth += (target - mouth) * Math.min(1, dt * 18);
    const mic = state === 'listening' ? level(window.Shell?.micAnalyser) : 0;

    // blink every few seconds (a quick close/open)
    blinkT -= dt;
    if (blinkT <= 0) { blinkV = 1; blinkT = 2.5 + Math.random() * 4; }
    blinkV = Math.max(0, blinkV - dt * 7);
    const blink = blinkV > 0 ? Math.sin(blinkV * Math.PI) : 0;

    if (em) {
        em.setValue('aa', mouth * 0.9);
        em.setValue('oh', mouth * 0.3 * (0.5 + 0.5 * Math.sin(t * 9)));
        em.setValue('blink', state === 'thinking' ? Math.max(blink, 0.15) : blink);
        em.setValue('happy', state === 'idle' ? 0.25 : state === 'speaking' ? 0.15 : 0);
        em.setValue('relaxed', state === 'thinking' ? 0.35 : 0);
        em.setValue('surprised', state === 'listening' ? 0.12 + mic * 0.3 : 0);
    }

    // body: breathing, idle sway, per-state head pose
    const head = bone('head'), neck = bone('neck'), chest = bone('chest') || bone('spine');
    if (chest) chest.rotation.x = Math.sin(t * 1.4) * 0.015 * m;
    let hx = Math.sin(t * 0.7) * 0.03 * m, hy = Math.sin(t * 0.45) * 0.06 * m, hz = Math.sin(t * 0.55) * 0.03 * m;
    if (state === 'thinking')  { hx -= 0.12; hz += 0.12 * sign; }                // chin up, head tilt
    if (state === 'listening') { hz -= 0.1 * sign; hx += 0.05 + mic * 0.15; }   // lean in, nod to your voice
    if (state === 'speaking')  { hx += mouth * 0.08 * m; hy += Math.sin(t * 2.2) * 0.03 * m; }
    if (head) { head.rotation.x += (hx - head.rotation.x) * dt * 4; head.rotation.y += (hy - head.rotation.y) * dt * 4; head.rotation.z += (hz - head.rotation.z) * dt * 4; }
    if (neck) neck.rotation.y = head ? head.rotation.y * 0.4 : 0;

    // eyes: at the viewer, up-and-away while thinking
    const look = state === 'thinking' ? [0.35 * sign, headY + 0.4] : [Math.sin(t * 0.3) * 0.05, headY];
    lookTarget.position.x += (look[0] - lookTarget.position.x) * dt * 3;
    lookTarget.position.y += (look[1] - lookTarget.position.y) * dt * 3;

    rim.color.lerp(new THREE.Color(RIM[state] || RIM.idle), Math.min(1, dt * 4));
    vrm.update(dt);                          // expressions, look-at, spring-bone hair physics
    renderer.render(scene, camera);
}

function size() {
    if (!renderer || !cv) return;
    const w = Math.max(1, cv.clientWidth), h = Math.max(1, cv.clientHeight);
    renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
    renderer.setSize(w, h, false);
    camera.aspect = w / h; camera.updateProjectionMatrix();
}

function start(v, orbCanvas) {
    vrm = v;
    // A canvas that already has a 2D context can't host WebGL — swap in a fresh one.
    cv = orbCanvas.cloneNode(false);
    orbCanvas.replaceWith(cv);
    Orb.unmount();

    renderer = new THREE.WebGLRenderer({ canvas: cv, alpha: true, antialias: true });
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    scene = new THREE.Scene();
    scene.add(new THREE.HemisphereLight(0xffffff, 0x334455, 0.9));
    const key = new THREE.DirectionalLight(0xffffff, 1.1); key.position.set(0.5, 1.5, 2); scene.add(key);
    rim = new THREE.DirectionalLight(RIM.idle, 2.2); rim.position.set(-1, 1.6, -1.5); scene.add(rim);
    scene.add(vrm.scene);

    // Arms down out of the T-pose. Normalized-bone axes are mirrored on VRM0 models.
    sign = vrm.meta?.metaVersion === '0' ? -1 : 1;
    bone('leftUpperArm') && (bone('leftUpperArm').rotation.z = -1.2 * sign);
    bone('rightUpperArm') && (bone('rightUpperArm').rotation.z = 1.2 * sign);

    // Head-and-shoulders portrait framed on her head bone
    vrm.update(0);
    const hp = new THREE.Vector3(); bone('head').getWorldPosition(hp);
    camera = new THREE.PerspectiveCamera(24, 1, 0.05, 20);
    camera.position.set(0, hp.y + 0.05, 1.05);
    camera.lookAt(0, hp.y - 0.01, 0);

    headY = hp.y;
    lookTarget = new THREE.Object3D(); lookTarget.position.set(0, headY, 1.05);   // where her eyes point
    scene.add(lookTarget);
    if (vrm.lookAt) vrm.lookAt.target = lookTarget;

    clock = new THREE.Clock();
    onResize = size; window.addEventListener('resize', onResize); size();
    raf = requestAnimationFrame(frame);
}

function stop() {
    if (raf) cancelAnimationFrame(raf); raf = null;
    if (onResize) window.removeEventListener('resize', onResize); onResize = null;
    if (scene && vrm) scene.remove(vrm.scene);   // keep the cached model for the next mount
    if (renderer) { renderer.dispose(); renderer = null; }
}

window.RuniAvatar = {
    mount(canvas) {
        const id = ++mountId;
        cv = canvas;
        Orb.mount(canvas);                      // orb while the model streams in
        loadVRM().then(v => {
            if (id !== mountId || !canvas.isConnected) return;   // unmounted meanwhile
            start(v, canvas);
        }).catch(err => console.warn('[RuniAvatar] VRM unavailable, keeping the orb:', err));
    },
    setState(s) {
        state = s;
        Orb.setState(s);                        // also updates the RUNI status label
    },
    unmount() { mountId++; stop(); Orb.unmount(); },
};
