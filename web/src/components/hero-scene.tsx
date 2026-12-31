"use client";

import { useEffect, useRef, type ReactNode } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";

/** The hero stage: an in-flow, full-viewport section with a slowly turning 3D Raspberry Pi.
 *  A glassy "model" box settles into a slot on the board, rests, then retracts and repeats. */
export function HeroScene({ children }: { children: ReactNode }) {
  const heroRef = useRef<HTMLElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const tagRef = useRef<HTMLDivElement>(null);
  const loadingRef = useRef<HTMLDivElement>(null);
  const hintRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (
      !heroRef.current ||
      !canvasRef.current ||
      !tagRef.current ||
      !loadingRef.current ||
      !hintRef.current
    ) {
      return;
    }
    const hero: HTMLElement = heroRef.current;
    const canvas: HTMLCanvasElement = canvasRef.current;
    const tag: HTMLDivElement = tagRef.current;
    const loading: HTMLDivElement = loadingRef.current;
    const hint: HTMLDivElement = hintRef.current;

    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    // cached, and only recomputed on resize — reading clientWidth/clientHeight every
    // animation frame forces a synchronous layout.
    let cachedSize = { w: hero.clientWidth, h: hero.clientHeight };
    const heroSize = () => cachedSize;

    const scene = new THREE.Scene();

    // a soft vertical gradient instead of one flat fill — it eases to the page's own
    // paper tone right at the hero's bottom edge, so there is no seam
    const bgCanvas = document.createElement("canvas");
    bgCanvas.width = 2;
    bgCanvas.height = 256;
    const bgCtx = bgCanvas.getContext("2d");
    if (!bgCtx) return;
    const bgGrad = bgCtx.createLinearGradient(0, 0, 0, 256);
    bgGrad.addColorStop(0, "#b9ccbd");
    bgGrad.addColorStop(0.45, "#cfe0d2");
    bgGrad.addColorStop(1, "#eef0ec");
    bgCtx.fillStyle = bgGrad;
    bgCtx.fillRect(0, 0, 2, 256);
    const bgTexture = new THREE.CanvasTexture(bgCanvas);
    bgTexture.colorSpace = THREE.SRGBColorSpace;
    scene.background = bgTexture;
    scene.fog = new THREE.FogExp2(0xcfe0d2, 0.05);

    const camera = new THREE.PerspectiveCamera(38, cachedSize.w / cachedSize.h, 0.1, 100);
    camera.position.set(3.1, 2.3, 3.6);

    // Keep the board entirely in the right half of the hero, clear of the copy on the left.
    // The view offset shifts what the camera shows instead of moving the scene, so orbiting and
    // the "fits" tag (which projects through this camera) both stay correct.
    function applyViewOffset() {
      const { w, h } = cachedSize;
      const shift = w >= 1024 ? 0.18 : w >= 640 ? 0.1 : 0;
      if (shift === 0) camera.clearViewOffset();
      else camera.setViewOffset(w, h, -shift * w, 0, w, h);
    }
    applyViewOffset();

    const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: false });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.setSize(cachedSize.w, cachedSize.h);
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    renderer.outputColorSpace = THREE.SRGBColorSpace;

    // ---- lighting: one key, one cool rim, soft ambient — balanced for a light stage ----
    scene.add(new THREE.AmbientLight(0xffffff, 1.35));

    const key = new THREE.DirectionalLight(0xfff2de, 2.0);
    key.position.set(3.2, 4.4, 2.6);
    key.castShadow = true;
    key.shadow.mapSize.set(1024, 1024);
    key.shadow.camera.left = -3;
    key.shadow.camera.right = 3;
    key.shadow.camera.top = 3;
    key.shadow.camera.bottom = -3;
    key.shadow.bias = -0.0015;
    scene.add(key);

    const rim = new THREE.DirectionalLight(0x4fb8ff, 0.7);
    rim.position.set(-3.5, 2, -3);
    scene.add(rim);

    const glow = new THREE.PointLight(0x35d483, 0, 2.5, 2); // intensity ramps on "fit"
    glow.position.set(0, 0.6, 0);
    scene.add(glow);

    // ---- ground: a soft radial vignette + faint concentric rings, like a product-photo
    // turntable, so the stage has some texture instead of reading as flat whitespace ----
    const groundCanvas = document.createElement("canvas");
    groundCanvas.width = groundCanvas.height = 512;
    const gCtx = groundCanvas.getContext("2d");
    if (!gCtx) return;
    const gGrad = gCtx.createRadialGradient(256, 256, 40, 256, 256, 256);
    gGrad.addColorStop(0, "#dde3d9");
    gGrad.addColorStop(0.55, "#d3dcd1");
    gGrad.addColorStop(1, "#c5d0c3");
    gCtx.fillStyle = gGrad;
    gCtx.fillRect(0, 0, 512, 512);
    gCtx.strokeStyle = "rgba(95,110,100,0.16)";
    gCtx.lineWidth = 1;
    for (let r = 60; r < 256; r += 48) {
      gCtx.beginPath();
      gCtx.arc(256, 256, r, 0, Math.PI * 2);
      gCtx.stroke();
    }
    const groundTexture = new THREE.CanvasTexture(groundCanvas);
    groundTexture.colorSpace = THREE.SRGBColorSpace;

    const ground = new THREE.Mesh(
      new THREE.CircleGeometry(9, 64),
      new THREE.MeshStandardMaterial({ map: groundTexture, roughness: 0.95, metalness: 0.05 }),
    );
    ground.rotation.x = -Math.PI / 2;
    ground.position.y = -0.46;
    ground.receiveShadow = true;
    scene.add(ground);

    // =====================================================================
    // the Raspberry Pi board (built from primitives, to real proportions)
    // =====================================================================
    const board = new THREE.Group();

    const pcbMat = new THREE.MeshStandardMaterial({ color: 0x0f7a3c, roughness: 0.55, metalness: 0.08 });
    const darkMat = new THREE.MeshStandardMaterial({ color: 0x0c0f10, roughness: 0.5, metalness: 0.2 });
    const metalMat = new THREE.MeshStandardMaterial({ color: 0xc7cdd0, roughness: 0.35, metalness: 0.85 });
    const padMat = new THREE.MeshStandardMaterial({ color: 0xd7b24a, roughness: 0.4, metalness: 0.7 });

    const BOARD_W = 2.0;
    const BOARD_D = 1.3;
    const BOARD_T = 0.06;

    const pcb = new THREE.Mesh(new THREE.BoxGeometry(BOARD_W, BOARD_T, BOARD_D), pcbMat);
    pcb.castShadow = true;
    pcb.receiveShadow = true;
    board.add(pcb);

    const soc = new THREE.Mesh(new THREE.BoxGeometry(0.4, 0.05, 0.4), darkMat);
    soc.position.set(-0.18, BOARD_T / 2 + 0.025, 0.05);
    soc.castShadow = true;
    board.add(soc);

    const gpioHousing = new THREE.Mesh(new THREE.BoxGeometry(0.92, 0.07, 0.1), darkMat);
    gpioHousing.position.set(0.1, BOARD_T / 2 + 0.035, -0.58);
    board.add(gpioHousing);

    const pinGeo = new THREE.BoxGeometry(0.018, 0.09, 0.018);
    const pins = new THREE.InstancedMesh(pinGeo, padMat, 40);
    let i = 0;
    for (let row = 0; row < 2; row++) {
      for (let col = 0; col < 20; col++) {
        const m = new THREE.Matrix4();
        m.setPosition(
          0.1 - 0.475 + col * 0.05,
          BOARD_T / 2 + 0.07,
          -0.58 + (row === 0 ? -0.022 : 0.022),
        );
        pins.setMatrixAt(i++, m);
      }
    }
    pins.castShadow = true;
    board.add(pins);

    [0.28, 0.0].forEach((z, idx) => {
      const usb = new THREE.Mesh(new THREE.BoxGeometry(0.18, 0.16, 0.22), metalMat);
      usb.position.set(0.93, BOARD_T / 2 + (idx === 0 ? 0.17 : 0.0), z - 0.1);
      usb.castShadow = true;
      board.add(usb);
    });

    const eth = new THREE.Mesh(new THREE.BoxGeometry(0.18, 0.18, 0.26), darkMat);
    eth.position.set(0.93, BOARD_T / 2 + 0.02, -0.42);
    eth.castShadow = true;
    board.add(eth);

    [-0.78, -0.6].forEach((x) => {
      const hdmi = new THREE.Mesh(new THREE.BoxGeometry(0.1, 0.045, 0.12), darkMat);
      hdmi.position.set(x, BOARD_T / 2 + 0.02, 0.59);
      board.add(hdmi);
    });
    const usbc = new THREE.Mesh(new THREE.BoxGeometry(0.14, 0.05, 0.1), metalMat);
    usbc.position.set(-0.3, BOARD_T / 2 + 0.025, 0.59);
    board.add(usbc);

    const holeMat = new THREE.MeshStandardMaterial({ color: 0x08240f, roughness: 0.8 });
    [
      [-0.86, 0.52],
      [0.86, 0.52],
      [-0.86, -0.52],
      [0.86, -0.52],
    ].forEach(([x, z]) => {
      const hole = new THREE.Mesh(new THREE.CylinderGeometry(0.035, 0.035, 0.07, 16), holeMat);
      hole.position.set(x, 0, z);
      board.add(hole);
    });

    board.position.y = -0.06;
    scene.add(board);

    const SLOT_W = 0.62;
    const SLOT_D = 0.42;
    const SLOT_H = 0.22;
    const slotEdges = new THREE.LineSegments(
      new THREE.EdgesGeometry(new THREE.BoxGeometry(SLOT_W, SLOT_H, SLOT_D)),
      new THREE.LineDashedMaterial({
        color: 0x8fa39b,
        dashSize: 0.03,
        gapSize: 0.02,
        transparent: true,
        opacity: 0.55,
      }),
    );
    slotEdges.computeLineDistances();
    slotEdges.position.set(0.52, BOARD_T / 2 + SLOT_H / 2, 0.1);
    scene.add(slotEdges);

    // =====================================================================
    // the model: oversized, glassy, loops a settle → rest → retract cycle
    // =====================================================================
    const modelMat = new THREE.MeshPhysicalMaterial({
      color: 0x0d0f10,
      roughness: 0.15,
      metalness: 0.0,
      transmission: 0.55,
      thickness: 0.4,
      transparent: true,
      opacity: 0.92,
      emissive: 0x0d2a1c,
      emissiveIntensity: 0.3,
    });
    const modelMesh = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), modelMat);
    modelMesh.castShadow = true;
    const modelEdges = new THREE.LineSegments(
      new THREE.EdgesGeometry(new THREE.BoxGeometry(1, 1, 1)),
      new THREE.LineBasicMaterial({ color: 0x9fe8c4, transparent: true, opacity: 0.7 }),
    );
    modelMesh.add(modelEdges);
    scene.add(modelMesh);

    interface BoxState {
      w: number;
      h: number;
      d: number;
      y: number;
      rotY: number;
    }
    const START: BoxState = { w: 1.05, h: 0.62, d: 0.72, y: 1.5, rotY: 0.5 };
    const END: BoxState = {
      w: SLOT_W,
      h: SLOT_H,
      d: SLOT_D,
      y: BOARD_T / 2 + SLOT_H / 2,
      rotY: 0,
    };
    const slotCenter = new THREE.Vector3(0.52, 0, 0.1);

    function applyState(s: BoxState, t: number) {
      modelMesh.scale.set(s.w, s.h, s.d);
      modelMesh.position.set(slotCenter.x, s.y, slotCenter.z);
      modelMesh.rotation.y = s.rotY;
      modelMat.emissiveIntensity = 0.3 + t * 0.5;
    }

    function easeOutBack(x: number) {
      const c1 = 1.4;
      const c3 = c1 + 1;
      return 1 + c3 * Math.pow(x - 1, 3) + c1 * Math.pow(x - 1, 2);
    }
    function easeInQuad(x: number) {
      return x * x;
    }

    function lerpState(a: BoxState, b: BoxState, e: number): BoxState {
      return {
        w: THREE.MathUtils.lerp(a.w, b.w, e),
        h: THREE.MathUtils.lerp(a.h, b.h, e),
        d: THREE.MathUtils.lerp(a.d, b.d, e),
        y: THREE.MathUtils.lerp(a.y, b.y, e),
        rotY: THREE.MathUtils.lerp(a.rotY, b.rotY, e),
      };
    }

    const INITIAL_DELAY = 500;
    const SETTLE_DUR = 1600;
    const REST_DUR = 5200;
    const RETRACT_DUR = 550;
    type Phase = "pending" | "settling" | "resting" | "retracting";
    let phase: Phase = reduceMotion ? "resting" : "pending";
    let phaseStart: number | null = null;
    if (reduceMotion) {
      applyState(END, 1);
      glow.intensity = 1.1;
      tag.classList.add("show");
    }

    function tagScreenPosition() {
      const { w, h } = heroSize();
      const p = new THREE.Vector3(slotCenter.x, END.y + END.h / 2 + 0.22, slotCenter.z);
      p.project(camera);
      tag.style.left = (p.x * 0.5 + 0.5) * w + "px";
      tag.style.top = (-p.y * 0.5 + 0.5) * h + "px";
    }

    // ---- controls ----
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.target.set(0, 0.05, 0);
    controls.enableDamping = true;
    controls.dampingFactor = 0.07;
    controls.minDistance = 2.4;
    controls.maxDistance = 6.5;
    controls.minPolarAngle = Math.PI * 0.18;
    controls.maxPolarAngle = Math.PI * 0.49;
    controls.autoRotate = false; // turned on when the intro swing below finishes
    controls.autoRotateSpeed = 0.55;
    // the canvas fills the hero section, so the mouse wheel must stay free for page scroll —
    // no zoom, no pan, orbit by drag only.
    controls.enableZoom = false;
    controls.enablePan = false;

    let idleTimer: ReturnType<typeof setTimeout> | null = null;
    function pauseAutoRotate() {
      controls.autoRotate = false;
      if (idleTimer) clearTimeout(idleTimer);
      idleTimer = setTimeout(() => {
        if (!reduceMotion) controls.autoRotate = true;
      }, 4000);
    }
    renderer.domElement.addEventListener("pointerdown", pauseAutoRotate);

    // ---- a one-time swing on load, so it's obvious the scene can be turned ----
    const INTRO_DUR = 1500;
    const INTRO_SWING = 0.6; // radians
    const introFrom = (() => {
      const offset = new THREE.Vector3().copy(camera.position).sub(controls.target);
      return new THREE.Spherical().setFromVector3(offset).theta;
    })();
    let introStart: number | null = null;
    let introDone = reduceMotion;

    let hintTimer: ReturnType<typeof setTimeout> | null = null;
    function hideHint() {
      if (hintTimer) clearTimeout(hintTimer);
      hint.classList.remove("show");
    }
    if (!reduceMotion) {
      hintTimer = setTimeout(() => hint.classList.add("show"), 700);
    }
    renderer.domElement.addEventListener("pointerdown", hideHint);

    function onResize() {
      cachedSize = { w: hero.clientWidth, h: hero.clientHeight };
      const { w, h } = cachedSize;
      camera.aspect = w / h;
      applyViewOffset();
      renderer.setSize(w, h);
    }
    window.addEventListener("resize", onResize);

    const clock = new THREE.Clock();

    // pause rendering while the hero has scrolled out of view, for a smooth rest of the page
    let visible = true;
    let rafId: number | null = null;
    const observer = new IntersectionObserver(
      (entries) => {
        visible = entries[0].isIntersecting;
        if (visible && rafId === null) rafId = requestAnimationFrame(animate);
      },
      { threshold: 0 },
    );
    observer.observe(hero);

    function animate(now: number) {
      rafId = visible ? requestAnimationFrame(animate) : null;
      const elapsed = clock.getElapsedTime();

      if (reduceMotion) {
        tagScreenPosition();
        controls.update();
        renderer.render(scene, camera);
        return;
      }

      if (!introDone) {
        if (introStart === null) introStart = now;
        const t = Math.min(1, (now - introStart) / INTRO_DUR);
        const e = t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
        const offset = new THREE.Vector3().copy(camera.position).sub(controls.target);
        const spherical = new THREE.Spherical().setFromVector3(offset);
        spherical.theta = introFrom + INTRO_SWING * e;
        offset.setFromSpherical(spherical);
        camera.position.copy(controls.target).add(offset);
        if (t >= 1) {
          introDone = true;
          controls.autoRotate = true;
        }
      }

      if (phaseStart === null) phaseStart = now;
      const dt = now - phaseStart;

      switch (phase) {
        case "pending":
          if (dt >= INITIAL_DELAY) {
            phase = "settling";
            phaseStart = now;
          }
          break;

        case "settling": {
          const t = Math.min(1, dt / SETTLE_DUR);
          const e = easeOutBack(t);
          const s = lerpState(START, END, e);
          s.y = THREE.MathUtils.lerp(START.y, END.y, Math.min(1, t * 1.08));
          applyState(s, t);
          glow.intensity = t * 1.1;
          if (t >= 1) {
            tag.classList.add("show");
            phase = "resting";
            phaseStart = now;
          }
          break;
        }

        case "resting":
          modelMesh.position.y = END.y + Math.sin(elapsed * 1.6) * 0.012;
          if (dt >= REST_DUR) {
            tag.classList.remove("show");
            phase = "retracting";
            phaseStart = now;
          }
          break;

        case "retracting": {
          const t = Math.min(1, dt / RETRACT_DUR);
          const e = easeInQuad(t);
          const s = lerpState(END, START, e);
          applyState(s, 1 - t);
          glow.intensity = (1 - t) * 1.1;
          if (t >= 1) {
            phase = "settling";
            phaseStart = now;
          }
          break;
        }
      }

      tagScreenPosition();
      controls.update();
      renderer.render(scene, camera);
    }

    loading.classList.add("hide");
    rafId = requestAnimationFrame(animate);

    return () => {
      if (rafId !== null) cancelAnimationFrame(rafId);
      observer.disconnect();
      window.removeEventListener("resize", onResize);
      renderer.domElement.removeEventListener("pointerdown", pauseAutoRotate);
      renderer.domElement.removeEventListener("pointerdown", hideHint);
      if (idleTimer) clearTimeout(idleTimer);
      if (hintTimer) clearTimeout(hintTimer);
      controls.dispose();
      renderer.dispose();
      [bgTexture, groundTexture].forEach((t) => t.dispose());
    };
  }, []);

  return (
    <section id="hero" ref={heroRef}>
      <canvas
        id="scene"
        ref={canvasRef}
        aria-label="A slowly rotating 3D render of a Raspberry Pi board, with a model shrinking to fit onto it"
        role="img"
      />
      <div className="hero-hud">{children}</div>
      <div ref={tagRef} className="hero-tag">
        fits
      </div>
      <div ref={hintRef} className="hero-hint" aria-hidden="true">
        ↻ drag to turn
      </div>
      <div ref={loadingRef} className="hero-loading">
        loading scene…
      </div>
    </section>
  );
}
