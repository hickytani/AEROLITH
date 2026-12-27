import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { STLLoader } from 'three/addons/loaders/STLLoader.js';
import { loadComponentSet, MeshLoadError } from './mesh-loader.js';
import { cameraFitPose, unionBounds } from './camera-fit.js';
import { requestJson } from './api-client.js';

const api = '/api/v1';
const VIEWER_UNITS_PER_MM = 1;
const studioInstance = new URL(import.meta.url).searchParams.get('instance');
const byId = (id) => document.getElementById(id);
let project;
let scene;
let camera;
let renderer;
let controls;
let meshes = {};
let sceneHelpers = [];
let selectedId = null;
let buildSequence = 0;
let geometryAbortController = null;
let projectStateSequence = 0;
let applying = false;
let disposed = false;
const studioAbort = new AbortController();
const signal = studioAbort.signal;
let resizeObserver;
let activeSpecification = null;
let specificationRevision = null;
let specificationCommitted = false;
let specificationRequestSequence = 0;
const visibilityById = { pinion: true, gear: true };
let gearComponentMarkup = null;
let exploded = false;
let currentView = 'iso';
let hoveredId = null;
let slmCadDraftId = null;
let slmCadPreview = null;
let slmCadActive = false;

function getExplodedOffset(id) {
  if (project?.family === 'spur_gear_pair' || project?.family === 'spur_gear') {
    return id === 'pinion' ? [-30, 0, 0] : [30, 0, 0];
  }
  if (project?.family === 'mechanical_assembly') {
    const mechOffsets = {
      baseplate: [0, 0, -45],
      fasteners: [0, 0, -85],
      pillow_left: [-55, 0, 25],
      pillow_right: [55, 0, 25],
      shaft: [0, 0, 50],
      coupling: [120, 0, 50],
    };
    return mechOffsets[id] || [0, 0, 0];
  }
  const offsets = {
    'tire-front-left': [60, 180, 0],
    'rim-front-left': [60, 150, 0],
    'hub-front-left': [60, 120, 0],
    'brake-disc-front-left': [60, 100, 0],
    'suspension-link-front-left': [40, 80, 0],
    'tire-front-right': [60, -180, 0],
    'rim-front-right': [60, -150, 0],
    'hub-front-right': [60, -120, 0],
    'brake-disc-front-right': [60, -100, 0],
    'suspension-link-front-right': [40, -80, 0],
    'tire-rear-left': [-60, 180, 0],
    'rim-rear-left': [-60, 150, 0],
    'hub-rear-left': [-60, 120, 0],
    'brake-disc-rear-left': [-60, 100, 0],
    'suspension-link-rear-left': [-40, 80, 0],
    'tire-rear-right': [-60, -180, 0],
    'rim-rear-right': [-60, -150, 0],
    'hub-rear-right': [-60, -120, 0],
    'brake-disc-rear-right': [-60, -100, 0],
    'suspension-link-rear-right': [-40, -80, 0],
    'body-envelope': [0, 0, 320],
    'battery-pack-envelope': [0, 0, -180],
    'front-axle-reference': [90, 0, -40],
    'rear-axle-reference': [-90, 0, -40],
    'front-crossmember': [120, 0, 0],
    'rear-crossmember': [-120, 0, 0],
    'traction-motor-envelope': [-140, 0, 60],
    'inverter-envelope': [-80, 0, 120],
    'reduction-drive-envelope': [-100, 0, 40],
    'frame-rail-left': [0, 90, 0],
    'frame-rail-right': [0, -90, 0],
  };
  return offsets[id] || [0, 0, 0];
}

function toggleExploded() {
  exploded = !exploded;
  for (const [id, mesh] of Object.entries(meshes)) {
    const offset = exploded ? getExplodedOffset(id) : [0, 0, 0];
    mesh.position.set(offset[0], offset[1], offset[2]);
  }
  const btn = byId('explode-toggle');
  if (btn) {
    btn.setAttribute('aria-pressed', String(exploded));
    btn.textContent = exploded ? 'COLLAPSE' : 'EXPLODE';
  }
  fitView(currentView);
}

function handlePointerMove(event) {
  if (disposed || !renderer || !camera) return;
  const rect = renderer.domElement.getBoundingClientRect();
  const mouse = new THREE.Vector2(
    ((event.clientX - rect.left) / rect.width) * 2 - 1,
    -((event.clientY - rect.top) / rect.height) * 2 + 1
  );
  const ray = new THREE.Raycaster();
  ray.setFromCamera(mouse, camera);
  const hit = ray.intersectObjects(Object.values(meshes).filter((m) => m.visible))[0];
  const tooltip = byId('viewport-tooltip');
  if (hit) {
    const id = hit.object.userData.id;
    if (hoveredId !== id) {
      if (hoveredId && meshes[hoveredId] && hoveredId !== selectedId) {
        const prevColor = hoveredId === 'pinion' ? 0x00a8c7 : 0x9cabb5;
        meshes[hoveredId].material.color.setHex(prevColor);
        meshes[hoveredId].material.emissive.setHex(0x000000);
      }
      hoveredId = id;
      if (id !== selectedId) {
        hit.object.material.emissive.setHex(0x093a44);
      }
    }
    if (tooltip) {
      tooltip.hidden = false;
      tooltip.style.left = `${Math.min(rect.width - 240, Math.max(10, event.clientX - rect.left + 14))}px`;
      tooltip.style.top = `${Math.min(rect.height - 80, Math.max(10, event.clientY - rect.top + 14))}px`;
      const comp = project?.derived?.components?.find((c) => c.id === id) || project?.components?.find((c) => c.id === id);
      const name = comp?.name || id;
      const dims = comp?.dimensions ? `${comp.dimensions.length_mm?.toFixed(0)} ?? ${comp.dimensions.width_mm?.toFixed(0)} ?? ${comp.dimensions.height_mm?.toFixed(0)} mm` : (comp?.pitch_diameter_mm ? `d=${comp.pitch_diameter_mm.toFixed(1)} mm, z=${comp.teeth}` : (comp?.role ? comp.role : ''));
      const parent = comp?.parent_id ? ` ?? Parent: ${comp.parent_id}` : '';
      tooltip.textContent = `${name} [${id}]${parent}${dims ? `\n${dims}` : ''}\nClick to pin ?? Double-click to focus`;
    }
  } else {
    if (hoveredId && meshes[hoveredId] && hoveredId !== selectedId) {
      const prevColor = hoveredId === 'pinion' ? 0x00a8c7 : 0x9cabb5;
      meshes[hoveredId].material.color.setHex(prevColor);
      meshes[hoveredId].material.emissive.setHex(0x000000);
    }
    hoveredId = null;
    if (tooltip) tooltip.hidden = true;
  }
}

function handlePointerLeave() {
  if (hoveredId && meshes[hoveredId] && hoveredId !== selectedId) {
    const prevColor = hoveredId === 'pinion' ? 0x00a8c7 : 0x9cabb5;
    meshes[hoveredId].material.color.setHex(prevColor);
    meshes[hoveredId].material.emissive.setHex(0x000000);
  }
  hoveredId = null;
  const tooltip = byId('viewport-tooltip');
  if (tooltip) tooltip.hidden = true;
}

function handleDoubleClick(event) {
  if (disposed || !renderer || !camera) return;
  const rect = renderer.domElement.getBoundingClientRect();
  const mouse = new THREE.Vector2(
    ((event.clientX - rect.left) / rect.width) * 2 - 1,
    -((event.clientY - rect.top) / rect.height) * 2 + 1
  );
  const ray = new THREE.Raycaster();
  ray.setFromCamera(mouse, camera);
  const hit = ray.intersectObjects(Object.values(meshes).filter((m) => m.visible))[0];
  if (hit) {
    const id = hit.object.userData.id;
    setSelected(id);
    const box = new THREE.Box3().setFromObject(hit.object);
    const center = box.getCenter(new THREE.Vector3());
    const size = box.getSize(new THREE.Vector3());
    const maxDim = Math.max(size.x, size.y, size.z, 25);
    controls.target.copy(center);
    camera.position.set(center.x + maxDim * 1.5, center.y - maxDim * 2.2, center.z + maxDim * 1.8);
    controls.update();
  }
}

function required(id) {
  const element = byId(id);
  if (!element) throw new Error(`Studio interface is missing required element #${id}.`);
  return element;
}

async function request(path, options) {
  return requestJson(path, options);
}

function setLoading(message, isError = false) {
  const loading = required('loading');
  loading.hidden = !message;
  loading.textContent = message || '';
  loading.classList.toggle('loading-error', isError);
}

function init() {
  if (disposed) return;
  disposed = false;
  const element = required('viewport');
  scene = new THREE.Scene();
  scene.background = new THREE.Color('#f9fbfc');
  camera = new THREE.PerspectiveCamera(36, element.clientWidth / Math.max(1, element.clientHeight), 0.1, 5000);
  camera.up.set(0, 0, 1);
  renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setSize(element.clientWidth, element.clientHeight);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.shadowMap.enabled = true;
  element.appendChild(renderer.domElement);
  renderer.domElement.setAttribute('role', 'img');
  renderer.domElement.setAttribute('aria-label', 'Interactive three-dimensional spur gear assembly preview in millimetres. Use the component controls to select or hide a gear.');
  controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.target.set(0, 0, 0);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x647384, 2.2));
  const light = new THREE.DirectionalLight(0xffffff, 3);
  light.position.set(-70, -80, 130);
  scene.add(light);
  const grid = new THREE.GridHelper(240, 24, 0xcbd6dc, 0xe6ecef);
  grid.rotation.x = Math.PI / 2;
  grid.position.z = -10;
  scene.add(grid);
  sceneHelpers.push(grid);
  const axes = new THREE.AxesHelper(20);
  axes.position.set(-90, -65, -7);
  scene.add(axes);
  sceneHelpers.push(axes);
  resizeObserver = new ResizeObserver(() => {
    if (!element.clientWidth || !element.clientHeight) return;
    camera.aspect = element.clientWidth / element.clientHeight;
    camera.updateProjectionMatrix();
    renderer.setSize(element.clientWidth, element.clientHeight);
  });
  resizeObserver.observe(element);
  renderer.domElement.addEventListener('pointerdown', pick);
  renderer.domElement.addEventListener('pointermove', handlePointerMove);
  renderer.domElement.addEventListener('pointerleave', handlePointerLeave);
  renderer.domElement.addEventListener('dblclick', handleDoubleClick);
  renderer.setAnimationLoop(() => { controls.update(); renderer.render(scene, camera); });
}

function disposeStudio({ keepLifecycle = false } = {}) {
  disposed = true;
  studioAbort.abort();
  geometryAbortController?.abort();
  buildSequence += 1;
  resizeObserver?.disconnect();
  renderer?.setAnimationLoop(null);
  controls?.dispose();
  disposeMeshes();
  for (const helper of sceneHelpers) {
    scene?.remove(helper);
    helper.geometry?.dispose();
    for (const material of Array.isArray(helper.material) ? helper.material : [helper.material]) material?.dispose();
  }
  sceneHelpers = [];
  renderer?.dispose();
  renderer?.domElement.remove();
  if (!keepLifecycle) {
    window.removeEventListener('aeropkmech:studio-dispose', handleStudioDispose);
    window.removeEventListener('pagehide', handlePageHide);
    window.removeEventListener('pageshow', handlePageShow);
  }
  controls = null;
  renderer = null;
  camera = null;
  scene = null;
  resizeObserver = null;
}

function handleStudioDispose(event) {
  if (event.detail?.instance !== studioInstance) return;
  disposeStudio();
}

function handlePageHide() {
  disposeStudio({ keepLifecycle: true });
}

function handlePageShow(event) {
  if (!event.persisted) return;
  disposed = false;
  window.addEventListener('aeropkmech:studio-dispose', handleStudioDispose);
  load();
}

window.addEventListener('aeropkmech:studio-dispose', handleStudioDispose);
window.addEventListener('pagehide', handlePageHide);
window.addEventListener('pageshow', handlePageShow);

function fitView(view = currentView) {
  if (!project || !camera) return;
  currentView = view || 'iso';
  scene.updateMatrixWorld(true);
  const visibleMeshes = Object.values(meshes).filter((mesh) => mesh.visible);
  const bounds = new THREE.Box3();
  for (const mesh of visibleMeshes) bounds.expandByObject(mesh);
  if (bounds.isEmpty()) {
    const derived = project.derived;
    if (derived?.geometry_bounds_mm) {
      const size = derived.geometry_bounds_mm;
      bounds.min.set(-size.length / 2, -size.width / 2, 0);
      bounds.max.set(size.length / 2, size.width / 2, size.height);
    } else if (Array.isArray(derived?.components) && derived.components.length) {
      const largestDiameter = Math.max(...derived.components.map((component) => component.outer_diameter_mm || 40));
      const center = derived.center_distance_mm || 72;
      bounds.min.set(-largestDiameter / 2, -largestDiameter / 2, -(project.requirements?.face_width_mm || 12) / 2);
      bounds.max.set(center + largestDiameter / 2, largestDiameter / 2, (project.requirements?.face_width_mm || 12) / 2);
    } else {
      bounds.min.set(-140, -90, -40);
      bounds.max.set(140, 90, 90);
    }
  }
  const visibleBounds = unionBounds(visibleMeshes.map((mesh) => {
    const box = new THREE.Box3().setFromObject(mesh);
    return { min: box.min.toArray(), max: box.max.toArray() };
  }));
  const selectedBounds = visibleBounds || { min: bounds.min.toArray(), max: bounds.max.toArray() };
  const cameraView = project.family === 'electric_vehicle' && currentView === 'front' ? 'vehicle-front' : currentView;
  const pose = cameraFitPose(selectedBounds.min, selectedBounds.max, camera.aspect, camera.fov, cameraView);
  const prevUp = camera.up.clone();
  camera.up.fromArray(pose.up);
  camera.position.fromArray(pose.position);
  camera.near = pose.near;
  camera.far = pose.far;
  camera.updateProjectionMatrix();
  if (!camera.up.equals(prevUp)) {
    controls.dispose();
    controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
  }
  controls.target.fromArray(pose.target);
  const prevDamping = controls.enableDamping;
  controls.enableDamping = false;
  controls.update();
  controls.enableDamping = prevDamping;
}

let activePreview = null;
let validatingPreview = false;

function setSelected(id) {
  selectedId = id;
  for (const button of document.querySelectorAll('.component-select')) {
    button.setAttribute('aria-pressed', String(Boolean(id) && button.dataset.id === id));
  }
  for (const [meshId, mesh] of Object.entries(meshes)) {
    const isSelected = Boolean(id) && meshId === id;
    const color = meshId === 'pinion' ? 0x00a8c7 : 0x9cabb5;
    mesh.material.color.setHex(isSelected ? 0x14c2dc : color);
    mesh.material.emissive.setHex(isSelected ? 0x084b59 : 0x000000);
  }
  renderComponentEditor(selectedId);
  renderAssemblyInspector();
}

function renderComponentEditor(componentId) {
  const container = byId('component-editor-content');
  const title = byId('component-editor-title');
  const subtitle = byId('component-editor-subtitle');
  if (!container) return;

  if (project?.family === 'mechanical_assembly' && componentId) {
    renderMechanicalComponentEditor(container, title, subtitle, componentId);
    return;
  }

  if (project?.family !== 'spur_gear_pair' || !componentId) {
    if (title) title.textContent = 'Component parameter editor';
    if (subtitle) subtitle.textContent = 'SELECT IN VIEWPORT TO EDIT';
    container.replaceChildren();
    const p = document.createElement('p');
    p.className = 'assembly-evidence';
    p.textContent = project?.family === 'mechanical_assembly'
      ? 'Select a mechanical component to inspect its source parameters and preview a parametric edit.'
      : project?.family !== 'spur_gear_pair'
      ? 'Component-level parametric editing is active for spur gear assemblies.'
      : 'Select a component in the 3D viewport or list above to inspect and edit its parameters.';
    container.append(p);
    return;
  }

  const pComp = project.components[0];
  const gComp = project.components[1];
  const isPinion = componentId === 'pinion';
  const comp = isPinion ? pComp : gComp;
  const compDerived = project?.derived?.components?.find((c) => c.id === componentId) || {};
  const req = project.requirements;

  if (title) title.textContent = `${comp.name} parameter editor`;
  if (subtitle) subtitle.textContent = `${componentId.toUpperCase()} ?? ${isPinion ? 'DRIVER' : 'DRIVEN'} ?? REVISION ${project.revision}`;

  container.replaceChildren();

  // Lifecycle status badge
  const badge = document.createElement('div');
  badge.id = 'component-lifecycle-badge';
  badge.className = 'lifecycle-badge lifecycle-draft';
  badge.textContent = 'STATUS: DRAFT (EDITING)';
  container.append(badge);

  // Form for editable parameters
  const form = document.createElement('form');
  form.id = 'component-edit-form';
  form.onsubmit = (e) => e.preventDefault();

  // Tooth count
  const teethLabel = document.createElement('label');
  teethLabel.textContent = isPinion ? 'Pinion teeth (z???)' : 'Driven gear teeth (z???)';
  const teethInput = document.createElement('input');
  teethInput.id = 'comp-edit-teeth';
  teethInput.type = 'number';
  teethInput.min = isPinion ? '8' : '8';
  teethInput.max = isPinion ? '80' : '120';
  teethInput.step = '1';
  teethInput.value = String(comp.teeth);
  teethInput.dataset.original = String(comp.teeth);
  teethLabel.append(teethInput);
  form.append(teethLabel);

  // Module
  const modLabel = document.createElement('label');
  modLabel.innerHTML = 'Module (m) <span class="unit">mm</span>';
  const modInput = document.createElement('input');
  modInput.id = 'comp-edit-module';
  modInput.type = 'number';
  modInput.min = '0.5';
  modInput.max = '6.0';
  modInput.step = '0.1';
  modInput.value = String(req.module_mm);
  modInput.dataset.original = String(req.module_mm);
  modLabel.append(modInput);
  form.append(modLabel);

  // Face width
  const fwLabel = document.createElement('label');
  fwLabel.innerHTML = 'Face width (b) <span class="unit">mm</span>';
  const fwInput = document.createElement('input');
  fwInput.id = 'comp-edit-width';
  fwInput.type = 'number';
  fwInput.min = '2';
  fwInput.max = '60';
  fwInput.step = '1';
  fwInput.value = String(req.face_width_mm);
  fwInput.dataset.original = String(req.face_width_mm);
  fwLabel.append(fwInput);
  form.append(fwLabel);

  // Pressure angle
  const paLabel = document.createElement('label');
  paLabel.innerHTML = 'Pressure angle (??) <span class="unit">deg</span>';
  const paInput = document.createElement('input');
  paInput.id = 'comp-edit-pa';
  paInput.type = 'number';
  paInput.min = '14';
  paInput.max = '30';
  paInput.step = '0.5';
  paInput.value = String(req.pressure_angle_deg ?? 20);
  paInput.dataset.original = String(req.pressure_angle_deg ?? 20);
  paLabel.append(paInput);
  form.append(paLabel);

  // Optional Bore diameter
  const boreLabel = document.createElement('label');
  boreLabel.innerHTML = 'Bore diameter (d_bore) <span class="unit">mm (optional)</span>';
  const boreInput = document.createElement('input');
  boreInput.id = 'comp-edit-bore';
  boreInput.type = 'number';
  boreInput.min = '3';
  boreInput.max = '50';
  boreInput.step = '0.5';
  boreInput.value = req.bore_diameter_mm !== null && req.bore_diameter_mm !== undefined ? String(req.bore_diameter_mm) : '';
  boreInput.dataset.original = boreInput.value;
  boreInput.placeholder = 'Automatic bore derivation';
  boreLabel.append(boreInput);
  form.append(boreLabel);

  container.append(form);

  // Read-only derived values block
  const derivedBlock = document.createElement('div');
  derivedBlock.className = 'component-derived-props';
  derivedBlock.id = 'comp-derived-props';
  const d_p = compDerived.pitch_diameter_mm ? compDerived.pitch_diameter_mm.toFixed(2) : (req.module_mm * comp.teeth).toFixed(2);
  const d_a = compDerived.outer_diameter_mm ? compDerived.outer_diameter_mm.toFixed(2) : (req.module_mm * (comp.teeth + 2)).toFixed(2);
  const d_f = compDerived.root_diameter_mm ? compDerived.root_diameter_mm.toFixed(2) : (req.module_mm * (comp.teeth - 2.5)).toFixed(2);
  const d_b = compDerived.base_diameter_mm ? compDerived.base_diameter_mm.toFixed(2) : (req.module_mm * comp.teeth * Math.cos(Math.PI * (req.pressure_angle_deg ?? 20) / 180)).toFixed(2);
  const sigma_b = compDerived.bending_stress_MPa ? `${compDerived.bending_stress_MPa.toFixed(1)} MPa` : 'N/A';
  const lewis_y = compDerived.lewis_form_factor ? compDerived.lewis_form_factor.toFixed(4) : 'N/A';
  derivedBlock.innerHTML = `<strong>Derived Component Geometry (R${project.revision})</strong><br/>
??? Pitch diameter d_p: ${d_p} mm<br/>
??? Tip diameter d_a: ${d_a} mm<br/>
??? Root diameter d_f: ${d_f} mm<br/>
??? Base diameter d_b: ${d_b} mm<br/>
??? Lewis bending stress ??_b: ${sigma_b} (Y = ${lewis_y})`;
  container.append(derivedBlock);

  // Action buttons
  const actions = document.createElement('div');
  actions.className = 'component-editor-actions';

  const previewBtn = document.createElement('button');
  previewBtn.id = 'btn-preview-component-edit';
  previewBtn.type = 'button';
  previewBtn.textContent = 'Preview change impact';
  previewBtn.onclick = () => runComponentPreview(componentId);

  const applyBtn = document.createElement('button');
  applyBtn.id = 'btn-apply-component-edit';
  applyBtn.type = 'button';
  applyBtn.className = 'primary';
  applyBtn.textContent = 'Accept modification ???';
  applyBtn.disabled = true;
  applyBtn.onclick = () => runComponentApply(componentId);

  const resetBtn = document.createElement('button');
  resetBtn.id = 'btn-reset-component-edit';
  resetBtn.type = 'button';
  resetBtn.textContent = 'Reset';
  resetBtn.onclick = () => {
    teethInput.value = teethInput.dataset.original;
    modInput.value = modInput.dataset.original;
    fwInput.value = fwInput.dataset.original;
    paInput.value = paInput.dataset.original;
    boreInput.value = boreInput.dataset.original;
    activePreview = null;
    applyBtn.disabled = true;
    badge.className = 'lifecycle-badge lifecycle-draft';
    badge.textContent = 'STATUS: DRAFT (EDITING)';
    const previewContainer = byId('component-impact-preview');
    if (previewContainer) previewContainer.replaceChildren();
  };

  const deselectBtn = document.createElement('button');
  deselectBtn.id = 'btn-deselect-component';
  deselectBtn.type = 'button';
  deselectBtn.textContent = 'Deselect';
  deselectBtn.onclick = () => setSelected(null);

  actions.append(previewBtn, applyBtn, resetBtn, deselectBtn);
  container.append(actions);

  // Impact preview container
  const impactContainer = document.createElement('div');
  impactContainer.id = 'component-impact-preview';
  container.append(impactContainer);
}

const mechanicalComponentFields = {
  baseplate: ['baseplate_length_mm', 'baseplate_width_mm', 'baseplate_thickness_mm'],
  pillow_left: ['housing_center_height_mm', 'housing_width_mm', 'shaft_diameter_mm'],
  pillow_right: ['housing_center_height_mm', 'housing_width_mm', 'shaft_diameter_mm'],
  shaft: ['shaft_diameter_mm', 'shaft_length_mm', 'transmitted_torque_Nm'],
  coupling: ['coupling_outer_diameter_mm', 'coupling_length_mm', 'shaft_diameter_mm'],
  fasteners: ['fastener_diameter_mm'],
};
const mechanicalFieldBounds = {
  baseplate_length_mm: [80, 1000, 5], baseplate_width_mm: [50, 600, 5], baseplate_thickness_mm: [4, 80, 1],
  housing_center_height_mm: [20, 300, 2], housing_width_mm: [16, 200, 2], shaft_diameter_mm: [8, 120, 1],
  shaft_length_mm: [80, 1200, 10], transmitted_torque_Nm: [0.1, 50000, 1], coupling_outer_diameter_mm: [20, 250, 2],
  coupling_length_mm: [12, 150, 2], fastener_diameter_mm: [4, 30, 1],
};
function renderMechanicalComponentEditor(container, title, subtitle, componentId) {
  const component = project.components?.find((item) => item.id === componentId);
  const fields = mechanicalComponentFields[componentId];
  if (!component || !fields) {
    if (title) title.textContent = 'Component parameter editor';
    if (subtitle) subtitle.textContent = `${String(componentId).toUpperCase()} ?? INSPECTION ONLY`;
    container.replaceChildren(textElement('p', 'This component is identified and selectable, but has no supported editable source parameters.', 'assembly-evidence'));
    return;
  }
  if (title) title.textContent = `${component.name} parameter editor`;
  if (subtitle) subtitle.textContent = `${componentId.toUpperCase()} ?? REVISION ${project.revision}`;
  container.replaceChildren();
  const badge = textElement('div', 'STATUS: DRAFT (EDITING)', 'lifecycle-badge lifecycle-draft');
  badge.id = 'component-lifecycle-badge';
  container.append(badge);
  const form = document.createElement('form');
  form.id = 'component-edit-form';
  form.onsubmit = (event) => event.preventDefault();
  for (const name of fields) {
    const [minimum, maximum, step] = mechanicalFieldBounds[name];
    const label = document.createElement('label');
    label.textContent = `${name.replaceAll('_', ' ')}${name.endsWith('_Nm') ? ' (N??m)' : ' (mm)'}`;
    const input = document.createElement('input');
    input.type = 'number';
    input.min = String(minimum);
    input.max = String(maximum);
    input.step = String(step);
    input.value = String(project.requirements[name]);
    input.dataset.original = input.value;
    input.dataset.mechanicalParameter = name;
    input.setAttribute('aria-label', name.replaceAll('_', ' '));
    label.append(input);
    form.append(label);
  }
  container.append(form);
  container.append(textElement('p', `Canonical inputs: ${fields.join(', ')}. Geometry is rebuilt from the committed requirements; mounting relationships are generated placements, not solver-enforced mates.`, 'assembly-evidence'));
  const actions = document.createElement('div');
  actions.className = 'component-editor-actions';
  for (const [id, label, handler] of [
    ['btn-preview-component-edit', 'Preview change impact', () => runComponentPreview(componentId)],
    ['btn-apply-component-edit', 'Accept modification', () => runComponentApply(componentId)],
    ['btn-reset-component-edit', 'Reset', () => {
      for (const input of form.querySelectorAll('input')) input.value = input.dataset.original;
      activePreview = null;
      const apply = byId('btn-apply-component-edit');
      if (apply) apply.disabled = true;
      badge.className = 'lifecycle-badge lifecycle-draft';
      badge.textContent = 'STATUS: DRAFT (EDITING)';
      byId('component-impact-preview')?.replaceChildren();
    }],
    ['btn-deselect-component', 'Deselect', () => setSelected(null)],
  ]) {
    const button = document.createElement('button');
    button.id = id;
    button.type = 'button';
    button.textContent = label;
    button.onclick = handler;
    if (id === 'btn-apply-component-edit') { button.className = 'primary'; button.disabled = true; }
    actions.append(button);
  }
  container.append(actions);
  const impact = document.createElement('div');
  impact.id = 'component-impact-preview';
  container.append(impact);
}

async function runComponentPreview(componentId) {
  if (validatingPreview || applying || !project) return;
  const teethInput = byId('comp-edit-teeth');
  const modInput = byId('comp-edit-module');
  const fwInput = byId('comp-edit-width');
  const paInput = byId('comp-edit-pa');
  const boreInput = byId('comp-edit-bore');
  const badge = byId('component-lifecycle-badge');
  const previewContainer = byId('component-impact-preview');
  const applyBtn = byId('btn-apply-component-edit');
  if ((project.family !== 'mechanical_assembly' && !teethInput) || !previewContainer) return;

  const params = {};
  if (project.family === 'mechanical_assembly') {
    for (const input of document.querySelectorAll('#component-edit-form input[data-mechanical-parameter]')) {
      if (input.value !== input.dataset.original && input.value.trim()) params[input.dataset.mechanicalParameter] = Number(input.value);
    }
  } else {
    if (teethInput?.value !== teethInput?.dataset.original) params.teeth = Number(teethInput.value);
    if (modInput?.value !== modInput?.dataset.original) params.module_mm = Number(modInput.value);
    if (fwInput?.value !== fwInput?.dataset.original) params.face_width_mm = Number(fwInput.value);
    if (paInput?.value !== paInput?.dataset.original) params.pressure_angle_deg = Number(paInput.value);
    if (boreInput?.value !== boreInput?.dataset.original) {
      if (boreInput.value.trim()) params.bore_diameter_mm = Number(boreInput.value);
    }
  }

  if (Object.keys(params).length === 0) {
    previewContainer.replaceChildren(textElement('p', 'No parameter values have been changed from the current revision.', 'assembly-evidence'));
    if (badge) { badge.className = 'lifecycle-badge lifecycle-draft'; badge.textContent = 'STATUS: DRAFT (UNCHANGED)'; }
    if (applyBtn) applyBtn.disabled = true;
    return;
  }

  validatingPreview = true;
  previewContainer.replaceChildren(textElement('p', 'Calculating change impact and validating engineering constraints???'));
  if (badge) { badge.className = 'lifecycle-badge lifecycle-draft'; badge.textContent = 'STATUS: VALIDATING???'; }

  try {
    const res = await request('/project/component-edit/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        component_id: componentId,
        expected_revision: project.revision,
        parameters: params,
      }),
    });

    if (disposed) return;
    activePreview = res;

    if (!res.valid) {
      if (badge) { badge.className = 'lifecycle-badge lifecycle-invalid'; badge.textContent = 'STATUS: INVALID PROPOSAL'; }
      if (applyBtn) applyBtn.disabled = true;
      previewContainer.replaceChildren();
      const errBox = document.createElement('div');
      errBox.className = 'error';
      errBox.innerHTML = `<strong>Modification Rejected:</strong><br/>${res.errors.join('<br/>')}`;
      previewContainer.append(errBox);
      return;
    }

    if (badge) { badge.className = 'lifecycle-badge lifecycle-validated'; badge.textContent = 'STATUS: VALIDATED (READY TO ACCEPT)'; }
    if (applyBtn) applyBtn.disabled = false;

    previewContainer.replaceChildren();

    const impactHeader = document.createElement('h4');
    impactHeader.style.margin = '12px 0 6px';
    impactHeader.textContent = `Downstream Change Impact Preview (Target: R${res.target_revision})`;
    previewContainer.append(impactHeader);

    if (res.dependent_changes?.length) {
      const table = document.createElement('table');
      table.className = 'impact-table';
      table.innerHTML = `<thead><tr><th>Parameter</th><th>Current (R${res.current_revision})</th><th>Proposed (R${res.target_revision})</th><th>Change</th></tr></thead><tbody></tbody>`;
      const tbody = table.querySelector('tbody');
      for (const item of res.dependent_changes) {
        const deltaStr = item.delta > 0 ? `+${item.delta.toFixed(2)}` : item.delta.toFixed(2);
        const deltaClass = item.delta > 0 ? 'delta-pos' : 'delta-neg';
        const row = document.createElement('tr');
        row.innerHTML = `<td><strong>${item.label}</strong></td><td>${item.formatted_current} ${item.unit}</td><td>${item.formatted_proposed} ${item.unit}</td><td class="${deltaClass}">${deltaStr} ${item.unit}</td>`;
        tbody.append(row);
      }
      previewContainer.append(table);
    }

    if (Array.isArray(res.affected_components)) {
      const impact = res.affected_components.length
        ? `CAD components to regenerate: ${res.affected_components.join(', ')}.`
        : 'This parameter changes calculations only; component geometry is unchanged.';
      previewContainer.append(textElement('p', impact, 'assembly-evidence'));
    }

    if (Array.isArray(res.dependent_interface_diagnostics)) {
      const heading = document.createElement('h4');
      heading.textContent = 'Dependent interface diagnostics';
      previewContainer.append(heading);
      for (const item of res.dependent_interface_diagnostics) {
        const state = String(item.state || 'UNKNOWN').toLowerCase();
        previewContainer.append(textElement('p', `${item.component_id} ?? ${item.interface}: ${item.state}. Bore ${item.bore_diameter_mm} mm; required ${item.required_minimum_mm} mm. ${item.reference}`, `assembly-evidence status ${state}`));
      }
      if (Array.isArray(res.regeneration_on_approval)) {
        previewContainer.append(textElement('p', `On approval: ${res.regeneration_on_approval.join(', ')}.`, 'assembly-evidence'));
      }
    }

    if (res.meshing_note) {
      const noteP = document.createElement('p');
      noteP.style.marginTop = '8px';
      noteP.style.fontSize = '12px';
      noteP.style.color = '#344b5c';
      noteP.innerHTML = `<strong>Assembly Kinematics:</strong> ${res.meshing_note}`;
      previewContainer.append(noteP);
    }

    if (res.stale_artifacts?.length) {
      const staleP = document.createElement('p');
      staleP.style.marginTop = '6px';
      staleP.style.fontSize = '12px';
      staleP.style.color = '#805714';
      staleP.innerHTML = `<strong>Artifact Staleness:</strong> Committing will mark ${res.stale_artifacts.length} existing artifact(s) stale (${res.stale_artifacts.slice(0, 3).join(', ')}${res.stale_artifacts.length > 3 ? '???' : ''}). Fresh exports will be generated on request for R${res.target_revision}.`;
      previewContainer.append(staleP);
    }

  } catch (error) {
    if (disposed) return;
    if (badge) { badge.className = 'lifecycle-badge lifecycle-invalid'; badge.textContent = 'STATUS: ERROR'; }
    if (applyBtn) applyBtn.disabled = true;
    previewContainer.replaceChildren(textElement('p', `Preview failed: ${error.message}`, 'error'));
  } finally {
    validatingPreview = false;
  }
}

async function runComponentApply(componentId) {
  if (applying || !project || !activePreview || !activePreview.valid) return;
  applying = true;
  const previousRevision = project.revision;
  const badge = byId('component-lifecycle-badge');
  const previewContainer = byId('component-impact-preview');
  const applyBtn = byId('btn-apply-component-edit');

  if (applyBtn) applyBtn.disabled = true;
  if (badge) { badge.className = 'lifecycle-badge lifecycle-draft'; badge.textContent = 'STATUS: ACCEPTED (COMMITTING???)'; }
  setGeometryStatus('loading', `COMPONENT EDIT IN PROGRESS ?? REGENERATING CAD FOR REVISION ${previousRevision + 1}`);
  setLoading(`Regenerating CAD assembly and recalculating engineering quantities for Revision ${previousRevision + 1}???`);

  try {
    const params = {};
    for (const change of activePreview.parameter_changes) {
      if (change.changed) params[change.parameter] = change.proposed_value;
    }

    const result = await request('/project/component-edit/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        component_id: componentId,
        expected_revision: previousRevision,
        parameters: params,
      }),
    });

    if (disposed) return;
    if (result.revision <= previousRevision) throw new Error('Server response did not advance the committed revision.');

    project = result;
    activePreview = null;
    fill();
    await build();
    loadArtifacts(project.revision);

    if (badge) { badge.className = 'lifecycle-badge lifecycle-regenerated'; badge.textContent = `STATUS: REGENERATED (COMMITTED R${project.revision})`; }
    const summary = result.modification_summary;
    if (previewContainer && summary) {
      previewContainer.replaceChildren();
      const successBox = document.createElement('div');
      successBox.style.padding = '10px';
      successBox.style.marginTop = '10px';
      successBox.style.background = '#eef8fc';
      successBox.style.border = '1px solid #bce1f0';
      successBox.style.borderRadius = '3px';
      successBox.innerHTML = `<strong>Revision ${result.revision} committed!</strong><br/>
??? Component: <code>${summary.component_id}</code> updated.<br/>
??? Regenerated CAD components: ${summary.regenerated_components.join(', ')}.<br/>
??? Prior artifacts (${summary.stale_artifacts.length}) marked stale.<br/>
??? Use export links to generate current R${result.revision} drawings, BOM, and CAD models.`;
      previewContainer.append(successBox);
    }

    // Keep the modified component selected so its new parameters are immediately visible
    setSelected(componentId);

  } catch (error) {
    if (disposed) return;
    if (badge) { badge.className = 'lifecycle-badge lifecycle-invalid'; badge.textContent = 'STATUS: COMMIT FAILED'; }
    if (previewContainer) previewContainer.replaceChildren(textElement('p', `Modification failed: ${error.message}`, 'error'));
  } finally {
    applying = false;
    setLoading(null);
    if (!disposed) fill();
  }
}

function renderAssemblyInspector() {
  const panel = byId('assembly-inspector');
  const model = project?.assembly_verification;
  if (!panel) return;
  panel.replaceChildren(textElement('h3', 'Assembly relationships'));
  if (!model) {
    panel.append(textElement('p', 'Assembly relationship evidence is unavailable for this response.', 'assembly-evidence'));
    return;
  }
  const sameRevision = model.revision === project.revision && model.geometry_revision === project.revision;
  panel.append(textElement('p', `${model.assembly_id} ?? ${model.family_id} ?? ${model.overall_state} ?? design R${model.revision} / geometry R${model.geometry_revision}${sameRevision ? '' : ' ?? STALE EVIDENCE'}`, sameRevision ? 'assembly-evidence' : 'error'));
  const selected = model.components.find((component) => component.id === selectedId);
  if (selected) {
    panel.append(textElement('strong', `${selected.id} ?? parent ${selected.parent_id}`));
    panel.append(textElement('p', `Placement: ${JSON.stringify(selected.placement)} ?? bounds: ${selected.bounds_mm.join(' ?? ')} mm ?? valid solid: ${selected.geometry_valid} ?? volume: ${selected.volume_mm3.toPrecision(5)} mm??`));
    panel.append(textElement('p', `Canonical parameter dependencies: ${selected.parameter_refs.join(', ') || 'none'}`, 'assembly-evidence'));
    if (project?.family === 'spur_gear_pair' && project?.derived?.components) {
      const compData = project.derived.components.find((c) => c.id === selected.id);
      if (compData) {
        panel.append(textElement('p', `Parametric: ${compData.teeth} teeth ?? Pitch d_p = ${compData.pitch_diameter_mm.toFixed(2)} mm ?? Tip d_a = ${compData.outer_diameter_mm.toFixed(2)} mm ?? Root d_f = ${compData.root_diameter_mm.toFixed(2)} mm ?? Lewis \u03c3_b = ${compData.bending_stress_MPa ? compData.bending_stress_MPa.toFixed(1) + ' MPa' : 'N/A'}`));
      }
    }
  } else if (selectedId) {
    panel.append(textElement('p', `No assembly component record matches selected component ${selectedId}.`, 'error'));
  } else {
    panel.append(textElement('p', 'Select a component to filter this assembly evidence. Showing all checks for the current revision.', 'assembly-evidence'));
  }
  const relationships = model.relationships.filter((item) => !selected || item.component_ids.includes(selected.id));
  panel.append(textElement('strong', 'Relationships'));
  const relationList = document.createElement('ul');
  for (const relationship of relationships) relationList.append(textElement('li', `${relationship.id} ?? ${relationship.verification_state} ?? ${relationship.description}`));
  if (!relationships.length) relationList.append(textElement('li', 'No relationship references this component.'));
  panel.append(relationList);
  const checks = model.checks.filter((item) => !selected || item.component_ids.includes(selected.id));
  panel.append(textElement('strong', 'Evidence checks'));
  const checkList = document.createElement('ul');
  for (const check of checks) {
    const expected = Object.keys(check.expected || {}).length ? ` ?? expected ${JSON.stringify(check.expected)}` : '';
    const observed = Object.keys(check.observed || {}).length ? ` ?? observed ${JSON.stringify(check.observed)}` : '';
    const evidence = check.evidence?.length ? ` ?? ${check.evidence.join(' ')}` : '';
    const limitations = check.limitations?.length ? ` ?? Limits: ${check.limitations.join(' ')}` : '';
    checkList.append(textElement('li', `${check.id} ?? ${check.state} ?? R${check.revision}/G${check.geometry_revision} ?? ${check.rule}${expected}${observed}${evidence}${limitations}`));
  }
  panel.append(checkList);
}

function disposeMeshes() {
  for (const mesh of Object.values(meshes)) {
    scene?.remove(mesh);
    mesh.geometry.dispose();
    mesh.material.dispose();
  }
  meshes = {};
  hoveredId = null;
  const tooltip = byId('viewport-tooltip');
  if (tooltip) tooltip.hidden = true;
}

function setGeometryStatus(state, label) {
  required('geometry-state').textContent = label;
  const signal = required('geometry-signal');
  signal.className = `signal signal-${state}`;
}

async function refreshAfterStaleGeometry(sequence) {
  const latest = await request('/project');
  if (sequence !== buildSequence || latest.revision <= project.revision) return false;
  project = latest;
  fill();
  build();
  loadArtifacts(project.revision);
  return true;
}

async function build() {
  if (!project || !scene || slmCadActive) return;
  const revision = project.revision;
  const sequence = ++buildSequence;
  geometryAbortController?.abort();
  geometryAbortController = new AbortController();
  disposeMeshes();
  const parts = project.derived?.components || project.components || [];
  let refreshingStale = false;
  required('geometry-rev').textContent = `LOADING COMMITTED REVISION ${revision}`;
  setGeometryStatus('loading', 'LOADING GEOMETRY');
  setLoading(`Loading CAD geometry for committed revision ${revision}???`);
  const errors = [];
  const outcomes = await loadComponentSet(parts, revision, {
    api,
    signal: geometryAbortController.signal,
    onGeometry(component, geometry) {
      if (sequence !== buildSequence || project.revision !== revision) { geometry.dispose(); return; }
      const material = new THREE.MeshStandardMaterial({
        color: component.id === 'pinion' ? '#00a8c7' : '#9cabb5',
        metalness: 0.56,
        roughness: 0.37,
      });
      const mesh = new THREE.Mesh(geometry, material);
      mesh.scale.setScalar(VIEWER_UNITS_PER_MM);
      mesh.userData = { id: component.id, revision, units: 'mm' };
      mesh.visible = visibilityById[component.id] !== false;
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      if (exploded) {
        const offset = getExplodedOffset(component.id);
        mesh.position.set(offset[0], offset[1], offset[2]);
      }
      scene.add(mesh);
      meshes[component.id] = mesh;
      if (selectedId === component.id) setSelected(selectedId);
    },
    onError(component, error) {
      if (sequence !== buildSequence || project.revision !== revision) return;
      if (geometryAbortController?.signal.aborted || error?.name === 'AbortError') return;
      if (error instanceof MeshLoadError && error.stale) {
        refreshingStale = true;
        console.warn(`Stale ${component.id} geometry response for revision ${revision}; API is at revision ${error.currentRevision}.`);
        return;
      }
      const message = error instanceof Error ? error.message : 'Unknown geometry error.';
      errors.push(`${component.name}: ${message}`);
      console.error(`Geometry load failed for ${component.id} at revision ${revision}.`, error);
    },
  });
  if (sequence !== buildSequence || project.revision !== revision) return;
  if (refreshingStale) {
    try {
      if (await refreshAfterStaleGeometry(sequence)) return;
      errors.push(`The API rejected revision ${revision}, but did not report a newer committed design. Reload the Studio and retry.`);
    } catch (error) {
      errors.push(`The design changed while geometry was loading. Refresh the project: ${error.message}`);
    }
  }
  const loaded = outcomes.filter(Boolean).length;
  required('geometry-errors').replaceChildren(...errors.map((message) => textElement('p', message)));
  required('geometry-errors').hidden = errors.length === 0;
  if (errors.length) {
    const summary = loaded ? `${loaded} of ${parts.length} component meshes loaded; see component details.` : 'No component geometry loaded; see component details.';
    setLoading(summary, true);
    setGeometryStatus('error', `${loaded}/${parts.length} COMPONENT MESHES ?? ERROR`);
  } else {
    setLoading('');
    setGeometryStatus('ready', `${loaded} COMPONENT MESHES ?? REVISION ${revision}`);
  }
  required('geometry-rev').textContent = `COMMITTED REVISION ${revision}`;
  fitView();
}

function textElement(tag, text, className) {
  const element = document.createElement(tag);
  element.textContent = text;
  if (className) element.className = className;
  return element;
}

const specificationInputs = {
  pinion_teeth: { label: 'Input pinion teeth', min: 8, max: 80, step: 1 },
  gear_teeth: { label: 'Driven gear teeth', min: 8, max: 120, step: 1 },
  module_mm: { label: 'Module', min: 0.5, max: 6, step: 0.1 },
  pressure_angle_deg: { label: 'Pressure angle', min: 14, max: 30, step: 0.5 },
  face_width_mm: { label: 'Face width', min: 2, max: 60, step: 0.1 },
  input_torque_Nm: { label: 'Input torque', min: 0.000001, step: 'any' },
  input_speed_rpm: { label: 'Input speed', min: 0.000001, step: 'any' },
  occupant_capacity: { label: 'Seating capacity', min: 1, max: 12, step: 1 },
  overall_length_mm: { label: 'Overall length', min: 1500, max: 12000, step: 10 },
  overall_width_mm: { label: 'Overall width', min: 800, max: 4000, step: 10 },
  target_range_km: { label: 'Target range', min: 1, max: 3000, step: 1 },
  body_height_mm: { label: 'Body height', min: 900, max: 3000, step: 10 },
  wheelbase_mm: { label: 'Wheelbase', min: 1000, max: 8000, step: 10 },
  front_track_mm: { label: 'Front track', min: 800, max: 3000, step: 10 },
  rear_track_mm: { label: 'Rear track', min: 800, max: 3000, step: 10 },
  tire_outer_diameter_mm: { label: 'Tire outside diameter', min: 300, max: 1500, step: 5 },
  tire_width_mm: { label: 'Tire section width', min: 100, max: 600, step: 5 },
  ground_clearance_mm: { label: 'Ground clearance', min: 50, max: 500, step: 5 },
  frame_rail_width_mm: { label: 'Frame rail width', min: 20, max: 300, step: 5 },
  frame_rail_height_mm: { label: 'Frame rail height', min: 20, max: 400, step: 5 },
  body_width_mm: { label: 'Body envelope width', min: 800, max: 4000, step: 10 },
  body_length_mm: { label: 'Body envelope length', min: 1000, max: 12000, step: 10 },
};
const gearSpecificationFields = ['pinion_teeth', 'gear_teeth', 'module_mm', 'pressure_angle_deg', 'face_width_mm', 'input_torque_Nm', 'input_speed_rpm'];
const vehicleSpecificationFields = ['overall_length_mm','overall_width_mm','occupant_capacity','target_range_km','body_height_mm','wheelbase_mm','front_track_mm','rear_track_mm','tire_outer_diameter_mm','tire_width_mm','ground_clearance_mm','frame_rail_width_mm','frame_rail_height_mm','body_width_mm','body_length_mm'];

function renderVehicleEditor() {
  const panel=required('vehicle-editor');
  const fields=required('vehicle-edit-fields');
  fields.replaceChildren();
  const definitions=project?.editable_parameters || {};
  for (const [name,definition] of Object.entries(definitions)) {
    const label=document.createElement('label');
    label.htmlFor=`ev-edit-${name}`;
    label.append(textElement('span',`${definition.label} (${definition.unit})`));
    const input=document.createElement('input');
    input.id=`ev-edit-${name}`;input.name=name;input.type='number';input.min=String(definition.min_exclusive);input.max=String(definition.max);input.step=String(definition.step);input.value=String(definition.value);input.dataset.original=String(definition.value);
    input.disabled=applying;
    label.append(input);
    const source=textElement('small',`${definition.source} ?? >${definition.min_exclusive} and ???${definition.max} ${definition.unit} ?? updates ${definition.dependencies.join(', ')}`);
    label.append(source);
    fields.append(label);
  }
  panel.hidden=Object.keys(definitions).length===0;
  required('vehicle-apply').disabled=applying;
  required('vehicle-edit-revision').textContent=`CURRENT REVISION ${project.revision}`;
  required('vehicle-edit-status').textContent='Only geometry parameters supported by the generator are editable here.';
}

async function applyVehicleEdits() {
  if (applying || project?.family!=='electric_vehicle') return;
  const inputs=[...required('vehicle-edit-fields').querySelectorAll('input')];
  const changes={};
  for (const input of inputs) {
    if (input.value===input.dataset.original) continue;
    const value=Number(input.value);
    if (!input.value.trim() || !Number.isFinite(value) || value<=input.min || value>input.max) {
      required('vehicle-edit-status').textContent=`Invalid ${input.name}: enter a finite value above ${input.min} and at or below ${input.max} mm.`;
      input.focus();return;
    }
    changes[input.name]=value;
  }
  if (!Object.keys(changes).length) {
    required('vehicle-edit-status').textContent='Change at least one parameter before regenerating.';return;
  }
  applying=true;
  const previousRevision=project.revision;
  const button=required('vehicle-apply');button.disabled=true;
  for (const input of inputs) input.disabled=true;
  required('vehicle-edit-status').textContent=`Regenerating and validating CAD from revision ${previousRevision}???`;
  setGeometryStatus('loading',`EV EDIT IN PROGRESS ?? SHOWING REVISION ${previousRevision}`);
  try {
    const result=await request('/project/vehicle',{method:'PATCH',headers:{'content-type':'application/json'},body:JSON.stringify({...changes,expected_revision:previousRevision})});
    if (disposed) return;
    if (result.revision<=previousRevision) throw new Error('Server did not advance the committed revision.');
    project=result;fill();build();loadArtifacts(project.revision);
    const propagated=Object.values(result.edit_result?.propagated_parameters||{}).flat();
    required('vehicle-edit-status').textContent=`Revision ${result.revision} committed. Regenerated and validated ${result.edit_result.regenerated_components.length} components${propagated.length?`; dependent values: ${propagated.join(', ')}`:''}. ${result.edit_result.artifacts_stale.length} prior artifacts are stale; export again to create current-revision files.`;
  } catch (error) {
    if (disposed) return;
    const conflict=error.status===409;
    try {
      const latest=await request('/project');
      if (disposed) return;
      project=latest;fill();build();loadArtifacts(project.revision);
    } catch { /* Keep the last canonical client snapshot if refresh is unavailable. */ }
    required('vehicle-edit-status').textContent=conflict
      ? `Revision conflict. The server rejected this edit; current revision ${project.revision} has been reloaded. Review the refreshed values and submit again. ${error.message}`
      : `Edit rejected; revision ${project.revision} remains active. ${error.message}`;
  } finally {
    applying=false;
    if (!disposed) {button.disabled=false;for (const input of required('vehicle-edit-fields').querySelectorAll('input')) input.disabled=false;}
  }
}

function specificationValues() {
  if (activeSpecification?.intent === 'SUPPORTED_ELECTRIC_VEHICLE') {
    const values = {};
    for (const name of vehicleSpecificationFields) {
      const input = required(`spec-${name}`);
      const definition = specificationInputs[name];
      const value = Number(input.value);
      if (!input.value.trim() || !Number.isFinite(value) || value < definition.min || value > definition.max || (definition.step === 1 && !Number.isInteger(value))) return null;
      values[name] = value;
    }
    values.propulsion_layout = 'rear_motor_rear_drive';
    return values;
  }
  if (activeSpecification?.intent !== 'SUPPORTED_SPUR_GEAR_PAIR') return null;
  const values = {};
  for (const name of gearSpecificationFields) {
    const inputSpec = specificationInputs[name];
    const input = required(`spec-${name}`);
    if (!input.value.trim()) return null;
    const value = Number(input.value);
    if (!Number.isFinite(value) || value < inputSpec.min || (inputSpec.max !== undefined && value > inputSpec.max)) return null;
    if (inputSpec.step === 1 && !Number.isInteger(value)) return null;
    values[name] = value;
  }
  return values;
}

function updateSpecificationCommitState() {
  if (!activeSpecification) return;
  const unresolvedList = byId('specification-unresolved-inputs');
  const unresolvedHeading = byId('specification-heading-unresolved-inputs');
  if (unresolvedList && unresolvedHeading) {
    const parameterQuestion = (question) => activeSpecification.parameters.some((item) =>
      question === `Provide ${item.name.replaceAll('_', ' ')}` || question === `Provide ${item.meaning.toLowerCase()}`);
    const unresolved = activeSpecification.unresolved_questions.filter((question) => !parameterQuestion(question));
    for (const parameter of activeSpecification.parameters) {
      const definition = specificationInputs[parameter.name];
      if (!definition) continue;
      const input = byId(`spec-${parameter.name}`);
      const value = Number(input?.value);
      const complete = Boolean(input?.value.trim()) && Number.isFinite(value) && value >= definition.min
        && (definition.max === undefined || value <= definition.max)
        && (definition.step !== 1 || Number.isInteger(value));
      if (!complete) unresolved.push(`Provide ${parameter.meaning.toLowerCase()}`);
    }
    unresolvedList.replaceChildren(...unresolved.map((item) => textElement('li', item)));
    unresolvedList.hidden = unresolved.length === 0;
    unresolvedHeading.hidden = unresolved.length === 0;
  }
  for (const parameter of activeSpecification.parameters) {
    const input = byId(`spec-${parameter.name}`);
    if (!input) continue;
    const meta = input.parentElement.querySelector('small');
    if (!meta) continue;
    const unchanged = (parameter.initial_value === null ? '' : String(parameter.initial_value)) === input.value;
    const entered = input.value.trim() ? Number(input.value) : null;
    if (entered !== null && Number.isFinite(entered)) {
      parameter.value = entered;
      parameter.source = unchanged ? parameter.initial_source : 'user-provided';
      parameter.status = unchanged ? parameter.initial_status : 'PROPOSED';
    } else if (entered === null) {
      parameter.value = null;
      parameter.source = 'missing';
      parameter.status = 'MISSING';
    }
    if (unchanged) {
      parameter.evidence = parameter.initial_evidence;
      parameter.source_span = parameter.initial_source_span;
    } else {
      parameter.evidence = null;
      parameter.source_span = null;
    }
    const evidenceNode = input.parentElement.querySelector('.spec-evidence');
    if (evidenceNode) evidenceNode.textContent = unchanged && parameter.evidence
      ? `Evidence: ???${parameter.evidence}???${parameter.source_span ? ` ?? prompt characters ${parameter.source_span.start}???${parameter.source_span.end}` : ''}`
      : unchanged ? '' : 'Original prompt evidence cleared; this value was edited during review.';
    meta.textContent = unchanged
      ? `${parameter.source.toUpperCase()} ?? ${parameter.status}`
      : input.value ? 'USER EDITED ?? REVIEW REQUIRED' : 'MISSING ?? REQUIRED';
  }
  if (activeSpecification.intent === 'SUPPORTED_SPUR_GEAR_PAIR') {
    const pinion = Number(byId('spec-pinion_teeth')?.value);
    const gear = Number(byId('spec-gear_teeth')?.value);
    const ratio = byId('spec-gear_ratio');
    if (ratio && Number.isInteger(pinion) && Number.isInteger(gear) && pinion > 0 && gear > 0) {
      ratio.textContent = `${(gear / pinion).toFixed(4)} ratio ?? derived from reviewed tooth counts`;
    } else if (ratio) ratio.textContent = 'Not available until both tooth counts are supplied';
    for (const connection of activeSpecification.connections) {
      const relation = byId(`spec-connection-${connection.id}`);
      if (relation) relation.textContent = `${connection.source_component} ??? ${connection.target_component} ?? ${connection.relationship} ?? ${Number.isInteger(pinion) && Number.isInteger(gear) && pinion > 0 && gear > 0 ? 'PROPOSED' : 'NEEDS_INPUT'} ?? refs: ${connection.parameter_refs.join(', ')}`;
    }
  }
  const button = byId('specification-commit');
  const readiness = byId('specification-readiness');
  if (!button || !readiness) return;
  const ready = ['SUPPORTED_SPUR_GEAR_PAIR','SUPPORTED_ELECTRIC_VEHICLE'].includes(activeSpecification.intent)
    && activeSpecification.conflicts.length === 0
    && specificationValues() !== null
    && !applying
    && !specificationCommitted;
  button.disabled = !ready;
  readiness.textContent = ready
    ? `${activeSpecification.completion_scope === 'PARTIAL_WITH_UNSUPPORTED_REQUESTS' ? 'Supported geometry only; unsupported requirements remain unresolved. ' : ''}Complete proposal ?? based on project revision ${specificationRevision}. Review the values, then commit explicitly.`
    : !['SUPPORTED_SPUR_GEAR_PAIR','SUPPORTED_ELECTRIC_VEHICLE'].includes(activeSpecification.intent)
      ? 'No supported design can be generated from this request.'
      : activeSpecification.conflicts.length
        ? 'Resolve the interpretation conflict in the request and interpret it again.'
        : 'Supply all required values within the listed ranges before committing.';
}

function renderSpecification(specification) {
  activeSpecification = specification;
  specificationRevision = project?.revision ?? null;
  specificationCommitted = false;
  const panel = required('specification-review');
  panel.replaceChildren();
  panel.hidden = false;
  panel.append(textElement('h3', 'Reviewable system specification'));
  panel.append(textElement('p', `Schema ${specification.schema_version} ?? ${specification.provider} ?? uncommitted proposal`, 'specification-meta'));
  panel.append(textElement('p', ['SUPPORTED_SPUR_GEAR_PAIR','SUPPORTED_ELECTRIC_VEHICLE'].includes(specification.intent)
    ? `Supported family: ${specification.family_id} ?? schema ${specification.family_schema_version}`
    : `${specification.system_name} ?? ${specification.generation_status}`, 'specification-family'));

  const parameterList = document.createElement('div');
  parameterList.className = 'specification-parameters';
  for (const parameter of specification.parameters) {
    parameter.initial_value = parameter.value;
    parameter.initial_source = parameter.source;
    parameter.initial_status = parameter.status;
    parameter.initial_evidence = parameter.evidence;
    parameter.initial_source_span = parameter.source_span;
    const definition = specificationInputs[parameter.name];
    const row = document.createElement('label');
    row.className = `specification-parameter${parameter.status === 'INVALID' ? ' spec-invalid' : ''}`;
    const header = document.createElement('div');
    header.style.cssText = 'display: flex; align-items: center; justify-content: space-between;';
    const labelSpan = textElement('span', `${parameter.meaning} ?? ${parameter.unit}`);
    const sourceClass = (parameter.status === 'CONTRADICTION' ? 'contradiction' : parameter.status === 'INVALID' ? 'invalid' : parameter.source === 'user-provided' ? 'explicit' : parameter.source === 'derived' ? 'derived' : parameter.source === 'assumed' ? 'assumed' : 'missing').toLowerCase();
    const pill = textElement('span', sourceClass.toUpperCase(), `grounding-pill ${sourceClass}`);
    header.append(labelSpan, pill);
    row.append(header);
    row.append(textElement('small', `${parameter.source.toUpperCase()} ?? ${parameter.status}`));
    if (definition && parameter.unit) {
      const input = document.createElement('input');
      input.id = `spec-${parameter.name}`;
      input.type = 'number';
      input.min = String(definition.min);
      if (definition.max !== undefined) input.max = String(definition.max);
      input.step = String(definition.step);
      input.value = parameter.value === null ? '' : String(parameter.value);
      input.placeholder = 'Required ?? not inferred';
      input.setAttribute('aria-label', `${parameter.meaning} in ${parameter.unit}`);
      input.addEventListener('input', updateSpecificationCommitState);
      row.append(input);
    } else {
      const output = textElement('output', parameter.value === null ? 'Not available until inputs are supplied' : `${parameter.value} ${parameter.unit}`);
      output.id = `spec-${parameter.name}`;
      row.append(output);
    }
    if (parameter.evidence || definition) {
      const evidence = textElement('small', parameter.evidence ? `Evidence: ???${parameter.evidence}???${parameter.source_span ? ` ?? prompt characters ${parameter.source_span.start}???${parameter.source_span.end}` : ''}` : '', 'spec-evidence');
      row.append(evidence);
    }
    if (parameter.derivation) {
      const derivation = textElement('small', `Derivation / Basis: ${parameter.derivation}`, 'spec-evidence');
      derivation.style.cssText = 'color: #0b69a3; display: block; margin-top: 2px;';
      row.append(derivation);
    } else if (parameter.source === 'assumed') {
      const assumption = textElement('small', 'Assumption: standard engineering default applied because omitted from prompt.', 'spec-evidence');
      assumption.style.cssText = 'color: #9c6800; display: block; margin-top: 2px;';
      row.append(assumption);
    }
    if (parameter.status === 'CONTRADICTION') {
      const contradiction = textElement('small', 'Contradiction: conflicting explicit values detected in prompt. Please clarify before committing.', 'spec-error');
      contradiction.style.cssText = 'color: #c81e1e; font-weight: bold; display: block; margin-top: 2px;';
      row.append(contradiction);
    }
    parameterList.append(row);
  }
  panel.append(parameterList);

  if (specification.components.length) {
    panel.append(textElement('h4', 'Proposed component structure'));
    const components = document.createElement('ul');
    for (const component of specification.components) {
      components.append(textElement('li', `${component.name} (${component.id}) ?? ${component.kind} ?? ${component.role} ?? parent: ${component.parent_id || 'none'} ?? parameters: ${component.parameter_refs.join(', ') || 'not assigned'} ?? ${component.status}${component.generator_available ? '' : ' ?? no geometry generator'}`));
    }
    panel.append(components);
    for (const connection of specification.connections) {
      const relation = textElement('p', `${connection.source_component} ??? ${connection.target_component} ?? ${connection.relationship} ?? ${connection.status} ?? refs: ${connection.parameter_refs.join(', ')}`);
      relation.id = `spec-connection-${connection.id}`;
      panel.append(relation);
    }
  }
  for (const [title, entries, className] of [
    ['Unresolved inputs', specification.unresolved_questions, 'spec-warning'],
    ['Conflicts', specification.conflicts, 'spec-error'],
    ['Input range issues', specification.validation_issues || [], 'spec-error'],
    ['Unsupported scope', specification.unsupported_requests, 'spec-warning'],
    ['Explicit assumptions', specification.assumptions, ''],
    ['Known limitations', specification.limitations, 'spec-warning'],
    ['Available artifacts after commit', specification.supported_artifacts, ''],
  ]) {
    if (!entries.length) continue;
    const sectionId = title.toLowerCase().replaceAll(/[^a-z0-9]+/g, '-');
    const heading = textElement('h4', title);
    heading.id = `specification-heading-${sectionId}`;
    panel.append(heading);
    const list = document.createElement('ul');
    if (title === 'Unresolved inputs') list.id = 'specification-unresolved-inputs';
    list.className = className;
    entries.forEach((entry) => list.append(textElement('li', entry)));
    panel.append(list);
  }
  panel.append(textElement('p', '', 'specification-readiness'));
  panel.lastChild.id = 'specification-readiness';
  const commit = textElement('button', 'Commit reviewed values as a new revision', 'specification-commit');
  commit.id = 'specification-commit';
  commit.type = 'button';
  commit.addEventListener('click', commitSpecification);
  panel.append(commit);
  updateSpecificationCommitState();
}

async function interpretSpecification() {
  if (applying) return;
  const text = required('request-text').value.trim();
  const status = required('intake-result');
  const button = required('parse-request');
  if (!text) {
    status.textContent = 'Enter a request before interpreting it.';
    return;
  }
  button.disabled = true;
  const sequence = ++specificationRequestSequence;
  status.textContent = 'Interpreting locally with deterministic patterns???';
  try {
    const specification = await request('/specifications/propose', {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ text }),
    });
    if (disposed || sequence !== specificationRequestSequence) return;
    renderSpecification(specification);
    status.textContent = 'Proposal generated locally. It has not changed the committed project.';
  } catch (error) {
    if (!disposed && sequence === specificationRequestSequence) status.textContent = `Could not interpret request: ${error.message}`;
  } finally {
    if (sequence === specificationRequestSequence) button.disabled = false;
  }
}

async function commitSpecification() {
  if (!activeSpecification || !project || !specificationValues()) return;
  const values = specificationValues();
  if (activeSpecification.intent === 'SUPPORTED_ELECTRIC_VEHICLE') {
    const provenance = {};
    const evidence = {};
    for (const parameter of activeSpecification.parameters) {
      if (parameter.value === null || parameter.name === 'propulsion_layout') continue;
      provenance[parameter.name] = parameter.source === 'user-provided' ? 'USER_PROVIDED' : 'ASSUMED';
      if (parameter.evidence) evidence[parameter.name] = parameter.evidence;
    }
    try {
      const committed = await request('/project/vehicle/generate', {
        method: 'POST', headers: {'content-type':'application/json'},
        body: JSON.stringify({...values, expected_revision:specificationRevision, provenance, evidence, source_prompt:activeSpecification.request}),
      });
      if (disposed) return;
      project = committed;
      fill();
      build();
      loadArtifacts(project.revision);
      specificationCommitted = true;
      required('intake-result').textContent = `Reviewed EV geometry committed as revision ${project.revision}; conceptual component solids are loading. ${activeSpecification.unsupported_requests.length ? 'Unsupported requested scope remains listed and was excluded.' : ''} Range and safety remain unresolved.`;
      byId('specification-commit').textContent = `Generated at revision ${project.revision}`;
      updateSpecificationCommitState();
    } catch (error) {
      required('error').textContent = error.message;
    }
    return;
  }
  for (const [field, inputId] of Object.entries({
    pinion_teeth: 'pinion', gear_teeth: 'gear', module_mm: 'module', pressure_angle_deg: 'pressure-angle', face_width_mm: 'width',
    input_torque_Nm: 'torque', input_speed_rpm: 'speed',
  })) required(inputId).value = String(values[field]);
  const requirementSources = Object.fromEntries(activeSpecification.parameters.map((item) => [item.name, item.source]));
  const requirementEvidence = Object.fromEntries(activeSpecification.parameters.filter((item) => item.evidence).map((item) => [item.name, item.evidence]));
  const committed = await applyChanges(values, specificationRevision, {
    source_prompt: activeSpecification.request,
    requirement_sources: requirementSources,
    requirement_evidence: requirementEvidence,
  });
  if (committed && !disposed) {
    specificationCommitted = true;
    required('intake-result').textContent = `Reviewed proposal committed as project revision ${project.revision}. Geometry and calculations are rebuilding from that revision.`;
    byId('specification-commit').textContent = `Committed as revision ${project.revision}`;
    updateSpecificationCommitState();
  }
}

function resetWorkspaceSelection() {
  selectedId = null;
  hoveredId = null;
  exploded = false;
  for (const k of Object.keys(visibilityById)) delete visibilityById[k];
  const exBtn = byId('explode-toggle');
  if (exBtn) {
    exBtn.setAttribute('aria-pressed', 'false');
    exBtn.textContent = 'EXPLODE';
  }
  const tip = byId('viewport-tooltip');
  if (tip) tip.hidden = true;
}

function configureExportControls(currentProject) {
  const revision = currentProject.revision;
  const base = '/api/v1';
  const routes = {
    step: `${base}/export/step?expected_revision=${revision}`,
    stl: `${base}/export/stl?expected_revision=${revision}`,
    'report.pdf': `${base}/report.pdf`,
    'project-drawing': `${base}/project/drawing.pdf?expected_revision=${revision}`,
    deliverables: `${base}/project/deliverables.zip?expected_revision=${revision}`,
    'gear-drawing': `${base}/gear/layout.pdf`,
    'gear-bom': `${base}/gear/bom.json`,
    drawing: `${base}/project/drawing.pdf?expected_revision=${revision}`,
    manifest: `${base}/vehicle/manifest.json`,
    bom: `${base}/vehicle/bom.json`,
  };
  for (const link of document.querySelectorAll('.exports > a[data-artifact]')) {
    const kind = link.dataset.artifact;
    const visible = ['step', 'stl', 'report.pdf', 'project-drawing', 'deliverables'].includes(kind)
      || (currentProject.family === 'spur_gear_pair' && ['gear-drawing', 'gear-bom'].includes(kind))
      || (currentProject.family === 'electric_vehicle' && ['manifest', 'bom'].includes(kind));
    link.hidden = !visible;
    if (visible) link.href = routes[kind];
  }
  const componentSelect = byId('component-export-select');
  if (!componentSelect) return;
  const priorSelection = componentSelect.value;
  const componentNames = new Map((currentProject.components || []).map((component) => [component.id, component.name]));
  const components = currentProject.assembly_verification?.components || [];
  componentSelect.replaceChildren();
  for (const component of components) {
    const option = document.createElement('option');
    option.value = component.id;
    option.textContent = componentNames.get(component.id) || component.id;
    componentSelect.append(option);
  }
  if (!components.length) {
    componentSelect.add(new Option('No exportable components', ''));
  } else if (components.some((component) => component.id === priorSelection)) {
    componentSelect.value = priorSelection;
  }
}

function fill() {
  if (!project) return;
  configureExportControls(project);
  if (gearComponentMarkup === null) gearComponentMarkup = required('components').innerHTML;
  const requirementInput = byId('request-text');
  if (requirementInput) {
    requirementInput.placeholder = project.family === 'electric_vehicle'
      ? 'Describe an electric vehicle package with seating capacity, overall length and width, and target range???'
      : project.family === 'mechanical_assembly'
        ? 'Describe a shaft and pillow-block assembly with shaft diameter and length, baseplate size, torque, radial load and speed???'
        : 'Describe an external spur gear pair with tooth counts, module, face width, input torque and speed???';
  }
  const errEl = byId('error');
  if (errEl) errEl.textContent = '';
  const requirements = project.requirements;
  const derived = project.derived;
  required('rev').textContent = `REVISION ${String(project.revision).padStart(2, '0')}`;
  required('result-rev').textContent = `REVISION ${String(project.revision).padStart(2, '0')}`;
  const switcherEl = byId('project-switcher');
  if (switcherEl && project.id) {
    const activeOpt = Array.from(switcherEl.options).find((o) => o.value === project.id);
    if (activeOpt) switcherEl.value = project.id;
  }
  const matSelEl = byId('material-select');
  if (matSelEl && project.material_id) {
    const matOpt = Array.from(matSelEl.options).find((o) => o.value === project.material_id);
    if (matOpt) matSelEl.value = project.material_id;
  }
  if (project.family === 'electric_vehicle') {
    const p = requirements;
    renderVehicleEditor();
    const components = required('components');
    components.replaceChildren(textElement('div','02','railhead'),textElement('b','Generated vehicle components'));
    const restoreBtn = textElement('button', 'Restore all components', 'text-button');
    restoreBtn.id = 'restore-visibility';
    restoreBtn.type = 'button';
    restoreBtn.style.cssText = 'margin-top: 2px; font-size: 12px; margin-bottom: 6px;';
    components.append(restoreBtn);

    const EV_SUBSYSTEMS = [
      { name: 'Chassis & Frame', ids: ['frame-rail-left', 'frame-rail-right', 'front-crossmember', 'rear-crossmember'] },
      { name: 'Powertrain & Energy', ids: ['battery-pack-envelope', 'traction-motor-envelope', 'inverter-envelope', 'reduction-drive-envelope'] },
      { name: 'Suspension, Wheels & Brakes', ids: ['front-axle-reference', 'rear-axle-reference', 'tire-front-left', 'rim-front-left', 'hub-front-left', 'brake-disc-front-left', 'suspension-link-front-left', 'tire-front-right', 'rim-front-right', 'hub-front-right', 'brake-disc-front-right', 'suspension-link-front-right', 'tire-rear-left', 'rim-rear-left', 'hub-rear-left', 'brake-disc-rear-left', 'suspension-link-rear-left', 'tire-rear-right', 'rim-rear-right', 'hub-rear-right', 'brake-disc-rear-right', 'suspension-link-rear-right'] },
      { name: 'Body & Envelopes', ids: ['body-envelope'] }
    ];
    const placedIds = new Set();
    for (const sub of EV_SUBSYSTEMS) {
      const matches = derived.components.filter((c) => sub.ids.includes(c.id));
      if (!matches.length) continue;
      const heading = document.createElement('div');
      heading.className = 'subsystem-heading';
      heading.textContent = sub.name;
      const count = document.createElement('span');
      count.textContent = `(${matches.length})`;
      heading.append(count);
      components.append(heading);
      for (const component of matches) {
        placedIds.add(component.id);
        const row = document.createElement('div');
        row.className = 'component';
        row.dataset.id = component.id;
        const select = textElement('button', component.name, 'component-select');
        select.type = 'button';
        select.dataset.id = component.id;
        select.setAttribute('aria-pressed', String(selectedId === component.id));
        const meta = textElement('small', `${component.family} ?? ${component.dimensions.length_mm.toFixed(0)} ?? ${component.dimensions.width_mm.toFixed(0)} ?? ${component.dimensions.height_mm.toFixed(0)} mm ?? ${component.status}${component.parameter_refs?.length ? ` ?? inputs: ${component.parameter_refs.join(', ')}` : ''}`);
        select.append(meta);
        const isolate = textElement('button', 'Isolate', 'isolate-btn');
        isolate.type = 'button';
        isolate.dataset.isolate = component.id;
        isolate.setAttribute('aria-label', `Isolate ${component.name}`);
        const eye = textElement('button', visibilityById[component.id] === false ? 'Hidden' : 'Visible', 'eye');
        eye.type = 'button';
        eye.dataset.visibility = component.id;
        eye.setAttribute('aria-pressed', String(visibilityById[component.id] !== false));
        eye.setAttribute('aria-label', `${visibilityById[component.id] === false ? 'Show' : 'Hide'} ${component.name}`);
        row.append(select, isolate, eye);
        components.append(row);
      }
    }
    const others = derived.components.filter((c) => !placedIds.has(c.id));
    if (others.length) {
      const heading = document.createElement('div');
      heading.className = 'subsystem-heading';
      heading.textContent = 'Other components';
      components.append(heading);
      for (const component of others) {
        const row = document.createElement('div');
        row.className = 'component';
        row.dataset.id = component.id;
        const select = textElement('button', component.name, 'component-select');
        select.type = 'button';
        select.dataset.id = component.id;
        select.setAttribute('aria-pressed', String(selectedId === component.id));
        const meta = textElement('small', `${component.family} ?? ${component.status}${component.parameter_refs?.length ? ` ?? inputs: ${component.parameter_refs.join(', ')}` : ''}`);
        select.append(meta);
        const isolate = textElement('button', 'Isolate', 'isolate-btn');
        isolate.type = 'button';
        isolate.dataset.isolate = component.id;
        isolate.setAttribute('aria-label', `Isolate ${component.name}`);
        const eye = textElement('button', visibilityById[component.id] === false ? 'Hidden' : 'Visible', 'eye');
        eye.type = 'button';
        eye.dataset.visibility = component.id;
        eye.setAttribute('aria-pressed', String(visibilityById[component.id] !== false));
        eye.setAttribute('aria-label', `${visibilityById[component.id] === false ? 'Show' : 'Hide'} ${component.name}`);
        row.append(select, isolate, eye);
        components.append(row);
      }
    }
    for (const id of ['pinion','gear','module','pressure-angle','width','torque','speed','apply']) { const el=byId(id); if (el) {el.hidden=true;if(el.tagName==='INPUT') el.parentElement.hidden=true;} }
    required('intro-title').textContent='Concept EV';
    required('family-label').textContent='ELECTRIC VEHICLE ?? SCHEMA 1.0';
    required('stage-title').textContent='CONCEPT EV ASSEMBLY';
    required('gear-label').textContent=`${p.occupant_capacity} occupants ?? ${p.overall_length_mm.value} ?? ${p.overall_width_mm.value} mm`;
    required('geometry-note').textContent='Conceptual packaging envelopes in millimetres. No structural, crash, safety, range, or manufacturing validation.';
    required('ratio').textContent=`${p.target_range_km.value} km target`;
    required('center').textContent=`Wheelbase ${p.wheelbase_mm.value.toFixed(0)} mm`;
    required('out-speed').textContent=`Tracks ${p.front_track_mm.value.toFixed(0)} / ${p.rear_track_mm.value.toFixed(0)} mm`;
    required('out-torque').textContent='Range UNRESOLVED';required('bore').textContent='Safety UNSUPPORTED';
    required('assumptions').textContent=project.assumptions.join(' ');
    required('rev').textContent=`REVISION ${String(project.revision).padStart(2,'0')}`;required('result-rev').textContent=`REVISION ${String(project.revision).padStart(2,'0')}`;
    for (const rowId of ['row-tangential-load', 'row-pinion-stress', 'row-gear-stress']) {
      const el = byId(rowId);
      if (el) el.hidden = true;
    }
    const checks=required('checks');checks.replaceChildren();
    for (const [name,item] of Object.entries(project.verification||{})) {
      const row=document.createElement('p');
      row.append(textElement('span','',`status ${String(item.state).toLowerCase()}`));
      row.append(textElement('span',`${name.replaceAll('_',' ')} ?? ${item.summary}`));
      row.append(textElement('b',item.state));
      if (item.evidence?.length) row.title=item.evidence.join(' ');
      checks.append(row);
    }
    renderAssemblyInspector();
    required('assumptions').textContent = (project.assumptions || []).join(' ');
    return;
  }
  if (project.family === 'mechanical_assembly') {
    required('vehicle-editor').hidden = true;
    for (const id of ['pinion', 'gear', 'module', 'pressure-angle', 'width', 'torque', 'speed', 'apply']) {
      const el = byId(id);
      if (el) { el.hidden = true; if (el.tagName === 'INPUT') el.parentElement.hidden = true; }
    }
    for (const rowId of ['row-tangential-load', 'row-pinion-stress', 'row-gear-stress']) {
      const el = byId(rowId);
      if (el) el.hidden = false;
    }
    const components = required('components');
    components.replaceChildren(textElement('div', '02', 'railhead'), textElement('b', 'Mechanical assembly components'));
    const restoreBtn = textElement('button', 'Restore all components', 'text-button');
    restoreBtn.id = 'restore-visibility';
    restoreBtn.type = 'button';
    restoreBtn.style.cssText = 'margin-top: 2px; font-size: 12px; margin-bottom: 6px;';
    components.append(restoreBtn);
    for (const component of [...(project.components || []), ...(project.accessories || []).map((item) => ({ id: item.id, name: `${item.type.replaceAll('_', ' ')} ?? local catalog part`, role: 'Engineering status UNKNOWN ?? not mated' }))]) {
      const row = document.createElement('div');
      row.className = 'component';
      row.dataset.id = component.id;
      const select = textElement('button', component.name, 'component-select');
      select.type = 'button';
      select.dataset.id = component.id;
      select.setAttribute('aria-pressed', String(selectedId === component.id));
      const meta = textElement('small', component.role || component.family || 'Mechanical component');
      select.append(meta);
      const isolate = textElement('button', 'Isolate', 'isolate-btn');
      isolate.type = 'button';
      isolate.dataset.isolate = component.id;
      isolate.setAttribute('aria-label', `Isolate ${component.name}`);
      const eye = textElement('button', visibilityById[component.id] === false ? 'Hidden' : 'Visible', 'eye');
      eye.type = 'button';
      eye.dataset.visibility = component.id;
      eye.setAttribute('aria-pressed', String(visibilityById[component.id] !== false));
      eye.setAttribute('aria-label', `${visibilityById[component.id] === false ? 'Show' : 'Hide'} ${component.name}`);
      row.append(select, isolate, eye);
      components.append(row);
    }
    const catalogBox = document.createElement('div');
    catalogBox.className = 'catalog-insert';
    catalogBox.append(textElement('b', 'Insert parametric part'));
    const typeSelect = document.createElement('select');
    typeSelect.setAttribute('aria-label', 'Catalog component type');
    typeSelect.add(new Option('Keyed hub', 'keyed_hub'));
    typeSelect.add(new Option('Spacer collar', 'spacer_collar'));
    const idInput = document.createElement('input');
    idInput.value = 'accessory-' + String((project.accessories || []).length + 1);
    idInput.setAttribute('aria-label', 'Component identifier');
    const paramsInput = document.createElement('input');
    paramsInput.value = '{"bore_diameter_mm":24.2,"outer_diameter_mm":40,"length_mm":15}';
    paramsInput.setAttribute('aria-label', 'Component parameters as JSON');
    const insertButton = textElement('button', 'Validate and insert', 'text-button');
    insertButton.type = 'button';
    const insertStatus = textElement('p', '', 'catalog-status');
    insertStatus.setAttribute('role', 'status');
    typeSelect.addEventListener('change', () => {
      paramsInput.value = typeSelect.value === 'keyed_hub'
        ? '{"bore_diameter_mm":24.2,"outer_diameter_mm":40,"length_mm":25,"keyway_width_mm":8,"keyway_depth_mm":4}'
        : '{"bore_diameter_mm":24.2,"outer_diameter_mm":40,"length_mm":15}';
    });
    insertButton.addEventListener('click', async () => {
      insertButton.disabled = true;
      try {
        const parameters = JSON.parse(paramsInput.value);
        const result = await requestJson('/project/accessories', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: idInput.value, type: typeSelect.value, parameters, expected_revision: project.revision }), signal,
        });
        insertStatus.textContent = `Revision ${result.revision}: geometry regenerated. Constraint and strength status remain UNKNOWN.`;
        project = result;
        fill();
        build();
        loadArtifacts(project.revision);
      } catch (error) {
        insertStatus.textContent = error instanceof Error ? error.message : String(error);
      } finally { insertButton.disabled = false; }
    });
    catalogBox.append(typeSelect, idInput, paramsInput, insertButton, insertStatus);
    components.append(catalogBox);
    const closureBox = document.createElement('section');
    closureBox.className = 'catalog-insert';
    closureBox.append(textElement('b', 'Relationships and dependent shaft edit'));
    const relationButton = textElement('button', 'Add shaft ??? coupling coaxial check', 'text-button');
    relationButton.type = 'button';
    const previewDiameter = document.createElement('input');
    previewDiameter.type = 'number'; previewDiameter.min = '8'; previewDiameter.max = '120'; previewDiameter.step = '0.1';
    previewDiameter.value = String(requirements.shaft_diameter_mm);
    previewDiameter.setAttribute('aria-label', 'Proposed shaft diameter in millimetres');
    const previewButton = textElement('button', 'Preview dependent edit', 'text-button'); previewButton.type = 'button';
    const approveButton = textElement('button', 'Approve and apply preview', 'text-button'); approveButton.type = 'button'; approveButton.disabled = true;
    const closureStatus = textElement('p', '', 'catalog-status'); closureStatus.setAttribute('role', 'status');
    const relationStatus = textElement('p', 'Loading saved relationship diagnostics???', 'catalog-status');
    let closurePreview = null;
    const refreshRelationships = async () => {
      try {
        const report = await requestJson('/project/relationships', { signal });
        relationStatus.textContent = report.relationships.length
          ? report.relationships.map((item) => `${item.components.join(' ??? ')} ?? ${item.kind} ?? ${item.state}: ${item.reason}`).join(' | ')
          : 'No persistent relationships are stored. Declared datum references are required for a relationship claim.';
      } catch (error) { relationStatus.textContent = error instanceof Error ? error.message : String(error); }
    };
    relationButton.addEventListener('click', async () => {
      relationButton.disabled = true;
      try {
        const result = await requestJson('/project/relationships', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: `shaft-coupling-${project.revision + 1}`, kind: 'coaxial', component_a: 'shaft', component_b: 'coupling',
            reference_a: { point_mm: [0,0,0], axis: [1,0,0] }, reference_b: { point_mm: [0,0,0], axis: [-1,0,0] },
            interface_diameter_a_mm: Number(requirements.shaft_diameter_mm), interface_diameter_b_mm: Number(requirements.shaft_diameter_mm) + 0.1,
            minimum_clearance_mm: 0.1,
            expected_revision: project.revision }), signal });
        closureStatus.textContent = `Relationship stored at revision ${result.revision}: ${result.diagnostic.state}. ${result.diagnostic.reason}`;
        project.revision = result.revision;
        await refreshRelationships();
        loadArtifacts(project.revision);
      } catch (error) { closureStatus.textContent = error instanceof Error ? error.message : String(error); }
      finally { relationButton.disabled = false; }
    });
    previewButton.addEventListener('click', async () => {
      previewButton.disabled = true;
      try {
        closurePreview = await requestJson('/project/shaft-edit/preview', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ expected_revision: project.revision, shaft_diameter_mm: Number(previewDiameter.value) }), signal });
        approveButton.disabled = !closurePreview.compatible;
        closureStatus.textContent = `${closurePreview.compatible ? 'Compatible' : 'Incompatible'} at revision ${closurePreview.revision}. Affected: ${closurePreview.affected_components.join(', ')}. ${closurePreview.interface_diagnostics.map((item) => `${item.component_id}: ${item.state} (${item.bore_diameter_mm} mm bore; needs ${item.required_minimum_mm} mm)`).join('; ')}. Approval regenerates ${closurePreview.regeneration_on_approval.join(', ')}.`;
      } catch (error) { closurePreview = null; approveButton.disabled = true; closureStatus.textContent = error instanceof Error ? error.message : String(error); }
      finally { previewButton.disabled = false; }
    });
    approveButton.addEventListener('click', async () => {
      if (!closurePreview?.compatible) return;
      approveButton.disabled = true;
      try {
        const result = await requestJson('/project/shaft-edit/apply', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ expected_revision: closurePreview.revision, shaft_diameter_mm: Number(previewDiameter.value), approved: true }), signal });
        closureStatus.textContent = `Applied revision ${result.revision}: ${result.modification_summary.affected_components.join(', ')} regenerated; BOM now reflects revision ${result.revision}; prior revision exports are stale.`;
        project = result; closurePreview = null; fill(); build(); loadArtifacts(project.revision); await refreshRelationships();
      } catch (error) { closureStatus.textContent = error instanceof Error ? error.message : String(error); }
    });
    closureBox.append(relationButton, relationStatus, previewDiameter, previewButton, approveButton, closureStatus);
    components.append(closureBox);
    void refreshRelationships();
    const ktInput = document.createElement('input');
    ktInput.type = 'number'; ktInput.min = '1'; ktInput.max = '10'; ktInput.step = '0.1'; ktInput.value = '1';
    ktInput.setAttribute('aria-label', 'Shaft stress concentration factor Kt');
    const ktButton = textElement('button', 'Recalculate shaft stress', 'text-button'); ktButton.type = 'button';
    const shaftCalcDetails = textElement('p', 'Loading combined shaft calculation???', 'catalog-status');
    const keyDetails = textElement('p', 'Loading key shear and bearing calculation???', 'catalog-status');
    const refreshShaftCalc = async () => {
      try {
        const result = await requestJson(`/project/calculations/combined-shaft?stress_concentration_factor=${encodeURIComponent(ktInput.value)}`, { signal });
        shaftCalcDetails.textContent = `Combined shaft ${result.status} ?? Kt ${result.inputs.stress_concentration_factor} ?? bending ${Number(result.values.bending_stress_MPa).toFixed(2)} MPa ?? torsion ${Number(result.values.torsional_shear_MPa).toFixed(2)} MPa ?? von Mises ${Number(result.values.von_mises_MPa).toFixed(2)} MPa. ${result.assumptions.join('; ')}. Material source: ${result.material?.source || 'missing'} ?? yield-property confidence: ${result.material?.confidence || 'missing'}.`;
      } catch (error) { shaftCalcDetails.textContent = error instanceof Error ? error.message : String(error); }
    };
    ktButton.addEventListener('click', () => { void refreshShaftCalc(); });
    closureBox.append(textElement('small', 'Stress concentration screening factor Kt'), ktInput, ktButton, shaftCalcDetails, keyDetails);
    void refreshShaftCalc();
    const keyWidth = Math.max(2, Number(requirements.shaft_diameter_mm) / 4);
    const keyHeight = Math.max(2, Number(requirements.shaft_diameter_mm) / 6);
    const keyLength = Math.max(8, Number(requirements.coupling_length_mm) * 0.8);
    void requestJson('/project/calculations/key-stress', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ torque_Nm: requirements.transmitted_torque_Nm, shaft_diameter_mm: requirements.shaft_diameter_mm,
        key_width_mm: keyWidth, key_height_mm: keyHeight, engagement_length_mm: keyLength, material_id: project.material_id }), signal })
      .then((result) => { keyDetails.textContent = `Parallel key ${result.status} ?? shear ${Number(result.values.key_shear_MPa).toFixed(2)} MPa ?? bearing ${Number(result.values.key_bearing_MPa).toFixed(2)} MPa. ${result.assumptions.join('; ')}. Material source: ${result.material?.source || 'missing'} ?? allowable confidence: ${result.material?.confidence?.shear_yield_MPa || 'missing'}.`; })
      .catch((error) => { keyDetails.textContent = error instanceof Error ? error.message : String(error); });
    required('intro-title').textContent = 'Mechanical shaft assembly';
    required('family-label').textContent = 'MECHANICAL ASSEMBLY ?? SCHEMA 1.0';
    required('stage-title').textContent = 'MECHANICAL ASSEMBLY VIEW';
    required('gear-label').textContent = `SHAFT ??${Number(requirements.shaft_diameter_mm).toFixed(0)} mm ?? ${Number(requirements.transmitted_torque_Nm).toFixed(0)} N??m`;
    required('geometry-note').textContent = 'PARAMETRIC OCCT SOLIDS ?? mm';
    required('ratio').textContent = derived.shaft_yield_safety_factor != null ? `${Number(derived.shaft_yield_safety_factor).toFixed(2)} SF` : 'UNKNOWN';
    required('center').textContent = `Span ${Number(derived.bearing_span_mm).toFixed(1)} mm`;
    required('out-speed').textContent = `${Number(requirements.speed_rpm).toFixed(0)} rpm ?? ${Number(derived.transmitted_power_kW).toFixed(2)} kW`;
    required('out-torque').textContent = `Von Mises ${Number(derived.shaft_von_mises_stress_MPa).toFixed(1)} MPa`;
    required('bore').textContent = `Shaft ?? ${Number(requirements.shaft_diameter_mm).toFixed(1)} mm`;
    if (byId('tangential-load')) byId('tangential-load').textContent = `Key shear ${Number(derived.key_shear_stress_MPa).toFixed(1)} MPa`;
    if (byId('pinion-stress')) byId('pinion-stress').textContent = derived.bearing_l10_life_hours != null ? `L10 ${Number(derived.bearing_l10_life_hours).toFixed(0)} hr` : 'L10 N/A';
    if (byId('gear-stress')) byId('gear-stress').textContent = `Coupling ${Number(derived.coupling_torque_capacity_Nm).toFixed(1)} N??m`;
    required('assumptions').textContent = (project.assumptions || []).join(' ');

    const mechDetails = required('calculation-details');
    mechDetails.replaceChildren();
    mechDetails.append(textElement('p', `Material: ${derived.material_name || derived.material_id || project.material_id} ?? Est. mass: ${derived.estimated_mass_kg ?? 'N/A'} kg`));
    mechDetails.append(textElement('p', `Shaft torsion ${Number(derived.shaft_torsional_stress_MPa).toFixed(2)} MPa ?? Bending ${Number(derived.shaft_bending_stress_MPa).toFixed(2)} MPa ?? Twist ${Number(derived.shaft_angle_of_twist_deg).toFixed(3)} deg ?? Deflection ${Number(derived.shaft_midspan_deflection_mm).toFixed(4)} mm`));
    mechDetails.append(textElement('p', `Fastener combined stress ${Number(derived.fastener_combined_stress_MPa).toFixed(2)} MPa ?? Bearing reaction ${Number(derived.bearing_reaction_kN).toFixed(3)} kN`));

    const checks = required('checks');
    checks.replaceChildren();
    for (const [name, item] of Object.entries(project.verification || {})) {
      const row = document.createElement('p');
      row.append(textElement('span', '', `status ${String(item.state).toLowerCase()}`));
      row.append(textElement('span', `${name.replaceAll('_', ' ')} ?? ${item.summary}`));
      row.append(textElement('b', item.state));
      if (item.evidence?.length) row.title = item.evidence.join(' ');
      checks.append(row);
    }
    renderAssemblyInspector();
    renderComponentEditor(selectedId);
    return;
  }
  // Mechanical and EV families replace the shared component list. Restore the
  // gear controls before touching their family-specific descendants on a switch.
  required('components').innerHTML = gearComponentMarkup;
  required('vehicle-editor').hidden=true;
  for (const id of ['pinion','gear','module','pressure-angle','width','torque','speed','apply']) { const el=byId(id); if (el) {el.hidden=false;if(el.tagName==='INPUT') el.parentElement.hidden=false;} }
  for (const rowId of ['row-tangential-load', 'row-pinion-stress', 'row-gear-stress']) {
    const el = byId(rowId);
    if (el) el.hidden = false;
  }
  required('intro-title').textContent='Spur gear study';required('family-label').textContent='SPUR GEAR PAIR ?? SCHEMA 1.0';required('stage-title').textContent='ASSEMBLY VIEW';
  required('geometry-note').textContent=`SAMPLED INVOLUTE ?? ${Number(requirements.pressure_angle_deg ?? 20).toFixed(1)}?? ?? mm`;
  required('pinion').value = project.components[0].teeth;
  required('gear').value = project.components[1].teeth;
  required('module').value = requirements.module_mm;
  required('pressure-angle').value = requirements.pressure_angle_deg ?? 20;
  required('width').value = requirements.face_width_mm;
  required('torque').value = requirements.input_torque_Nm;
  required('speed').value = requirements.input_speed_rpm;
  required('ratio').textContent = `${derived.gear_ratio.toFixed(2)}:1`;
  required('center').textContent = `${derived.center_distance_mm.toFixed(1)} mm`;
  required('out-speed').textContent = `${derived.output_speed_rpm.toFixed(0)} rpm`;
  required('out-torque').textContent = `${derived.ideal_output_torque_Nm.toFixed(1)} N??m`;
  required('bore').textContent = `${derived.bore_diameter_mm.toFixed(1)} mm`;
  if (byId('tangential-load')) byId('tangential-load').textContent = derived.tangential_load_N ? `${derived.tangential_load_N.toFixed(1)} N` : '???';
  if (byId('pinion-stress')) byId('pinion-stress').textContent = derived.pinion_bending_stress_MPa ? `${derived.pinion_bending_stress_MPa.toFixed(1)} MPa` : '???';
  if (byId('gear-stress')) byId('gear-stress').textContent = derived.gear_bending_stress_MPa ? `${derived.gear_bending_stress_MPa.toFixed(1)} MPa` : '???';
  required('pinion-name').textContent = derived.components[0].name;
  required('gear-name').textContent = derived.components[1].name;
  required('pinion-meta').textContent = `DRIVER ?? INPUT ?? ${derived.components[0].teeth} teeth ?? ${derived.components[0].pitch_diameter_mm.toFixed(1)} mm pitch`;
  required('gear-meta').textContent = `OUTPUT ?? ${derived.gear_ratio.toFixed(2)}:1 ?? ${derived.components[1].teeth} teeth ?? ${derived.components[1].pitch_diameter_mm.toFixed(1)} mm pitch`;
  required('gear-label').textContent = `OUTPUT ?? ${derived.gear_ratio.toFixed(2)}:1`;
  required('assumptions').textContent = project.assumptions.join(' ');
  required('error').textContent = '';
  const details = required('calculation-details');
  details.replaceChildren();
  const provenance = project.calculations?.provenance;
  if (provenance) details.append(textElement('p', `Method ${provenance.method_version} ?? revision ${provenance.design_revision}`));
  for (const item of project.calculations?.results || []) {
    const block = document.createElement('section');
    block.append(textElement('strong', `${item.name}: ${Number(item.value).toPrecision(6)} ${item.unit}`));
    block.append(textElement('p', `${item.formula} = ${item.substitution}`));
    block.append(textElement('p', item.assumptions.join(' ')));
    block.append(textElement('small', `${item.status} ?? ${item.method_version} ?? revision ${item.design_revision}`));
    details.append(block);
  }

  const checks = required('checks');
  checks.replaceChildren();
  for (const [name, item] of Object.entries(project.verification || {})) {
    const row = document.createElement('p');
    row.append(textElement('span', '', `status ${String(item.state).toLowerCase()}`));
    row.append(textElement('span', `${name.replaceAll('_', ' ')} ?? ${item.summary}`));
    row.append(textElement('b', item.state));
    checks.append(row);
  }
  renderAssemblyInspector();
  for (const input of document.querySelectorAll('.rail input')) input.disabled = applying;
  required('apply').disabled = applying;
}

async function loadArtifacts(revision) {
  if (disposed) return;
  const projectId = project?.id;
  try {
    let data = await request('/artifacts');
    if (disposed || project?.id !== projectId || project?.revision !== revision) return;
    if (data.current_revision !== revision && project?.revision === revision) data = await request('/artifacts');
    if (disposed || project?.id !== projectId || project?.revision !== revision || data.current_revision !== revision) return;
    const container = required('artifact-list');
    container.replaceChildren();
    required('artifact-revision').textContent = `INDEX REVISION ${data.current_revision}`;
    if (!data.artifacts.length) {
      container.append(textElement('p', 'No exported artifacts yet for this revision.'));
      return;
    }
    for (const artifact of data.artifacts.slice().reverse()) {
      const link = document.createElement('a');
      link.href = `${api}/artifacts/${encodeURIComponent(artifact.filename)}`;
      link.textContent = `${artifact.kind.toUpperCase()} ?? R${artifact.revision}${artifact.stale ? ' ?? STALE' : ' ?? CURRENT'}`;
      link.className = artifact.stale ? 'artifact-stale' : 'artifact-current';
      container.append(link);
    }
  } catch (error) {
    if (disposed || project?.id !== projectId || project?.revision !== revision) return;
    required('artifact-revision').textContent = 'ARTIFACT INDEX UNAVAILABLE';
    required('artifact-list').replaceChildren(textElement('p', error.message, 'error'));
  }
}

async function load() {
  try {
    project = await request('/project');
    if (disposed) return;
    if (!scene) init();
    fill();
    build();
    loadArtifacts(project.revision);
    for (const input of document.querySelectorAll('.rail input')) input.disabled = false;
    required('apply').disabled = false;
  } catch (error) {
    if (disposed) return;
    setLoading(`Could not load design: ${error.message}`, true);
  }
}

async function applyChanges(proposalValues = null, expectedRevision = null, requirementTrace = null) {
  if (applying || !project) return;
  applying = true;
  const previousRevision = project.revision;
  buildSequence += 1;
  setGeometryStatus('loading', `COMMIT IN PROGRESS ?? SHOWING REVISION ${previousRevision}`);
  required('error').textContent = '';
  for (const input of document.querySelectorAll('.rail input')) input.disabled = true;
  required('apply').disabled = true;
  try {
    const body = proposalValues || {
      pinion_teeth: Number(required('pinion').value),
      gear_teeth: Number(required('gear').value),
      module_mm: Number(required('module').value),
      pressure_angle_deg: Number(required('pressure-angle').value),
      face_width_mm: Number(required('width').value),
      input_torque_Nm: Number(required('torque').value),
      input_speed_rpm: Number(required('speed').value),
    };
    if (requirementTrace) Object.assign(body, requirementTrace);
    body.expected_revision = expectedRevision ?? project.revision;
    const committed = await request('/project', {
      method: 'PATCH', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
    });
    if (disposed) return;
    if (committed.revision <= previousRevision) throw new Error('Server response did not advance the committed revision.');
    project = committed;
    fill();
    build();
    loadArtifacts(project.revision);
    return true;
  } catch (error) {
    if (disposed) return false;
    const message = error.message;
    // A network failure can happen after the server committed. Read canonical state before showing the last result.
    try {
      project = await request('/project');
      if (disposed) return;
      fill();
      if (project.revision !== previousRevision) {
        build();
        loadArtifacts(project.revision);
      } else build();
    } catch {
      if (disposed) return;
      // Retain the last successfully loaded client snapshot when the API cannot be read.
    }
    required('error').textContent = message;
    return false;
  } finally {
    applying = false;
    if (!disposed) fill();
  }
}

async function restoreDemo() {
  if (applying) return;
  applying = true;
  buildSequence += 1;
  setGeometryStatus('loading', `RESTORING DEMO ?? SHOWING REVISION ${project.revision}`);
  for (const input of document.querySelectorAll('.rail input')) input.disabled = true;
  required('apply').disabled = true;
  try {
    project = await request('/project/demo', { method: 'POST' });
    if (disposed) return;
    fill();
    build();
    loadArtifacts(project.revision);
  } catch (error) {
    if (disposed) return;
    required('error').textContent = error.message;
  } finally {
    applying = false;
    if (!disposed) fill();
  }
}

function pick(event) {
  const rect = renderer.domElement.getBoundingClientRect();
  const mouse = new THREE.Vector2(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
  const ray = new THREE.Raycaster();
  ray.setFromCamera(mouse, camera);
  const hit = ray.intersectObjects(Object.values(meshes).filter((mesh) => mesh.visible))[0];
  if (hit) setSelected(hit.object.userData.id);
  else setSelected(null);
}

required('components').addEventListener('click', (event) => {
  const button = event.target.closest('button');
  if (!button || disposed) return;
  if (button.classList.contains('component-select')) { setSelected(button.dataset.id); return; }
  if (button.classList.contains('isolate-btn')) {
    const targetId = button.dataset.isolate;
    for (const key of Object.keys(meshes)) {
      visibilityById[key] = (key === targetId);
      if (meshes[key]) meshes[key].visible = visibilityById[key];
    }
    for (const eye of required('components').querySelectorAll('.eye')) {
      const id = eye.dataset.visibility;
      const isVis = visibilityById[id] !== false;
      eye.setAttribute('aria-pressed', String(isVis));
      eye.textContent = isVis ? 'Visible' : 'Hidden';
    }
    setSelected(targetId);
    fitView();
    return;
  }
  if (button.id === 'restore-visibility') {
    for (const key of Object.keys(meshes)) {
      visibilityById[key] = true;
      if (meshes[key]) meshes[key].visible = true;
    }
    for (const eye of required('components').querySelectorAll('.eye')) {
      eye.setAttribute('aria-pressed', 'true');
      eye.textContent = 'Visible';
    }
    fitView();
    return;
  }
  if (button.classList.contains('eye')) {
    if (disposed) return;
    const id = button.dataset.visibility;
    visibilityById[id] = !(visibilityById[id] ?? true);
    if (meshes[id]) meshes[id].visible = visibilityById[id];
    button.setAttribute('aria-pressed', String(visibilityById[id]));
    button.setAttribute('aria-label', `${visibilityById[id] ? 'Hide' : 'Show'} ${id === 'gear' ? 'driven gear' : 'pinion'}`);
    button.textContent = visibilityById[id] ? 'Visible' : 'Hidden';
    fitView();
  }
});

async function proposeParameterEdit() {
  const promptInput = required('request-text');
  const promptText = promptInput.value.trim();
  const review = byId('edit-proposal-review');
  const status = required('intake-result');
  if (!promptText) {
    status.textContent = 'Enter an engineering parameter edit request (e.g. "Set shaft bore to 15 mm", "Keyway width 4 mm", "Increase pinion to 22 teeth").';
    return;
  }
  status.textContent = 'Analyzing parameter edit and dependencies???';
  try {
    const proposal = await request('/project/propose-edit', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: promptText, prompt: promptText, expected_revision: project?.revision })
    });
    renderEditProposal(proposal);
    status.textContent = `Parameter edit proposal generated: ${proposal.explanation}`;
  } catch (error) {
    if (review) {
      review.hidden = false;
      review.replaceChildren();
      review.append(textElement('h3', 'Parameter edit rejected'));
      review.append(textElement('p', error.message, 'spec-error'));
      review.append(textElement('p', 'Only supported parameter ranges and dependencies are editable. Clarify or adjust your request.', 'specification-meta'));
    }
    status.textContent = `Edit rejected: ${error.message}`;
  }
}

function renderEditProposal(proposal) {
  const panel = byId('edit-proposal-review');
  if (!panel) return;
  panel.replaceChildren();
  panel.hidden = false;
  panel.append(textElement('h3', 'Reviewable parameter edit proposal'));
  const familyName = proposal.family || proposal.family_id || 'spur_gear_pair';
  const label = proposal.parameter_label || proposal.parameter_name || 'Parameter';
  panel.append(textElement('p', `Target: ${label} (${proposal.parameter_name || 'unassigned'}) ?? Family: ${familyName}`, 'specification-family'));
  panel.append(textElement('p', proposal.explanation));

  const table = document.createElement('div');
  table.className = 'specification-parameters';

  const valRow = document.createElement('div');
  valRow.className = `specification-parameter${proposal.validation_passed ? '' : ' spec-invalid'}`;
  const deltaStr = proposal.delta !== undefined && proposal.delta !== null
    ? ` (delta: ${proposal.delta > 0 ? '+' : ''}${proposal.delta} ${proposal.unit || ''})`
    : '';
  valRow.append(textElement('span', `Change: ${proposal.old_value ?? proposal.current_value ?? '???'} ${proposal.unit || ''} ??? ${proposal.proposed_value ?? '???'} ${proposal.unit || ''}${deltaStr}`));
  table.append(valRow);

  if (proposal.affected_components && proposal.affected_components.length) {
    const compRow = document.createElement('div');
    compRow.className = 'specification-parameter';
    compRow.append(textElement('span', `Affected component ID(s): ${proposal.affected_components.join(', ')}`));
    table.append(compRow);
  }

  if (proposal.affected_dependencies && proposal.affected_dependencies.length) {
    const depRow = document.createElement('div');
    depRow.className = 'specification-parameter';
    depRow.append(textElement('span', `Affected dependent parameters: ${proposal.affected_dependencies.join(', ')}`));
    table.append(depRow);
  }
  panel.append(table);

  panel.append(textElement('h4', 'Dependency & envelope verification'));
  const checksList = document.createElement('ul');
  const checks = proposal.validation_checks || {};
  if (Object.keys(checks).length === 0) {
    checksList.append(textElement('li', proposal.validation_passed ? 'validation: PASSED' : `validation: FAILED (${proposal.validation_error || 'rejected'})`));
  } else {
    for (const [checkName, checkStatus] of Object.entries(checks)) {
      checksList.append(textElement('li', `${checkName.replaceAll('_', ' ')}: ${checkStatus}`));
    }
  }
  panel.append(checksList);

  const nextRevision = (project?.revision || proposal.expected_revision || 1) + 1;
  panel.append(textElement('p', `Notice: Committing this edit will advance design to revision ${nextRevision}. Geometry will be deterministically rebuilt, and prior artifacts (R${project?.revision}) will be marked stale.`, 'spec-warning'));

  const actions = document.createElement('div');
  actions.style.cssText = 'display: flex; gap: 8px; margin-top: 12px; align-items: center;';

  const commitBtn = document.createElement('button');
  commitBtn.id = 'commit-edit-proposal-btn';
  commitBtn.className = 'specification-commit';
  commitBtn.type = 'button';
  commitBtn.textContent = `Accept & commit as R${nextRevision}`;
  commitBtn.disabled = !proposal.can_commit;
  commitBtn.addEventListener('click', () => commitEditProposal(proposal));
  actions.append(commitBtn);

  const rejectBtn = document.createElement('button');
  rejectBtn.id = 'reject-edit-proposal-btn';
  rejectBtn.className = 'text-button';
  rejectBtn.type = 'button';
  rejectBtn.textContent = 'Reject proposal';
  rejectBtn.style.cssText = 'color: #ff8585; margin-left: 8px;';
  rejectBtn.addEventListener('click', () => {
    panel.hidden = true;
    panel.replaceChildren();
    required('intake-result').textContent = `Parameter edit proposal was rejected. Project remains at revision ${project?.revision}.`;
  });
  actions.append(rejectBtn);

  panel.append(actions);
}

async function commitEditProposal(proposal) {
  if (applying || !project) return;
  const button = byId('commit-edit-proposal-btn');
  if (button) button.disabled = true;
  const previousRevision = project.revision;
  const familyName = proposal.family || proposal.family_id || project.family;
  required('intake-result').textContent = `Committing ${proposal.parameter_label || proposal.parameter_name} edit from revision ${previousRevision}???`;
  try {
    const payload = {
      [proposal.parameter_name]: proposal.proposed_value,
      expected_revision: proposal.expected_revision ?? previousRevision,
    };
    let result;
    if (familyName === 'electric_vehicle') {
      result = await request('/project/vehicle', {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
    } else {
      result = await request('/project', {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
    }
    project = result;
    fill();
    build();
    loadArtifacts(project.revision);
    required('intake-result').textContent = `Successfully committed revision ${project.revision}. Geometry regenerated. Prior revision artifacts (R${previousRevision}) are now stale.`;
    byId('edit-proposal-review').hidden = true;
  } catch (error) {
    required('intake-result').textContent = `Failed to commit parameter edit: ${error.message}`;
    if (button) button.disabled = false;
  }
}
required('component-ask').addEventListener('click', async () => {
  if (disposed) return;
  const output = required('component-answer');
  const question = required('component-question').value.trim();
  if (!project || !selectedId) { output.textContent = 'Select a component first.'; return; }
  if (question.length < 3) { output.textContent = 'Enter a question of at least 3 characters.'; return; }
  output.textContent = 'Checking current component context???';
  try {
    const result = await request('/components/explain', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ component_id: selectedId, question }) });
    if (disposed) return;
    output.textContent = `${result.answer} Evidence: ${result.evidence.join('; ')} Limitations: ${result.limitations.join('; ')}${result.model_status ? ` Model status: ${result.model_status}.` : ''}`;
  } catch (error) { if (!disposed) output.textContent = `Could not answer from the current project: ${error.message}`; }
}, { signal });
required('apply').addEventListener('click', () => { if (!disposed) applyChanges(); }, { signal });
required('vehicle-apply').addEventListener('click', () => { if (!disposed) applyVehicleEdits(); }, { signal });
required('restore-demo').addEventListener('click', () => { if (!disposed) restoreDemo(); }, { signal });
required('reset').addEventListener('click', () => { if (!disposed) fitView(); }, { signal });
for (const button of document.querySelectorAll('[data-view]')) button.addEventListener('click', () => { if (!disposed) fitView(button.dataset.view); }, { signal });
for (const link of document.querySelectorAll('.exports > a')) {
  link.addEventListener('click', async (event) => {
    if (disposed || !project) return;
    event.preventDefault();
    const previousText = link.textContent;
    link.textContent = 'Generating for current revision???';
    try {
      const response = await fetch(link.href);
      if (disposed) return;
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.detail || `Export failed (${response.status}).`);
      }
      const artifactRevision = Number(response.headers.get('x-design-revision'));
      if (artifactRevision && artifactRevision !== project.revision) {
        project = await request('/project');
        fill();
        build();
        loadArtifacts(project.revision);
        throw new Error(`The project advanced to revision ${project.revision}. Review the refreshed design and generate the export again.`);
      }
      const blobUrl = URL.createObjectURL(await response.blob());
      const download = document.createElement('a');
      download.href = blobUrl;
      download.download = response.headers.get('content-disposition')?.match(/filename="?([^";]+)"?/i)?.[1] || 'aeropkmech-artifact';
      download.click();
      URL.revokeObjectURL(blobUrl);
      const status = byId('deliverable-status');
      if (status) status.textContent = `Generated ${previousText.trim()} for revision ${artifactRevision || project.revision}.`;
      await loadArtifacts(project.revision);
    } catch (error) {
      required('error').textContent = error.message;
      const status = byId('deliverable-status');
      if (status) status.textContent = `Export failed: ${error.message}`;
    } finally {
      if (!disposed) link.textContent = previousText;
    }
  }, { signal });
}

required('component-export-download').addEventListener('click', async () => {
  const status = required('deliverable-status');
  if (!project) { status.textContent = 'Load a project before exporting a component.'; return; }
  const componentId = required('component-export-select').value;
  const format = required('component-export-format').value;
  if (!componentId || !['step', 'stl'].includes(format)) {
    status.textContent = 'Select a component and a supported export format.';
    return;
  }
  const snapshot = { id: project.id, revision: project.revision };
  const button = required('component-export-download');
  button.disabled = true;
  status.textContent = `Generating ${componentId}.${format} from revision ${snapshot.revision}???`;
  try {
    const response = await fetch(`${api}/geometry/${encodeURIComponent(componentId)}.${format}?revision=${snapshot.revision}`);
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || `Component export failed (${response.status}).`);
    }
    if (Number(response.headers.get('x-geometry-revision')) !== snapshot.revision
      || response.headers.get('x-geometry-component-id') !== componentId
      || response.headers.get('x-geometry-format') !== format) {
      throw new Error('The server returned a component export with a mismatched revision or identity.');
    }
    const bytes = await response.arrayBuffer();
    const expectedHash = response.headers.get('x-artifact-sha256');
    const actualHash = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)))
      .map((value) => value.toString(16).padStart(2, '0')).join('');
    if (!expectedHash || actualHash !== expectedHash) throw new Error('The component export checksum did not match the API response.');
    if (project?.id !== snapshot.id || project?.revision !== snapshot.revision) {
      throw new Error('The project changed while the component export was being generated. Reload and retry.');
    }
    const blobUrl = URL.createObjectURL(new Blob([bytes]));
    const download = document.createElement('a');
    download.href = blobUrl;
    download.download = response.headers.get('content-disposition')?.match(/filename="?([^";]+)"?/i)?.[1] || `${componentId}.${format}`;
    download.click();
    URL.revokeObjectURL(blobUrl);
    status.textContent = `Generated ${componentId}.${format} for revision ${snapshot.revision}; checksum verified.`;
    await loadArtifacts(snapshot.revision);
  } catch (error) {
    status.textContent = `Component export failed: ${error.message}`;
  } finally {
    button.disabled = false;
  }
}, { signal });

required('parse-request').addEventListener('click', () => { if (!disposed) interpretSpecification(); }, { signal });
required('propose-edit-btn').addEventListener('click', () => { if (!disposed) proposeParameterEdit(); }, { signal });
required('explode-toggle').addEventListener('click', () => { if (!disposed) toggleExploded(); }, { signal });
required('request-text').addEventListener('input', () => {
  if (disposed) return;
  specificationRequestSequence += 1;
  required('parse-request').disabled = false;
  activeSpecification = null;
  required('specification-review').hidden = true;
  byId('edit-proposal-review').hidden = true;
  required('intake-result').textContent = 'Request changed. Interpret it again to create a fresh, uncommitted proposal.';
}, { signal });

load();


// ?????? Phase 5: Materials selector ?????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????
let _pendingAction = null;

(async function initMaterials() {
  const sel = byId('material-select');
  const applyBtn = byId('material-apply');
  const status = byId('material-status');
  if (!sel || !applyBtn) return;
  try {
    const body = await request('/materials');
    if (disposed) return;
    const materials = body.materials || body;
    sel.innerHTML = '<option value="">??? choose material ???</option>';
    for (const m of materials) {
      const opt = document.createElement('option');
      opt.value = m.id;
      opt.textContent = `${m.name} (?? ${m.density_kg_m3} kg/m??)`;
      if (project?.material_id && m.id === project.material_id) opt.selected = true;
      sel.appendChild(opt);
    }
    sel.disabled = false;
    applyBtn.disabled = false;
  } catch (err) {
    if (!disposed && status) status.textContent = `Could not load materials: ${err.message}`;
  }
  applyBtn.addEventListener('click', async () => {
    if (disposed) return;
    const matId = sel.value;
    if (!matId) { if (status) status.textContent = 'Select a material first.'; return; }
    if (!project) { if (status) status.textContent = 'No active project loaded.'; return; }
    if (status) status.textContent = 'Assigning material???';
    applyBtn.disabled = true;
    try {
      const result = await request('/project/material', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ material_id: matId }),
      });
      if (disposed) return;
      project = result;
      fill();
      build();
      loadArtifacts(project.revision);
      if (status) status.textContent = `Material set: ${matId} (revision ${project.revision})`;
    } catch (err) {
      if (!disposed && status) status.textContent = `Failed: ${err.message}`;
    } finally {
      if (!disposed) applyBtn.disabled = false;
    }
  }, { signal });
})();

// Local reviewed CAD reconstruction from drawings and engineering documents.
(function initEngineeringInputWorkflow() {
  const fileInput = byId('engineering-file');
  if (!fileInput) return;
  const evidence = byId('engineering-evidence');
  const result = byId('engineering-preview-result');
  const sourcePanel = byId('engineering-source');
  let draftId = localStorage.getItem('aerolith-engineering-input-draft');
  let draft = null;
  let didPreview = false;
  const show = (element, message) => { element.textContent = message; };
  async function showSources(files) {
    sourcePanel.replaceChildren();
    for (const file of files || []) {
      const item = document.createElement('details');
      const heading = document.createElement('summary'); heading.textContent = `${file.name} ?? ${(file.bytes / 1024).toFixed(1)} KiB`; item.append(heading);
      const remove = document.createElement('button'); remove.type = 'button'; remove.textContent = 'Delete source';
      remove.addEventListener('click', async () => {
        try { draft = await request(`/engineering-inputs/drafts/${draftId}/files/${file.id}`, { method: 'DELETE' }); await showSources(draft.files); show(result, 'Source file deleted from this local draft.'); }
        catch (error) { show(result, error.message); }
      }); item.append(remove);
      const url = `/api/v1/engineering-inputs/drafts/${draftId}/files/${file.id}/source`;
      if (['.png', '.jpg', '.jpeg'].includes(file.suffix)) {
        const image = document.createElement('img'); image.src = url; image.alt = `Original source ${file.name}`; image.style.maxWidth = '100%'; image.style.maxHeight = '320px'; item.append(image);
      } else if (file.suffix === '.pdf') {
        const frame = document.createElement('iframe'); frame.src = url; frame.title = `Original source ${file.name}`; frame.style.width = '100%'; frame.style.height = '360px'; item.append(frame);
      } else {
        const pre = document.createElement('pre');
        try { const response = await fetch(url); if (!response.ok) throw new Error(`HTTP ${response.status}`); pre.textContent = await response.text(); }
        catch (error) { pre.textContent = `Source unavailable: ${error.message}`; }
        item.append(pre);
      }
      sourcePanel.append(item);
    }
  }
  const fields = () => {
    evidence.replaceChildren();
    const type = document.createElement('select');
    type.id = 'engineering-component-type';
    for (const [value, label] of [['shaft', 'Shaft'], ['spacer_collar', 'Spacer collar'], ['mounting_plate', 'Mounting plate']]) {
      const option = document.createElement('option'); option.value = value; option.textContent = label;
      if (draft.component_type === value) option.selected = true;
      type.appendChild(option);
    }
    evidence.append(type);
    for (const name of new Set([...Object.keys(draft.parameters || {}), ...(draft.missing || [])])) {
      const label = document.createElement('label'); label.textContent = `${name} (mm)`;
      const input = name === 'hole_positions_xy_mm' ? document.createElement('textarea') : document.createElement('input');
      if (input.tagName === 'INPUT') { input.type = 'number'; input.step = 'any'; }
      input.dataset.parameter = name;
      if (draft.parameters?.[name] != null) input.value = name === 'hole_positions_xy_mm' ? JSON.stringify(draft.parameters[name]) : draft.parameters[name];
      label.append(input); evidence.append(label);
    }
    const material = document.createElement('label'); material.textContent = 'Material catalog ID (optional)';
    const materialInput = document.createElement('input'); materialInput.id = 'engineering-material-id'; materialInput.value = draft.material_id || '';
    material.append(materialInput); evidence.append(material);
    const notes = document.createElement('p');
    notes.textContent = `${draft.fields.length} evidence fields ?? ${draft.conflicts.length} conflicts ?? ${draft.missing.length} missing ?? ${draft.uncertain_fields.length} uncertain ?? unsupported: ${draft.unsupported_features.join(', ') || 'none detected'}`;
    evidence.append(notes);
  };
  async function ensureDraft() {
    if (!draftId) {
      draft = await request('/engineering-inputs/drafts', { method: 'POST' });
      draftId = draft.id; localStorage.setItem('aerolith-engineering-input-draft', draftId);
    } else if (!draft) { draft = await request(`/engineering-inputs/drafts/${draftId}`); await showSources(draft.files); }
    return draft;
  }
  byId('engineering-upload').addEventListener('click', async () => {
    try {
      if (!fileInput.files.length) throw new Error('Choose a PNG, JPEG, PDF, or text file first.');
      await ensureDraft();
      const form = new FormData(); form.append('file', fileInput.files[0]);
      await request(`/engineering-inputs/drafts/${draftId}/files`, { method: 'POST', body: form });
      draft = await request(`/engineering-inputs/drafts/${draftId}`); await showSources(draft.files);
      show(evidence, 'Input stored locally.');
    } catch (error) { show(evidence, error.message); }
  });
  byId('engineering-add-text').addEventListener('click', async () => {
    try {
      const text = byId('engineering-text').value.trim();
      if (!text) throw new Error('Enter engineering text first.');
      await ensureDraft();
      const form = new FormData(); form.append('file', new Blob([text], { type: 'text/plain' }), 'engineering-notes.txt');
      await request(`/engineering-inputs/drafts/${draftId}/files`, { method: 'POST', body: form });
      draft = await request(`/engineering-inputs/drafts/${draftId}`); await showSources(draft.files);
      show(result, 'Text added to the local draft. Extract it to review dimensions.');
    } catch (error) { show(result, error.message); }
  });
  byId('engineering-process').addEventListener('click', async () => {
    try { await ensureDraft(); draft = await request(`/engineering-inputs/drafts/${draftId}/process`, { method: 'POST' }); didPreview = false; await showSources(draft.files); fields(); show(result, `Extraction status: ${draft.status}`); }
    catch (error) { show(result, error.message); }
  });
  byId('engineering-preview').addEventListener('click', async () => {
    try {
      await ensureDraft();
      const params = {};
      for (const input of evidence.querySelectorAll('[data-parameter]')) params[input.dataset.parameter] = input.dataset.parameter === 'hole_positions_xy_mm' ? JSON.parse(input.value) : Number(input.value);
      const type = evidence.querySelector('#engineering-component-type')?.value || draft.component_type;
      draft = await request(`/engineering-inputs/drafts/${draftId}/review`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ component_type: type, parameters: { ...draft.parameters, ...params }, material_id: byId('engineering-material-id')?.value || null }) });
      const preview = await request(`/engineering-inputs/drafts/${draftId}/preview`);
      didPreview = true;
      show(result, `${preview.component_type}: ${preview.bounds_mm.x.toFixed(2)} ?? ${preview.bounds_mm.y.toFixed(2)} ?? ${preview.bounds_mm.z.toFixed(2)} mm; volume ${preview.volume_mm3.toFixed(2)} mm??. Preview is read only.`);
    } catch (error) { show(result, error.message); }
  });
  byId('engineering-approve').addEventListener('click', async () => {
    try {
      if (!didPreview) throw new Error('Build and review the read-only preview before approving CAD.');
      if (!project || project.family !== 'mechanical_assembly') throw new Error('Activate a mechanical assembly project first.');
      const response = await request(`/engineering-inputs/drafts/${draftId}/approve`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ approved: true, project_id: byId('engineering-component-id').value, expected_revision: project.revision }) });
      project = response.project; fill(); build(); loadArtifacts(project.revision);
      byId('engineering-modify-parameters').value = JSON.stringify(draft.parameters, null, 2);
      show(result, `Approved ${response.component_id} into ${project.id}, revision ${project.revision}.`);
    } catch (error) { show(result, error.message); }
  });
  byId('engineering-modify').addEventListener('click', async () => {
    try {
      if (!project || project.family !== 'mechanical_assembly') throw new Error('Activate the mechanical assembly that contains this component.');
      const componentId = byId('engineering-component-id').value.trim();
      const parameters = JSON.parse(byId('engineering-modify-parameters').value);
      project = await request(`/project/reconstructed-components/${encodeURIComponent(componentId)}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ expected_revision: project.revision, parameters }) });
      fill(); build(); loadArtifacts(project.revision);
      show(result, `Parametric component edit committed as revision ${project.revision}; regenerate or export from this revision.`);
    } catch (error) { show(result, error.message); }
  });
})();

// ?????? Phase 5: Project switcher & new project ?????????????????????????????????????????????????????????????????????????????????????????????????????????
(async function initProjectSwitcher() {
  const switcher = byId('project-switcher');
  const newBtn = byId('new-project-btn');
  if (!switcher) return;
  let activationController = null;
  let creatingProject = false;

  async function refreshProjectList() {
    try {
      const body = await request('/projects');
      if (disposed) return;
      const projects = body.projects || body;
      const activeId = project?.project_id || project?.id || null;
      switcher.innerHTML = '<option value="">??? projects ???</option>';
      for (const p of projects) {
        const pid = p.project_id || p.id || p;
        const opt = document.createElement('option');
        opt.value = pid;
        opt.textContent = p.name || pid;
        if ((activeId && pid === activeId) || p.active === true) {
          opt.selected = true;
        }
        switcher.appendChild(opt);
      }
    } catch (_) { /* silent ??? optional feature */ }
  }
  await refreshProjectList();
  if (disposed) return;

  switcher.addEventListener('change', async () => {
    if (disposed || creatingProject) return;
    const pid = switcher.value;
    if (!pid) return;
    const sequence = ++projectStateSequence;
    activationController?.abort();
    activationController = new AbortController();
    const requestSignal = activationController.signal;
    switcher.disabled = true;
    resetWorkspaceSelection();
    geometryAbortController?.abort();
    disposeMeshes();
    setLoading(`Opening project ${pid}???`);
    setGeometryStatus('loading', `OPENING ${pid.toUpperCase()}`);
    const errBox = byId('error');
    if (errBox) errBox.textContent = '';
    try {
      const result = await request(`/projects/${encodeURIComponent(pid)}/activate`, { method: 'POST', signal: requestSignal });
      if (disposed || sequence !== projectStateSequence) return;
      project = result;
      fill();
      build();
      loadArtifacts(project.revision);
      // Clear session on project switch ??? new project, new conversation context
      sessionStorage.removeItem('aerolith_session_id');
      window.dispatchEvent(new CustomEvent('aerolith:project-switched', { detail: { project_id: pid } }));
    } catch (err) {
      if (disposed || sequence !== projectStateSequence || requestSignal.aborted) return;
      byId('error').textContent = `Could not activate project: ${err.message}`;
      try {
        const current = await request('/project');
        if (disposed || sequence !== projectStateSequence) return;
        project = current;
        fill(); build(); loadArtifacts(project.revision);
      } catch (refreshError) {
        if (!disposed && sequence === projectStateSequence) setLoading(`Could not reload the active project: ${refreshError.message}`, true);
      }
    } finally {
      if (!disposed && sequence === projectStateSequence) switcher.disabled = false;
    }
  }, { signal });

  if (newBtn) {
    newBtn.addEventListener('click', async () => {
      if (disposed || creatingProject) return;
      const name = prompt('Project ID (letters, digits, underscores):');
      if (!name) return;
      const familyId = prompt('Family (spur_gear_pair | mechanical_assembly | electric_vehicle):', 'spur_gear_pair');
      if (!familyId) return;
      creatingProject = true;
      switcher.disabled = true;
      newBtn.disabled = true;
      const sequence = ++projectStateSequence;
      activationController?.abort();
      const errBox = byId('error');
      if (errBox) errBox.textContent = '';
      try {
        const result = await request('/projects', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ project_id: name.trim(), family_id: familyId.trim() }),
        });
        if (disposed || sequence !== projectStateSequence) return;
        resetWorkspaceSelection();
        project = result;
        await refreshProjectList();
        if (disposed || sequence !== projectStateSequence) return;
        fill();
        build();
        loadArtifacts(project.revision);
        sessionStorage.removeItem('aerolith_session_id');
        window.dispatchEvent(new CustomEvent('aerolith:project-switched', { detail: { project_id: project.id } }));
      } catch (err) {
        if (!disposed && sequence === projectStateSequence) byId('error').textContent = `Could not create project: ${err.message}`;
      } finally {
        creatingProject = false;
        if (!disposed && sequence === projectStateSequence) { switcher.disabled = false; newBtn.disabled = false; }
      }
    }, { signal });
  }
})();

// ?????? Phase 5 / Prompt 4: AI Engineering Assistant ??????????????????????????????????????????????????????????????????????????????????????????
(function initAIAssistant() {
  const log = byId('ai-chat-log');
  const input = byId('ai-chat-input');
  const sendBtn = byId('ai-chat-send');
  const statusEl = byId('ai-chat-status');
  const sessionBar = byId('ai-session-bar');
  const modelBadge = byId('ai-model-badge');
  const confirmModal = byId('ai-confirm-modal');
  const confirmMsg = byId('ai-confirm-message');
  const confirmYes = byId('ai-confirm-yes');
  const confirmNo = byId('ai-confirm-no');
  if (!log || !input || !sendBtn) return;

  // Restore session from sessionStorage (survives page reload, cleared on project switch)
  let _sessionId = sessionStorage.getItem('aerolith_session_id') || null;

  (async function loadModelPreflight() {
    try {
      const pre = await request('/assistant/model-preflight');
      if (disposed) return;
      if (modelBadge) {
        modelBadge.textContent = pre.slm_available ? `SLM: ${pre.slm_model}` : 'DETERMINISTIC FALLBACK';
      }
    } catch (_) {
      if (!disposed && modelBadge) modelBadge.textContent = 'DETERMINISTIC';
    }
  })();

  function appendMsg(role, text, meta) {
    const p = document.createElement('p');
    p.className = role === 'user' ? 'msg-user' : 'msg-assistant';
    p.textContent = meta ? `[${meta}] ${text}` : text;
    log.appendChild(p);
    log.scrollTop = log.scrollHeight;
  }

  (async function restoreSavedConversation() {
    if (!_sessionId) return;
    try {
      const conv = await request(`/assistant/conversation/${encodeURIComponent(_sessionId)}`);
      if (disposed) return;
      if (project && conv.project_id && conv.project_id !== project.id) {
        _sessionId = null;
        sessionStorage.removeItem('aerolith_session_id');
        return;
      }
      if (!log.childElementCount && Array.isArray(conv.turns)) {
        for (const t of conv.turns) {
          const meta = t.role === 'assistant' && t.intent ? t.intent : null;
          appendMsg(t.role, t.content, meta);
        }
      }
      if (sessionBar) {
        const warn = conv.is_stale ? ' ?? Context refreshed on next query' : '';
        sessionBar.textContent = `Rev ${conv.current_revision} ?? ${conv.family_id} ?? ${conv.turn_count} turns${warn}`;
      }
    } catch (_) {
      if (!disposed) {
        _sessionId = null;
        sessionStorage.removeItem('aerolith_session_id');
      }
    }
  })();

  async function sendMessage() {
    if (disposed) return;
    const msg = input.value.trim();
    if (!msg) return;
    input.value = '';
    sendBtn.disabled = true;
    if (statusEl) statusEl.textContent = 'Thinking???';
    appendMsg('user', msg);
    try {
      const payload = _sessionId ? { message: msg, session_id: _sessionId } : { message: msg };
      const body = await request('/assistant/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (disposed) return;
      if (body.session_id) {
        _sessionId = body.session_id;
        sessionStorage.setItem('aerolith_session_id', _sessionId);
      }
      if (sessionBar) {
        const warn = body.stale_context_warning ? ' ?? Context refreshed for new revision' : '';
        sessionBar.textContent = `Rev ${body.revision} ?? ${body.family_id}${warn}`;
      }
      const reply = body.reply || body.message || body.response || JSON.stringify(body);
      const tools = Array.isArray(body.tool_calls) && body.tool_calls.length
        ? body.tool_calls.map((t) => t.tool_name).join(', ')
        : null;
      const meta = [body.intent, tools].filter(Boolean).join(' ?? ');
      appendMsg('assistant', reply, meta || null);
      if (statusEl) statusEl.textContent = '';
      // Handle pending action requiring confirmation
      if (body.pending_action && body.requires_confirmation) {
        _pendingAction = body.pending_action;
        if (confirmModal) {
          confirmMsg.textContent = body.pending_action.description || `Confirm: ${JSON.stringify(_pendingAction)}`;
          confirmModal.hidden = false;
        }
      }
    } catch (err) {
      if (!disposed) {
        appendMsg('assistant', `Error: ${err.message}`);
        if (statusEl) statusEl.textContent = '';
      }
    } finally {
      if (!disposed) sendBtn.disabled = false;
    }
  }

  sendBtn.addEventListener('click', sendMessage, { signal });
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMessage(); } }, { signal });

  // Clear session ID and rendered log when user switches project
  window.addEventListener('aerolith:project-switched', () => {
    if (disposed) return;
    _sessionId = null;
    _pendingAction = null;
    sessionStorage.removeItem('aerolith_session_id');
    log.replaceChildren();
    if (confirmModal) confirmModal.hidden = true;
    if (sessionBar) sessionBar.textContent = 'Session cleared ??? new project loaded';
  }, { signal });

  if (confirmYes) {
    confirmYes.addEventListener('click', async () => {
      if (disposed || !_pendingAction || !project) return;
      confirmModal.hidden = true;
      if (statusEl) statusEl.textContent = 'Applying confirmed action???';
      try {
        const confirmPayload = {
          action_type: _pendingAction.action_type,
          parameters: _pendingAction.parameters || {},
          expected_revision: project.revision,
        };
        if (_sessionId) confirmPayload.session_id = _sessionId;
        if (_pendingAction.description) confirmPayload.description = _pendingAction.description;
        const body = await request('/assistant/confirm', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(confirmPayload),
        });
        if (disposed) return;
        project = body;
        fill();
        build();
        loadArtifacts(project.revision);
        if (statusEl) statusEl.textContent = `Action applied. Now at revision ${project.revision}.`;
        appendMsg('assistant', `Done. Design is now at revision ${project.revision}. ??? Accepted`);
      } catch (err) {
        if (!disposed) {
          appendMsg('assistant', `Confirmation failed: ${err.message}`);
          if (statusEl) statusEl.textContent = '';
        }
      } finally {
        _pendingAction = null;
      }
    }, { signal });
  }
  if (confirmNo) {
    confirmNo.addEventListener('click', async () => {
      if (disposed) return;
      if (confirmModal) confirmModal.hidden = true;
      appendMsg('assistant', 'Action cancelled. ??? Rejected');
      // Record rejection in backend if we have an action and revision
      if (_pendingAction && project) {
        try {
          const rejectPayload = {
            action_type: _pendingAction.action_type,
            parameters: _pendingAction.parameters || {},
            expected_revision: project.revision,
            description: `User rejected: ${_pendingAction.description || _pendingAction.action_type}`,
          };
          if (_sessionId) rejectPayload.session_id = _sessionId;
          await request('/assistant/reject', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(rejectPayload),
          });
        } catch (_) { /* silent ??? rejection logging is best-effort */ }
      }
      _pendingAction = null;
    }, { signal });
  }
})();

// ?????? Phase 5: Cost estimation panel ????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????
(function initCostPanel() {
  const refreshBtn = byId('cost-refresh');
  const summaryEl = byId('cost-summary');
  if (!refreshBtn || !summaryEl) return;

  refreshBtn.addEventListener('click', async () => {
    if (disposed) return;
    refreshBtn.disabled = true;
    summaryEl.innerHTML = '<p style="font-size:12px;color:var(--dim)">Loading cost breakdown???</p>';
    try {
      const data = await request('/project/costing');
      if (disposed) return;
      let html = '';
      const unit = data.unit_cost_inr != null ? data.unit_cost_inr : (data.batch_total_inr || 0);
      const batch = data.batch_total_inr != null ? data.batch_total_inr : unit;
      html += `<div class="cost-total">${data.estimate_status === 'PARTIAL' ? 'Partial known-cost subtotal' : 'Estimated unit cost'}: ${data.currency || 'INR'} ${unit.toLocaleString('en-IN', {maximumFractionDigits: 0})}</div>`;
      if (data.batch_size > 1) {
        html += `<div class="cost-item"><span>Batch (??${data.batch_size})</span><span>???${batch.toLocaleString('en-IN', {maximumFractionDigits: 0})}</span></div>`;
      }
      if (data.material_subtotal_inr != null) {
        html += `<div class="cost-item"><span>Material</span><span>???${data.material_subtotal_inr.toLocaleString('en-IN', {maximumFractionDigits: 0})}</span></div>`;
      }
      if (data.machining_subtotal_inr != null) {
        html += `<div class="cost-item"><span>Machining</span><span>???${data.machining_subtotal_inr.toLocaleString('en-IN', {maximumFractionDigits: 0})}</span></div>`;
      }
      if (data.purchased_subtotal_inr != null) {
        html += `<div class="cost-item"><span>Purchased parts</span><span>???${data.purchased_subtotal_inr.toLocaleString('en-IN', {maximumFractionDigits: 0})}</span></div>`;
      }
      if (data.wastage_subtotal_inr > 0) {
        html += `<div class="cost-item"><span>Wastage</span><span>???${data.wastage_subtotal_inr.toLocaleString('en-IN', {maximumFractionDigits: 0})}</span></div>`;
      }
      if (data.labour_cost_inr > 0) {
        html += `<div class="cost-item"><span>Assembly labour</span><span>???${data.labour_cost_inr.toLocaleString('en-IN', {maximumFractionDigits: 0})}</span></div>`;
      }
      if (data.overhead_cost_inr > 0) {
        html += `<div class="cost-item"><span>Overheads</span><span>???${data.overhead_cost_inr.toLocaleString('en-IN', {maximumFractionDigits: 0})}</span></div>`;
      }
      if (Array.isArray(data.assumptions) && data.assumptions.length > 0) {
        html += `<p class="cost-disclaimer">${data.assumptions.join(' ')}</p>`;
      }
      if (data.disclaimer) {
        html += `<p class="cost-disclaimer">${data.disclaimer}</p>`;
      }
      if (data.missing_prices?.length) {
        html += `<p class="cost-disclaimer">Missing prices: ${data.missing_prices.join(', ')}. These items are excluded from the subtotal.</p>`;
      }
      summaryEl.innerHTML = html;
    } catch (err) {
      if (!disposed) summaryEl.innerHTML = `<p style="font-size:12px;color:#812d26">Cost estimate failed: ${err.message}</p>`;
    } finally {
      if (!disposed) refreshBtn.disabled = false;
    }
  }, { signal });
})();

// Revision-bound family-wide BOM; keep the compact list readable and expose details on demand.
(function initBomPanel() {
  const refreshBtn = byId('bom-refresh');
  const summaryEl = byId('bom-summary');
  if (!refreshBtn || !summaryEl) return;
  refreshBtn.addEventListener('click', async () => {
    if (disposed) return;
    refreshBtn.disabled = true;
    summaryEl.replaceChildren(textElement('p', 'Loading current revision BOM???'));
    try {
      const data = await request('/project/bom');
      if (disposed) return;
      summaryEl.replaceChildren(textElement('div', `${data.family_id} ?? Revision ${data.revision} ?? ${data.items.length} line items`, 'cost-total'));
      const list = document.createElement('div');
      for (const item of data.items) {
        list.append(textElement('div', `${item.quantity} ?? ${item.description}`, 'cost-item'));
        const details = document.createElement('details');
        details.className = 'cost-disclaimer';
        details.append(textElement('summary', 'Part, material and mass details'));
        details.append(textElement('p', `ID: ${item.component_id} ?? material: ${item.material_name || 'unknown'} ?? mass: ${item.mass_kg == null ? 'unknown' : `${item.mass_kg} kg (${item.mass_status})`}`));
        details.append(textElement('small', `Source: ${item.source_reference}`));
        list.append(details);
      }
      summaryEl.append(list);
      for (const note of data.unresolved || []) summaryEl.append(textElement('p', note, 'cost-disclaimer'));
    } catch (err) {
      if (!disposed) summaryEl.replaceChildren(textElement('p', `BOM unavailable: ${err.message}`, 'cost-disclaimer'));
    } finally {
      if (!disposed) refreshBtn.disabled = false;
    }
  }, { signal });
})();

// ?????? Prompt 3: Unified engineering assessment, calculations & recommendations ??????
(function initAssessmentPanel() {
  const refreshBtn = byId('assessment-refresh');
  const summaryEl = byId('assessment-summary');
  if (!refreshBtn || !summaryEl) return;

  refreshBtn.addEventListener('click', async () => {
    if (disposed) return;
    refreshBtn.disabled = true;
    summaryEl.innerHTML = '<p style="font-size:12px;color:var(--dim)">Running calculations and assessment???</p>';
    try {
      const [assess, calcs] = await Promise.all([
        request('/project/assessment'),
        request('/project/calculations'),
      ]);
      if (disposed) return;
      let html = `<div class="cost-total">Status: ${assess.overall_status} (R${assess.revision})</div>`;
      if (calcs?.summary) {
        html += `<div class="cost-item"><span>Calculations</span><span>${calcs.summary.calculated}/${calcs.summary.total} calculated</span></div>`;
      }
      for (const chk of assess.checks || []) {
        html += `<div class="cost-item"><span>${chk.check_id}</span><span>${chk.status}</span></div>`;
        if (chk.failure_explanation) {
          html += `<p class="cost-disclaimer" style="color:#812d26">${chk.failure_explanation}</p>`;
        }
      }
      for (const rec of assess.recommendations || []) {
        html += `<p class="cost-disclaimer"><b>Recommendation (${rec.component_id}):</b> ${rec.reason} Suggested ${rec.parameter}: ${rec.current_value} ??? ${rec.suggested_value} ${rec.unit}. ${rec.predicted_effect}</p>`;
      }
      summaryEl.innerHTML = html;
    } catch (err) {
      if (!disposed) summaryEl.innerHTML = `<p style="font-size:12px;color:#812d26">Assessment failed: ${err.message}</p>`;
    } finally {
      if (!disposed) refreshBtn.disabled = false;
    }
  }, { signal });
})();

(function initLocalCadGeneration() {
  const promptInput = byId('slm-cad-prompt'), generateButton = byId('slm-cad-generate'), modifyButton = byId('slm-cad-modify');
  const status = byId('slm-cad-status'), details = byId('slm-cad-details'), parameterList = byId('slm-cad-parameters');
  const applyParameters = byId('slm-cad-apply-parameters'), componentList = byId('slm-cad-components');
  const approveButton = byId('slm-cad-approve'), returnButton = byId('slm-cad-return');
  if (!promptInput || !generateButton || !status || !details) return;
  let pendingProposalId = null;
  let slmMeshes = [];
  const clearPreview = () => {
    buildSequence++; geometryAbortController?.abort(); disposeMeshes();
    for (const mesh of slmMeshes) { scene?.remove(mesh); mesh.geometry?.dispose(); mesh.material?.dispose(); }
    slmMeshes = [];
  };
  const activate = (active) => {
    slmCadActive = active;
    document.body.classList.toggle('slm-cad-mode', active);
    returnButton.hidden = !active;
    required('gear-label').hidden = active;
    document.querySelector('.intro').hidden = active;
    if (active) required('stage-title').textContent = 'GENERATED CAD ASSEMBLY';
    else required('stage-title').textContent = 'ASSEMBLY VIEW';
    if (active) required('rev').textContent = `SLM GENERATED REVISION ${currentRevision}`;
    else if (project) required('rev').textContent = `REVISION ${String(project.revision).padStart(2, '0')}`;
    required('geometry-note').textContent = active ? 'OPEN CASCADE VALIDATED - MM' : 'SAMPLED INVOLUTE - 20 DEG - MM';
  };
  const showPreview = async (draft) => {
    clearPreview(); activate(true);
    const components = draft.document.components || [];
    for (const component of components) {
      const response = await fetch(`${api}/cad/drafts/${draft.id}/components/${encodeURIComponent(component.id)}.stl`);
      if (!response.ok) throw new Error(await response.text());
      const geometry = new STLLoader().parse(await response.arrayBuffer()); geometry.computeVertexNormals();
      const mesh = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({ color: component.id.toLowerCase().includes('lid') ? 0xd8a340 : 0x2386a3, metalness: 0.48, roughness: 0.34 }));
      mesh.name = component.name; mesh.userData = { id: component.id, slmCad: true }; scene.add(mesh); slmMeshes.push(mesh);
    }
    const box = new THREE.Box3(); for (const mesh of slmMeshes) box.expandByObject(mesh);
    const center = box.getCenter(new THREE.Vector3()), size = box.getSize(new THREE.Vector3()), span = Math.max(size.x,size.y,size.z,1);
    controls.target.copy(center); camera.position.set(center.x+span*1.8,center.y-span*2.3,center.z+span*1.7);
    camera.near=Math.max(.01,span/1000);camera.far=span*100;camera.updateProjectionMatrix();controls.update();
  };
  const fill = (draft) => {
    const params=draft.document.parameters||[], components=draft.document.components||[];
    componentList.replaceChildren();
    const title=document.createElement('p'); title.textContent=`Revision ${draft.revision} - ${draft.approved ? 'approved' : 'validated preview'}`; componentList.append(title);
    const hierarchy=draft.hierarchy?.nodes||[];
    const hierarchyById=new Map(hierarchy.map(node=>[node.id,node]));
    const componentById=new Map(components.map(component=>[component.id,component]));
    const appendHierarchy=(parentId,target,depth=0)=>{for(const node of hierarchy.filter(item=>(item.parent_id||null)===(parentId||null))){const row=document.createElement('div');row.style.paddingLeft=`${depth*12}px`;const component=componentById.get(node.id);row.textContent=`${node.kind.toUpperCase()}: ${node.name} (${node.id})${component?` - ${component.operation} - placement ${component.translation.map(v=>Number(v).toFixed(2)).join(', ')} mm`:''}`;componentList.append(row);appendHierarchy(node.id,target,depth+1);}};
    if(hierarchy.length)appendHierarchy(null,componentList);else for (const c of components) { const row=document.createElement('div'); row.textContent=`${c.name} (${c.id}) - ${c.operation} - placement ${c.translation.map(v=>Number(v).toFixed(2)).join(', ')} mm`; componentList.append(row); }
    parameterList.replaceChildren();
    for(const p of params){const label=document.createElement('label');label.textContent=`${p.name} (${p.unit})`;const input=document.createElement('input');input.type='number';input.step='any';input.value=String(p.value);input.dataset.parameter=p.name;label.append(input);parameterList.append(label);}
    applyParameters.disabled=!params.length;
    const b=draft.geometry.bounds_mm; required('stage-title').textContent=`${components.map(c=>c.name).join(' + ')} - REV ${draft.revision}`;
    required('rev').textContent=`SLM GENERATED REVISION ${draft.revision}`;
    required('geometry-rev').textContent=`GENERATED REVISION ${draft.revision}`;
    setLoading('');
    setGeometryStatus('ready', `${draft.geometry.solid_count} GENERATED COMPONENTS - REVISION ${draft.revision}`);
    status.textContent=`${draft.geometry.solid_count} valid solid(s), ${b.x.toFixed(2)} x ${b.y.toFixed(2)} x ${b.z.toFixed(2)} mm; ${draft.geometry.overlap_pairs?.length||0} overlap(s).`;
    details.textContent=JSON.stringify({revision:draft.revision,requirements:draft.requirements,hierarchy:draft.hierarchy,parameters:params,components,plan:draft.plan,operations:draft.document.operations,model_notes:draft.document.model_notes,stages:draft.stages,planning:draft.planning,attempts:draft.attempts},null,2);
    byId('slm-cad-step').disabled=false;byId('slm-cad-stl').disabled=false;modifyButton.disabled=false;
  };
  const renderDraft=async(draft)=>{await showPreview(draft);fill(draft);};
  const generate=async(modify=false)=>{
    const prompt=promptInput.value.trim(); if(prompt.length<8){status.textContent='Describe the part and dimensions.';return;}
    generateButton.disabled=true;modifyButton.disabled=true;status.textContent='Generating with the local SLM and checking actual CAD geometry?';
    try {
      const body={prompt,parent_draft_id:modify&&slmCadDraftId?slmCadDraftId:null,expected_revision:modify&&slmCadDraftId?currentRevision:null};
      const response=await fetch(`${api}/cad/drafts/jobs`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const job=await response.json();
      if(!response.ok)throw new Error(typeof job.detail==='string'?job.detail:JSON.stringify(job.detail||job));
      let draft;const started=Date.now();
      while(Date.now()-started<3*60*60*1000){await new Promise(resolve=>setTimeout(resolve,1500));const stateResponse=await fetch(`${api}/cad/drafts/${job.id}`);if(!stateResponse.ok)throw new Error(await stateResponse.text());draft=await stateResponse.json();if(draft.status!=='generating')break;status.textContent=`SLM engineering stage: ${(draft.current_stage||'working').replaceAll('_',' ')} - constraints, hierarchy, geometry and OCCT checks...`;}
      if(!draft||draft.status==='generating')throw new Error('Generation is still running. The persisted job remains available in this Studio session.');
      if(draft.status!=='preview_ready'){status.textContent=`CAD ${draft.status}: ${draft.error|| (draft.questions||[]).join(' ')}`;details.textContent=JSON.stringify(draft,null,2);return;}
      if(modify&&slmCadDraftId){pendingProposalId=draft.id;approveButton.hidden=false;approveButton.disabled=false;status.textContent=`Validated proposal for revision ${draft.revision}; review it, then approve to apply to the same design.`;}
      else {slmCadDraftId=draft.id;currentRevision=draft.revision;localStorage.setItem('aerolith.slmCadDraftId',draft.id);approveButton.hidden=true;pendingProposalId=null;}
      activeRenderId=draft.id;await renderDraft(draft);
    }catch(error){status.textContent=`Local CAD generation failed: ${error.message}`;}finally{generateButton.disabled=false;modifyButton.disabled=!slmCadDraftId;}
  };
  let currentRevision=1,activeRenderId=null;
  generateButton.addEventListener('click',()=>{slmCadDraftId=null;pendingProposalId=null;void generate(false);},{signal});
  modifyButton.addEventListener('click',()=>void generate(true),{signal});
  approveButton.addEventListener('click',async()=>{if(!pendingProposalId)return;approveButton.disabled=true;try{const r=await fetch(`${api}/cad/drafts/${slmCadDraftId}/approve`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({proposal_id:pendingProposalId,expected_revision:currentRevision})});const d=await r.json();if(!r.ok)throw new Error(JSON.stringify(d.detail||d));pendingProposalId=null;activeRenderId=slmCadDraftId;currentRevision=d.revision;approveButton.hidden=true;await renderDraft(d);status.textContent=`Applied to the same design as revision ${d.revision}. Geometry regenerated and validated.`;}catch(e){status.textContent=`Approval failed: ${e.message}`;approveButton.disabled=false;}},{signal});
  returnButton.addEventListener('click',()=>{clearPreview();activate(false);build();},{signal});
  const download=async(format)=>{const id=activeRenderId||slmCadDraftId;if(!id)return;try{const r=await fetch(`${api}/cad/drafts/${id}/export.${format}`);if(!r.ok)throw new Error(await r.text());const u=URL.createObjectURL(await r.blob());const a=document.createElement('a');a.href=u;a.download=`aerolith-cad-${id}.${format}`;a.click();URL.revokeObjectURL(u);}catch(e){status.textContent=`${format.toUpperCase()} export failed: ${e.message}`;}};
  byId('slm-cad-step').addEventListener('click',()=>void download('step'),{signal});byId('slm-cad-stl').addEventListener('click',()=>void download('stl'),{signal});
  applyParameters.addEventListener('click',async()=>{const values=Object.fromEntries([...parameterList.querySelectorAll('input[data-parameter]')].map(i=>[i.dataset.parameter,Number(i.value)]));try{const r=await fetch(`${api}/cad/drafts/${slmCadDraftId}/parameters`,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({parameters:values})});const d=await r.json();if(!r.ok)throw new Error(JSON.stringify(d.detail||d));activeRenderId=slmCadDraftId;currentRevision=d.revision;await renderDraft(d);}catch(e){status.textContent=`Parameter edit failed: ${e.message}`;}},{signal});
  const saved=new URLSearchParams(location.search).get('cadDraftId')||localStorage.getItem('aerolith.slmCadDraftId');
  if(saved){fetch(`${api}/cad/drafts/${saved}`).then(r=>r.ok?r.json():null).then(async d=>{if(!d||d.status!=='preview_ready'||disposed)return;slmCadDraftId=d.id;activeRenderId=d.id;currentRevision=d.revision;await renderDraft(d);}).catch(()=>{});}
})();
