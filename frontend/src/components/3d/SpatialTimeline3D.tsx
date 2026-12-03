import React, { useEffect, useMemo, useRef, useState } from 'react';
import * as THREE from 'three';
import { Chapter } from '../../lib/types';

interface SpatialTimeline3DProps {
  chapters: Chapter[];
  currentTime: number;
  duration: number;
  onSelectChapter: (seconds: number) => void;
  className?: string;
}

const ACTIVE_COLOR = new THREE.Color(0x0a0a0a);
const IDLE_COLOR = new THREE.Color(0xa3a3a3);

export const SpatialTimeline3D: React.FC<SpatialTimeline3DProps> = ({
  chapters,
  currentTime,
  duration,
  onSelectChapter,
  className = 'w-full h-80',
}) => {
  const containerRef = useRef<HTMLDivElement>(null);
  const [hoveredChapter, setHoveredChapter] = useState<{ title: string; time: string; x: number; y: number } | null>(null);

  // Latest callback via ref so the scene is built once and never rebuilt
  // when the parent re-renders (previously the effect re-ran on every
  // timeupdate because currentTime was a dependency).
  const onSelectRef = useRef(onSelectChapter);
  onSelectRef.current = onSelectChapter;

  const activeIndex = useMemo(
    () =>
      chapters.findIndex(
        (ch) => currentTime >= ch.start_time && currentTime < ch.end_time
      ),
    [chapters, currentTime]
  );
  const activeRef = useRef(activeIndex);
  activeRef.current = activeIndex;
  const hoveredRef = useRef<number | null>(null);

  useEffect(() => {
    const container = containerRef.current;
    if (!container || !chapters.length) return;

    let isVisible = true;
    let animId: number;

    const width = container.clientWidth || 600;
    const height = container.clientHeight || 320;

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(35, width / height, 0.1, 100);
    camera.position.set(0, 0, 5.5);

    const renderer = new THREE.WebGLRenderer({ alpha: true, antialias: true });
    renderer.setSize(width, height);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));

    container.innerHTML = '';
    container.appendChild(renderer.domElement);

    const group = new THREE.Group();
    scene.add(group);

    // Timeline Path (Curved Arc)
    const curvePoints = [];
    const numPoints = 80;
    const span = 4.2;
    for (let i = 0; i <= numPoints; i++) {
      const u = (i / numPoints) * 2 - 1;
      const x = u * (span / 2);
      const y = -Math.pow(u, 2) * 0.45 + 0.2;
      const z = Math.sin(u * Math.PI) * 0.35;
      curvePoints.push(new THREE.Vector3(x, y, z));
    }
    const curve = new THREE.CatmullRomCurve3(curvePoints);
    const pathGeom = new THREE.TubeGeometry(curve, 64, 0.02, 8, false);
    const pathMat = new THREE.MeshBasicMaterial({
      color: 0xd4d4d4,
      transparent: true,
      opacity: 0.8,
    });
    const tubeMesh = new THREE.Mesh(pathGeom, pathMat);
    group.add(tubeMesh);

    // Chapter Nodes
    const chapterMeshes: THREE.Mesh[] = [];
    const chapterGeom = new THREE.SphereGeometry(0.14, 16, 16);
    const chapterMats: THREE.MeshStandardMaterial[] = [];
    const nodePoints: THREE.Vector3[] = [];

    chapters.forEach((ch, idx) => {
      const frac = duration > 0 ? ch.start_time / duration : idx / (chapters.length - 1 || 1);
      const pt = curve.getPointAt(Math.min(Math.max(frac, 0), 1));
      nodePoints.push(pt);

      const isActive = idx === activeRef.current;
      const mat = new THREE.MeshStandardMaterial({
        color: isActive ? ACTIVE_COLOR.clone() : IDLE_COLOR.clone(),
        metalness: 0.8,
        roughness: 0.2,
      });
      chapterMats.push(mat);

      const nodeMesh = new THREE.Mesh(chapterGeom, mat);
      nodeMesh.position.copy(pt);
      nodeMesh.userData = { chapterIndex: idx, chapter: ch };
      if (isActive) nodeMesh.scale.setScalar(1.35);
      group.add(nodeMesh);
      chapterMeshes.push(nodeMesh);
    });

    // Ring around the active node — created once, repositioned + pulsed
    // in the animate loop when the active chapter changes.
    const ringGeom = new THREE.RingGeometry(0.12, 0.14, 24);
    const ringMat = new THREE.MeshBasicMaterial({
      color: 0x0a0a0a,
      side: THREE.DoubleSide,
      transparent: true,
      opacity: 0.9,
    });
    const ringMesh = new THREE.Mesh(ringGeom, ringMat);
    ringMesh.visible = activeRef.current >= 0;
    if (activeRef.current >= 0) ringMesh.position.copy(nodePoints[activeRef.current]);
    group.add(ringMesh);

    // Lights
    const ambLight = new THREE.AmbientLight(0xffffff, 0.9);
    scene.add(ambLight);

    const dirLight = new THREE.DirectionalLight(0xffffff, 1.5);
    dirLight.position.set(0, 4, 3);
    scene.add(dirLight);

    // Raycasting for Interactivity
    const raycaster = new THREE.Raycaster();
    const mouse = new THREE.Vector2();

    const handlePointerMove = (e: MouseEvent) => {
      const rect = container.getBoundingClientRect();
      mouse.x = ((e.clientX - rect.left) / rect.width) * 2 - 1;
      mouse.y = -((e.clientY - rect.top) / rect.height) * 2 + 1;

      raycaster.setFromCamera(mouse, camera);
      const intersects = raycaster.intersectObjects(chapterMeshes);

      if (intersects.length > 0) {
        const hit = intersects[0].object as THREE.Mesh;
        const ch: Chapter = hit.userData.chapter;
        hoveredRef.current = hit.userData.chapterIndex as number;
        setHoveredChapter({
          title: ch.title,
          time: ch.start_time_formatted,
          x: e.clientX - rect.left,
          y: e.clientY - rect.top,
        });
        document.body.style.cursor = 'pointer';
      } else {
        hoveredRef.current = null;
        setHoveredChapter(null);
        document.body.style.cursor = 'default';
      }
    };

    const handlePointerLeave = () => {
      hoveredRef.current = null;
      setHoveredChapter(null);
      document.body.style.cursor = 'default';
    };

    const handleClick = (e: MouseEvent) => {
      const rect = container.getBoundingClientRect();
      mouse.x = ((e.clientX - rect.left) / rect.width) * 2 - 1;
      mouse.y = -((e.clientY - rect.top) / rect.height) * 2 + 1;

      raycaster.setFromCamera(mouse, camera);
      const intersects = raycaster.intersectObjects(chapterMeshes);
      if (intersects.length > 0) {
        const hit = intersects[0].object as THREE.Mesh;
        const ch: Chapter = hit.userData.chapter;
        onSelectRef.current(ch.start_time);
      }
    };

    container.addEventListener('mousemove', handlePointerMove);
    container.addEventListener('mouseleave', handlePointerLeave);
    container.addEventListener('click', handleClick);

    const observer = new IntersectionObserver((entries) => {
      isVisible = entries[0].isIntersecting;
    });
    observer.observe(container);

    const clock = new THREE.Clock();

    const animate = () => {
      if (!isVisible) {
        animId = requestAnimationFrame(animate);
        return;
      }

      const elapsed = clock.getElapsedTime();
      // Subtle idle sway — cheap rotation only, no layout work.
      group.rotation.y = Math.sin(elapsed * 0.4) * 0.05;
      group.rotation.x = Math.sin(elapsed * 0.3) * 0.03;

      // Animated transition when the active chapter changes: node scale
      // and colour ease toward their targets instead of snapping.
      const active = activeRef.current;
      chapterMeshes.forEach((mesh, i) => {
        const targetScale = i === active ? 1.35 : i === hoveredRef.current ? 1.3 : 1;
        const s = THREE.MathUtils.lerp(mesh.scale.x, targetScale, 0.18);
        mesh.scale.setScalar(s);
        chapterMats[i].color.lerp(i === active ? ACTIVE_COLOR : IDLE_COLOR, 0.15);
      });

      // Active ring follows the active node with a gentle pulse.
      if (active >= 0 && nodePoints[active]) {
        ringMesh.visible = true;
        ringMesh.position.copy(nodePoints[active]);
        const pulse = 1 + Math.sin(elapsed * 3) * 0.12;
        ringMesh.scale.setScalar(pulse);
        (ringMesh.material as THREE.MeshBasicMaterial).opacity =
          0.65 + Math.sin(elapsed * 3) * 0.25;
      } else {
        ringMesh.visible = false;
      }

      renderer.render(scene, camera);
      animId = requestAnimationFrame(animate);
    };

    animate();

    const handleResize = () => {
      if (!container) return;
      const w = container.clientWidth;
      const h = container.clientHeight;
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
    };

    const resizeObserver = new ResizeObserver(handleResize);
    resizeObserver.observe(container);

    return () => {
      cancelAnimationFrame(animId);
      observer.disconnect();
      resizeObserver.disconnect();
      container.removeEventListener('mousemove', handlePointerMove);
      container.removeEventListener('mouseleave', handlePointerLeave);
      container.removeEventListener('click', handleClick);
      document.body.style.cursor = 'default';
      renderer.dispose();
      pathGeom.dispose();
      pathMat.dispose();
      chapterGeom.dispose();
      ringGeom.dispose();
      ringMat.dispose();
      chapterMats.forEach((m) => m.dispose());
      container.innerHTML = '';
    };
    // Build once per chapter set; currentTime/active changes are handled
    // through refs + the animate loop, not a scene rebuild.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chapters, duration]);

  return (
    <div className={`relative bg-neutral-50/70 border border-neutral-300 rounded-sm overflow-hidden ${className}`}>
      <div className="absolute top-2.5 left-3.5 z-10 flex items-center gap-2">
        <span className="w-1.5 h-1.5 rounded-full bg-neutral-950" />
        <span className="text-[10px] font-mono tracking-wider uppercase text-neutral-600 font-semibold">
          3D Chapter Timeline
        </span>
      </div>

      <div ref={containerRef} className="w-full h-full" />

      {hoveredChapter && (
        <div
          className="absolute z-20 pointer-events-none transform -translate-x-1/2 -translate-y-full mb-3 px-3 py-1.5 rounded-sm bg-white border border-neutral-300 text-xs shadow-md text-neutral-950"
          style={{ left: hoveredChapter.x, top: hoveredChapter.y - 12 }}
        >
          <div className="font-semibold text-neutral-950 truncate max-w-[200px]">{hoveredChapter.title}</div>
          <div className="text-[10px] font-mono text-neutral-500">{hoveredChapter.time} · Click to open chapter</div>
        </div>
      )}
    </div>
  );
};
