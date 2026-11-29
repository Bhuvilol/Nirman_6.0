import React, { useEffect, useRef, useState } from 'react';
import {
  AmbientLight, BoxGeometry, BufferGeometry, Color, DirectionalLight,
  EdgesGeometry, GridHelper, Line, LineBasicMaterial, LineSegments, Mesh,
  MeshStandardMaterial, PerspectiveCamera, Scene, Vector3, WebGLRenderer,
} from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { DragControls } from 'three/addons/controls/DragControls.js';
import { CSS2DObject, CSS2DRenderer } from 'three/addons/renderers/CSS2DRenderer.js';

const colors = {
  Wafer: '#b4e279', Anomaly: '#ffb879', 'Telemetry evidence': '#78dcd0',
  'Peer wafer': '#699cb3', 'Process run': '#92ae79', 'OES summary': '#9b9ae0',
  'Etch summary': '#dd9dc2', 'Signal change': '#f2bd75', 'Sensor channel': '#87b4e6',
  'Peer range': '#cc9ad8', Chamber: '#b4e279', Subsystem: '#78dcd0',
  Incident: '#ffb879', 'OEM rule': '#f3d07f', Resolution: '#9b9ae0',
};

const anchorLayout = {
  chamber: [-3, 2.8, 0], recipe: [-5.5, 0.5, -2.2], pressure: [-2.5, .5, 1.2],
  rf: [-4.2, -1.0, 1.7], valve: [-.3, 1.7, -1.2], pump: [1, -.2, 1.2],
  wafer: [-5.3, -2.2, -.5], baseline: [-2.1, -2.5, -.8], history: [1.2, 2.6, -2.4],
  limits: [3.2, 1.2, -1.6], resolution: [2, -1.7, -1.8],
};

function layout(nodes, edges, saved, showcase) {
  if (showcase) {
    let nextAlert = 0;
    return new Map(nodes.map(({ id, kind }) => {
      const i = kind === 'Anomaly' ? nextAlert++ : -1;
      const point = i >= 0 ? [5 + Math.floor(i / 5) * 2.7, 3.1 - (i % 5) * 1.42, 1.1 + i % 2 * 1.1]
        : anchorLayout[id.split(':').at(-1)] || [0, 0, 0];
      return [id, saved.get(id)?.clone() || new Vector3(...point)];
    }));
  }
  const outgoing = new Map();
  for (const { source, target, relationship } of edges) {
    if (relationship === "CONTRIBUTES_READING") continue;
    const children = outgoing.get(source) || [];
    children.push(target);
    outgoing.set(source, children);
  }
  const positions = new Map();
  function place(id, depth, x, z) {
    if (positions.has(id)) return;
    positions.set(id, saved.get(id)?.clone() || new Vector3(x, 3 - depth * 2.8, z));
    const children = outgoing.get(id) || [];
    children.forEach((child, i) => {
      const ring = children.length > 5 ? 4.8 : children.length > 1 ? 3.25 : 1.1;
      const angle = i / children.length * 2 * Math.PI + depth * 0.67;
      place(child, depth + 1, x + ring * Math.cos(angle), z + ring * Math.sin(angle));
    });
  }
  nodes.forEach((node, i) => place(node.id, 0, i * 2, 0));
  return positions;
}

export default function GraphSpace({ nodes, edges, active, onSelect, showcase }) {
  const host = useRef(null);
  const selection = useRef({ active, onSelect });
  const saved = useRef(new Map());
  const actions = useRef(null);
  const cameraState = useRef(null);
  const [unsupported, setUnsupported] = useState(false);
  selection.current = { active, onSelect };
  useEffect(() => { actions.current?.render(); }, [active]);

  useEffect(() => {
    const container = host.current;
    let renderer;
    try {
      renderer = new WebGLRenderer({ antialias: true, alpha: true });
    } catch {
      setUnsupported(true);
      return;
    }
    setUnsupported(false);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    const scene = new Scene();
    const camera = new PerspectiveCamera(45, 1, 0.1, 100);
    const labels = new CSS2DRenderer();
    labels.domElement.className = 'graph-labels';
    container.append(renderer.domElement, labels.domElement);

    scene.add(new AmbientLight('#e1f5da', 1.45));
    const light = new DirectionalLight('#f6efcb', 2.0);
    light.position.set(9, 14, 7);
    scene.add(light);
    const grid = new GridHelper(40, 40, '#42553f', '#2b362b');
    grid.position.y = -8;
    scene.add(grid);

    const positions = layout(nodes, edges, saved.current, showcase);
    const geometry = new BoxGeometry(0.85, 0.85, 0.85);
    const outlineGeometry = new EdgesGeometry(geometry);
    const meshes = new Map();
    for (const node of nodes) {
      const color = new Color(colors[node.kind] || '#b4e279');
      const mesh = new Mesh(geometry, new MeshStandardMaterial({ color, roughness: 0.73, emissive: color }));
      mesh.material.emissiveIntensity = 0.12;
      mesh.position.copy(positions.get(node.id));
      mesh.userData.id = node.id;
      mesh.add(new LineSegments(outlineGeometry, new LineBasicMaterial({ color: '#e8f1d1', transparent: true, opacity: 0.42 })));
      const text = document.createElement('div');
      text.className = 'graph-node-label';
      text.textContent = node.label;
      if (['Sensor channel','Peer range'].includes(node.kind)) text.classList.add('secondary-node-label');
      const label = new CSS2DObject(text);
      label.position.y = 0.77;
      mesh.add(label);
      meshes.set(node.id, mesh);
      scene.add(mesh);
    }

    const links = edges.filter(edge => meshes.has(edge.source) && meshes.has(edge.target)).map(edge => {
      const line = new Line(new BufferGeometry().setFromPoints([new Vector3(), new Vector3()]),
        new LineBasicMaterial({ color: showcase && edge.source.split(':').at(-1).match(/^\d+$/) ? '#ffbe74' : '#84a28a', transparent: true, opacity: 0.72 }));
      scene.add(line);
      return { ...edge, line };
    });

    const drag = new DragControls([...meshes.values()], camera, renderer.domElement);
    drag.recursive = false;
    const orbit = new OrbitControls(camera, renderer.domElement);
    orbit.minDistance = 6;
    orbit.maxDistance = 70;
    function resetCamera() {
      const target = new Vector3();
      positions.forEach(position => target.add(position));
      if (positions.size) target.divideScalar(positions.size);
      const distance = Math.max(16, ...[...positions.values()].map(position => position.distanceTo(target) * 2.1));
      orbit.target.copy(target);
      camera.position.copy(target).add(new Vector3(distance * 0.42, distance * 0.44, distance * 0.95));
      orbit.update();
    }
    if (cameraState.current) {
      camera.position.copy(cameraState.current.position);
      orbit.target.copy(cameraState.current.target);
      orbit.update();
    } else resetCamera();
    let frame;
    function scheduleRender() {
      if (frame === undefined) frame = requestAnimationFrame(render);
    }
    actions.current = { resetCamera, render: scheduleRender };
    orbit.addEventListener('change', scheduleRender);
    drag.addEventListener('dragstart', ({ object }) => {
      orbit.enabled = false;
      selection.current.onSelect(object.userData.id);
      renderer.domElement.style.cursor = 'grabbing';
    });
    drag.addEventListener('drag', ({ object }) => {
      saved.current.set(object.userData.id, object.position.clone());
      scheduleRender();
    });
    drag.addEventListener('dragend', () => {
      orbit.enabled = true;
      renderer.domElement.style.cursor = 'grab';
    });
    drag.addEventListener('hoveron', () => renderer.domElement.style.cursor = 'grab');
    drag.addEventListener('hoveroff', () => renderer.domElement.style.cursor = 'default');

    function resize() {
      const width = container.clientWidth, height = container.clientHeight;
      if (!width || !height) return;
      renderer.setSize(width, height);
      labels.setSize(width, height);
      camera.aspect = width / height;
      camera.updateProjectionMatrix();
      scheduleRender();
    }
    const observer = new ResizeObserver(resize);
    observer.observe(container);
    resize();

    function render() {
      frame = undefined;
      const chosen = selection.current.active;
      for (const [id, mesh] of meshes) {
        mesh.material.emissiveIntensity = chosen === id ? 0.58 : 0.12;
        mesh.scale.setScalar(chosen === id ? 1.22 : 1);
      }
      for (const { source, target, line } of links) {
        const a = meshes.get(source).position, b = meshes.get(target).position;
        const positions = line.geometry.attributes.position;
        positions.setXYZ(0, a.x, a.y, a.z);
        positions.setXYZ(1, b.x, b.y, b.z);
        positions.needsUpdate = true;
        line.geometry.computeBoundingSphere();
        line.material.opacity = !chosen || [source, target].includes(chosen) ? 0.82 : 0.18;
      }
      renderer.render(scene, camera);
      labels.render(scene, camera);
    }

    return () => {
      if (frame !== undefined) cancelAnimationFrame(frame);
      observer.disconnect();
      drag.dispose();
      orbit.dispose();
      scene.traverse(object => { object.material?.dispose(); });
      for (const { line } of links) line.geometry.dispose();
      geometry.dispose();
      outlineGeometry.dispose();
      grid.geometry.dispose();
      renderer.dispose();
      container.replaceChildren();
      cameraState.current = {position: camera.position.clone(), target: orbit.target.clone()};
      actions.current = null;
    };
  }, [nodes, edges, showcase]);

  return <div className="graph-space">
    <div className="graph-toolbar"><p>Drag a node to move it. Drag the background to orbit. Scroll to zoom.</p>
      {!unsupported && <button onClick={() => actions.current?.resetCamera()}>Reset camera</button>}</div>
    <div ref={host} className="graph-viewport" hidden={unsupported}
      role="img" aria-label="Interactive three-dimensional evidence graph" />
    {unsupported && <p role="status">3D rendering is unavailable on this device. Use the evidence nodes and links below.</p>}
  </div>;
}
