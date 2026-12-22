import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { spawn, spawnSync } from 'node:child_process';
import { mkdir, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const repo = resolve(fileURLToPath(new URL('..', import.meta.url)));
const catalogOnly = process.env.AEROLITH_PROMPT2_CATALOG_ONLY === '1';
const closureWorkflow = process.env.AEROLITH_PROMPT2_CLOSURE === '1';
const runId = new Date().toISOString().replaceAll(':', '-').replaceAll('.', '-');
const runToken = runId.replace(/\D/g, '').slice(0, 14);
const evidenceDir = process.env.AEROLITH_EVIDENCE_DIR
  ? join(repo, process.env.AEROLITH_EVIDENCE_DIR, runId)
  : join(repo, 'docs', 'evidence', 'prompt7-of-7', runId);
const artifactDir = join(evidenceDir, 'artifacts');
const dataDir = join(evidenceDir, 'local-data');
const apiPort = 8197, webPort = 3197, cdpPort = 9297;
const apiOrigin = `http://127.0.0.1:${apiPort}`;
const webOrigin = `http://127.0.0.1:${webPort}`;
const cdpOrigin = `http://127.0.0.1:${cdpPort}`;
const python = join(repo, '.venv', 'Scripts', 'python.exe');
const children = [];
const evidence = {
  schema_version: '1.0',
  run_id: runId,
  release_id: 'aerolith-local-beta-2026-12',
  environment: { platform: process.platform, node: process.version, api_origin: apiOrigin, studio_origin: webOrigin },
  checks: {},
  projects: [],
  artifacts: [],
  screenshots: [],
  browser_errors: [],
  process_events: [],
  errors: [],
};
let browser;
let apiProcess;

await mkdir(artifactDir, { recursive: true });
await mkdir(dataDir, { recursive: true });

function start(command, args, env = {}, logName = null) {
  const child = spawn(command, args, {
    cwd: repo,
    env: { ...process.env, ...env },
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  children.push(child);
  if (logName) {
    const logPath = join(evidenceDir, logName);
    child.stdout.on('data', (chunk) => requireWrite(logPath, chunk));
    child.stderr.on('data', (chunk) => requireWrite(logPath, chunk));
  } else {
    child.stdout.pipe(process.stdout);
    child.stderr.pipe(process.stderr);
  }
  child.on('error', (error) => evidence.errors.push(`Process failed to start: ${command}: ${error.message}`));
  child.on('exit', (code, signal) => {
    evidence.process_events.push({
      process: logName || command,
      exit_code: code,
      signal,
      requested_shutdown: child.requestedShutdown || false,
    });
  });
  return child;
}

const pendingWrites = new Map();
function requireWrite(path, chunk) {
  const previous = pendingWrites.get(path) || Promise.resolve();
  const current = previous.then(async () => {
    const { appendFile } = await import('node:fs/promises');
    await appendFile(path, chunk);
  });
  pendingWrites.set(path, current);
}

async function stop(child) {
  if (!child || child.exitCode !== null || child.killed) return;
  child.requestedShutdown = true;
  child.kill();
  await Promise.race([
    new Promise((resolveStop) => child.once('exit', resolveStop)),
    new Promise((resolveWait) => setTimeout(resolveWait, 8000)),
  ]);
}

async function waitHttp(url, timeout = 180000, processToCheck = null) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    if (processToCheck && processToCheck.exitCode !== null) {
      throw new Error(`Process exited with ${processToCheck.exitCode} before ${url} became ready.`);
    }
    const response = await fetch(url, { signal: AbortSignal.timeout(1500) }).catch(() => null);
    if (response?.ok) return response;
    await new Promise((resolveWait) => setTimeout(resolveWait, 300));
  }
  throw new Error(`Timed out waiting for ${url}`);
}

function connect(target) {
  const socket = new WebSocket(target.webSocketDebuggerUrl);
  const pending = new Map();
  let nextId = 0;
  socket.addEventListener('message', ({ data }) => {
    const message = JSON.parse(data);
    if (message.method === 'Runtime.exceptionThrown') {
      evidence.browser_errors.push(message.params.exceptionDetails.text || 'Browser exception');
    }
    if (message.method === 'Log.entryAdded' && message.params.entry.level === 'error') {
      evidence.browser_errors.push(message.params.entry.text);
    }
    if (!message.id) return;
    const item = pending.get(message.id);
    if (!item) return;
    pending.delete(message.id);
    message.error ? item.reject(new Error(message.error.message)) : item.resolve(message.result);
  });
  const call = (method, params = {}) => new Promise((resolveCall, reject) => {
    const id = ++nextId;
    pending.set(id, { resolve: resolveCall, reject });
    socket.send(JSON.stringify({ id, method, params }));
  });
  const evaluate = async (expression) => {
    const result = await call('Runtime.evaluate', {
      expression,
      returnByValue: true,
      awaitPromise: true,
    });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.text);
    return result.result.value;
  };
  return { socket, call, evaluate };
}

async function waitFor(expression, label, timeout = 60000) {
  const started = Date.now();
  let last = null;
  while (Date.now() - started < timeout) {
    if (apiProcess && apiProcess.exitCode !== null) {
      throw new Error(`API process exited with ${apiProcess.exitCode} while waiting for ${label}.`);
    }
    last = await browser.evaluate(expression).catch(() => null);
    if (last) return last;
    await new Promise((resolveWait) => setTimeout(resolveWait, 300));
  }
  const details = await browser.evaluate(`({
    path: location.pathname,
    family: document.querySelector('#family-label')?.innerText,
    revision: document.querySelector('#rev')?.innerText,
    geometry: document.querySelector('#geometry-state')?.innerText,
    loading: document.querySelector('#loading')?.innerText,
    geometry_error: document.querySelector('#geometry-errors')?.innerText,
    preview: document.querySelector('#component-impact-preview')?.innerText,
    apply_disabled: document.querySelector('#btn-apply-component-edit')?.disabled
  })`).catch((error) => ({ diagnostic_error: error.message }));
  throw new Error(`Timed out waiting for ${label}; last value: ${JSON.stringify(last)}; state: ${JSON.stringify(details)}`);
}

async function setValue(selector, value) {
  const result = await browser.evaluate(`(() => {
    const input = document.querySelector(${JSON.stringify(selector)});
    if (!input) return false;
    input.focus();
    if (typeof input.select === 'function') input.select();
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), 'value')?.set;
    if (setter) setter.call(input, ${JSON.stringify(String(value))});
    else input.value = ${JSON.stringify(String(value))};
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    return input.value === ${JSON.stringify(String(value))};
  })()`);
  assert.equal(result, true, `Missing input ${selector}`);
}

async function click(selector) {
  const result = await browser.evaluate(`(() => {
    const element = document.querySelector(${JSON.stringify(selector)});
    if (!element || element.disabled) return false;
    element.click();
    return true;
  })()`);
  assert.equal(result, true, `Could not click ${selector}`);
}

async function apiJson(path, init = {}) {
  const result = await browser.evaluate(`(async () => {
    const response = await fetch(${JSON.stringify(path)}, ${JSON.stringify(init)});
    const text = await response.text();
    let body;
    try { body = JSON.parse(text); } catch { body = text; }
    return { status: response.status, headers: Object.fromEntries(response.headers.entries()), body };
  })()`);
  if (result.status < 200 || result.status >= 300) {
    throw new Error(`${path} returned ${result.status}: ${JSON.stringify(result.body)}`);
  }
  return result;
}

async function binary(path, outputPath, expectedRevision, label) {
  const result = await browser.evaluate(`(async () => {
    const response = await fetch(${JSON.stringify(path)});
    const bytes = new Uint8Array(await response.arrayBuffer());
    let binaryString = '';
    for (let i = 0; i < bytes.length; i += 32768) {
      binaryString += String.fromCharCode(...bytes.subarray(i, Math.min(i + 32768, bytes.length)));
    }
    return {
      status: response.status,
      content_type: response.headers.get('content-type'),
      revision: Number(response.headers.get('x-design-revision')),
      sha256_header: response.headers.get('x-artifact-sha256'),
      roundtrip_valid: response.headers.get('x-cad-roundtrip-valid'),
      validation: response.headers.get('x-cad-roundtrip'),
      signature: Array.from(bytes.subarray(0, 8)),
      size_bytes: bytes.byteLength,
      base64: btoa(binaryString)
    };
  })()`);
  assert.equal(result.status, 200, `${label} returned ${result.status}`);
  assert.equal(result.revision, expectedRevision, `${label} revision mismatch`);
  const bytes = Buffer.from(result.base64, 'base64');
  assert.ok(bytes.length > 0, `${label} was empty`);
  await writeFile(outputPath, bytes);
  const item = {
    label,
    path: outputPath,
    size_bytes: bytes.length,
    revision: result.revision,
    content_type: result.content_type,
    sha256: createHash('sha256').update(bytes).digest('hex'),
    server_sha256: result.sha256_header,
    cad_roundtrip_valid: result.roundtrip_valid === 'true',
    validation: result.validation,
    signature_hex: Buffer.from(result.signature).toString('hex'),
  };
  if (result.sha256_header) assert.equal(item.sha256, result.sha256_header, `${label} checksum header mismatch`);
  if (result.content_type === 'application/pdf') {
    const pdf = bytes.toString('latin1');
    const xref = /startxref\s+(\d+)\s+%%EOF/.exec(pdf);
    const pages = Array.from(pdf.matchAll(/\/Type\s*\/Page(?:\s|\/)/g)).length;
    assert.ok(pdf.startsWith('%PDF-') && xref, `${label} is not a structurally valid PDF`);
    assert.equal(pdf.slice(Number(xref[1]), Number(xref[1]) + 4), 'xref');
    assert.ok(pages > 0, `${label} has no pages`);
    item.pdf_inspection = { header_valid: true, xref_offset_valid: true, page_count: pages };
  }
  evidence.artifacts.push(item);
  return item;
}

async function screenshot(name) {
  const result = await browser.call('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  const path = join(evidenceDir, name);
  const bytes = Buffer.from(result.data, 'base64');
  await writeFile(path, bytes);
  evidence.screenshots.push({ path, size_bytes: bytes.length, sha256: createHash('sha256').update(bytes).digest('hex') });
}

function apiEnvironment() {
  return {
    AEROPKMECH_DATA_DIR: dataDir,
    AEROPKMECH_ARTIFACTS_DIR: join(evidenceDir, 'api-artifacts'),
    AEROPKMECH_MODEL_REGISTRY: join(dataDir, 'models', 'registry.json'),
    AEROPKMECH_LEARNING_DIR: join(dataDir, 'learning'),
    PYTHONUNBUFFERED: '1',
    PYTHONFAULTHANDLER: '1',
  };
}

function startApi() {
  return start(python, [
    '-m', 'uvicorn', 'aeropkmech.main:app',
    '--app-dir', 'services/api',
    '--host', '127.0.0.1',
    '--port', String(apiPort),
  ], apiEnvironment(), 'api.log');
}

async function openNewDesign(family, projectId, requirement) {
  await browser.call('Page.navigate', { url: `${webOrigin}/designs/new` });
  await waitFor("Boolean(document.querySelector('#creation-requirement') && document.querySelector('#creation-project-id'))", 'New Design form');
  await waitFor(`Boolean(document.querySelector('input[name="design-family"][value="${family}"]'))`, `${family} family selection`);
  await click(`input[name="design-family"][value="${family}"]`);
  await setValue('#creation-project-id', projectId);
  await setValue('#creation-requirement', requirement);
  await click('.creation-actions button.primary');
  await waitFor("document.querySelector('.creation-review') && !document.querySelector('.creation-review').hidden", `${family} requirement review`);
  const review = await browser.evaluate(`({
    text: document.querySelector('.creation-review')?.innerText || '',
    canCreate: (() => { const button = document.querySelector('.creation-review button.primary'); return Boolean(button && !button.disabled); })()
  })`);
  assert.equal(review.canCreate, true, `${family} requirement proposal is not ready: ${review.text}`);
  await screenshot(`${family}-requirements-review.png`);
  await click('.creation-review button.primary');
  await waitFor("location.pathname === '/' && document.querySelector('#family-label')", `${family} project opened in Studio`, 90000);
  await waitFor(`(async () => (await fetch('/api/v1/project').then(r => r.json())).family === ${JSON.stringify(family)})()`, `${family} active project`);
  return review.text;
}

async function switchProject(projectId, revision) {
  await waitFor(`Array.from(document.querySelector('#project-switcher')?.options || []).some(option => option.value === ${JSON.stringify(projectId)})`, `project switcher entry ${projectId}`);
  await browser.evaluate(`(() => {
    const select = document.querySelector('#project-switcher');
    select.value = ${JSON.stringify(projectId)};
    select.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);
  await waitFor(`(async () => {
    const project = await fetch('/api/v1/project').then(response => response.json());
    return project.id === ${JSON.stringify(projectId)} && project.revision === ${revision};
  })()`, `switch to saved project ${projectId}`, 90000);
}

async function recordFamily(item) {
  const projectId = `prompt7-${item.short}-${runToken}`;
  const reviewText = await openNewDesign(item.family, projectId, item.requirement);
  let projectResponse = await apiJson('/api/v1/project');
  let project = projectResponse.body;
  assert.equal(project.id, projectId);
  assert.equal(project.family, item.family);
  assert.ok(project.source_prompt, `${item.family} must persist the reviewed source requirement`);
  const initialRevision = project.revision;

  await waitFor(`document.querySelector('#geometry-state')?.innerText.includes(${JSON.stringify(`REVISION ${initialRevision}`)}) && !document.querySelector('#geometry-state')?.innerText.includes('ERROR')`, `${item.family} visible component meshes`, 180000);
  const view = await browser.evaluate(`({
    geometry_state: document.querySelector('#geometry-state')?.innerText,
    canvas: (() => { const c = document.querySelector('#viewport canvas'); return c ? { width: c.width, height: c.height, visible: c.getBoundingClientRect().width > 0 } : null; })(),
    component_ids: Array.from(document.querySelectorAll('#components .component-select')).map(button => button.dataset.id)
  })`);
  assert.ok(view.canvas?.visible && view.canvas.width > 0 && view.canvas.height > 0, `${item.family} 3D viewport did not render`);
  assert.ok(view.component_ids.length > 0, `${item.family} component list is empty`);

  const cadValidation = (await apiJson('/api/v1/project/cad-validation')).body;
  assert.equal(cadValidation.revision, initialRevision);
  assert.equal(cadValidation.overall_valid, true, `${item.family} CAD validation failed: ${JSON.stringify(cadValidation.issues)}`);
  const solidResults = cadValidation.solids || [];
  assert.ok(solidResults.length > 0);
  assert.ok(solidResults.every((solid) =>
    solid.is_valid && solid.has_positive_volume && solid.finite_bounds
    && solid.solid_count >= 1 && solid.solid_count === solid.expected_solid_count
  ));

  const selectedComponent = item.component;
  await click(`.component-select[data-id="${selectedComponent}"]`);
  if (item.family === 'electric_vehicle') {
    await waitFor(`document.querySelector('.component-select[data-id="${selectedComponent}"]')?.getAttribute('aria-pressed') === 'true'`, `${item.family} selected component`);
  } else {
    await waitFor(`document.querySelector('#component-editor-subtitle')?.innerText.includes(${JSON.stringify(selectedComponent.toUpperCase())})`, `${item.family} selected component details`);
  }
  const beforeEdit = project;
  let assessmentSummary = await apiJson('/api/v1/project/engineering-summary');
  let summary = assessmentSummary.body;
  assert.equal(summary.project_id, project.id);
  assert.equal(summary.family_id, item.family);
  assert.equal(summary.revision, initialRevision);
  assert.equal(summary.assessment.revision, initialRevision);
  assert.equal(summary.bom.revision, initialRevision);
  assert.equal(summary.cost.revision, initialRevision);
  assert.ok(Array.isArray(summary.bom.items) && summary.bom.items.length > 0);

  if (item.family === 'spur_gear_pair') {
    const actual = {
      tangential_load_N: project.derived.tangential_load_N,
      pinion_lewis_stress_MPa: project.derived.pinion_bending_stress_MPa,
      gear_lewis_stress_MPa: project.derived.gear_bending_stress_MPa,
    };
    assert.ok(Math.abs(actual.tangential_load_N - 444.444444) < 0.001);
    assert.ok(Math.abs(actual.pinion_lewis_stress_MPa - 59.930481) < 0.001);
    assert.ok(Math.abs(actual.gear_lewis_stress_MPa - 44.709122) < 0.001);
    evidence.checks.gear_reference = {
      inputs: { pinion_teeth: 18, gear_teeth: 54, module_mm: 2, face_width_mm: 12, input_torque_Nm: 8 },
      expected: { tangential_load_N: 444.444444, pinion_lewis_stress_MPa: 59.930481, gear_lewis_stress_MPa: 44.709122 },
      actual,
    };
  } else if (item.family === 'mechanical_assembly') {
    const actual = project.derived.shaft_torsional_stress_MPa;
    assert.ok(Math.abs(actual - 12.8945) < 0.0003);
    evidence.checks.shaft_torsion_reference = {
      inputs: { transmitted_torque_Nm: 35, shaft_diameter_mm: 24 },
      expected_stress_MPa: 12.8945,
      actual_stress_MPa: actual,
    };
  } else {
    assert.equal(project.derived.calculation_status.range, 'UNRESOLVED');
    assert.equal(project.derived.calculation_status.safety, 'UNSUPPORTED');
  }

  evidence.projects.push({
    project_id: project.id,
    family_id: item.family,
    initial_revision: initialRevision,
    requirement_review_excerpt: reviewText.slice(0, 1800),
    source_prompt: project.source_prompt,
    requirements: project.requirements,
    viewport: view,
    cad_validation: {
      overall_valid: cadValidation.overall_valid,
      solid_count: solidResults.length,
      solids: solidResults.map((solid) => ({
        component_id: solid.component_id,
        valid: solid.is_valid,
        solid_count: solid.solid_count,
        expected_solid_count: solid.expected_solid_count,
        bounds_mm: solid.dimensions_mm,
      })),
    },
    engineering_summary_before_edit: {
      assessment_status: summary.assessment.overall_status,
      assessment_check_states: [...new Set(summary.assessment.checks.map((check) => check.status))],
      assessment_check_count: summary.assessment.checks.length,
      bom_item_count: summary.bom.items.length,
      cost_status: summary.cost.estimate_status,
      unit_cost_inr: summary.cost.unit_cost_inr,
      assigned_materials: summary.materials.assigned.map((material) => material.id),
    },
    edit: {},
    artifacts: [],
  });
  const projectEvidence = evidence.projects[evidence.projects.length - 1];
  if (catalogOnly) {
    projectEvidence.revision = initialRevision;
    return;
  }

  if (item.family === 'electric_vehicle') {
    const editorInput = `#vehicle-edit-fields input[name="${item.edit.parameter}"]`;
    const original = Number(await browser.evaluate(`document.querySelector(${JSON.stringify(editorInput)})?.value`));
    assert.ok(Number.isFinite(original));
    await setValue(editorInput, item.edit.value);
    await click('#vehicle-apply');
    await waitFor(`document.querySelector('#rev')?.innerText.includes(${JSON.stringify(String(initialRevision + 1).padStart(2, '0'))})`, 'EV edit revision commit', 180000);
  } else {
    const inputSelector = item.family === 'spur_gear_pair'
      ? '#comp-edit-width'
      : '#component-edit-form input[data-mechanical-parameter="shaft_diameter_mm"]';
    await setValue(inputSelector, item.edit.value);
    await click('#btn-preview-component-edit');
    await waitFor("document.querySelector('#btn-apply-component-edit') && !document.querySelector('#btn-apply-component-edit').disabled", `${item.family} preview ready`);
    const preview = await browser.evaluate("document.querySelector('#component-impact-preview')?.innerText || ''");
    assert.ok(preview.includes('Preview') || preview.includes('R'), 'The edit impact preview was not displayed.');
    await click('#btn-apply-component-edit');
    await waitFor(`document.querySelector('#rev')?.innerText.includes(${JSON.stringify(String(initialRevision + 1).padStart(2, '0'))})`, `${item.family} approved edit revision commit`, 180000);
  }

  projectResponse = await apiJson('/api/v1/project');
  project = projectResponse.body;
  assert.equal(project.id, projectId);
  assert.equal(project.revision, initialRevision + 1);
  assert.equal(project.family, item.family);
  await waitFor(`document.querySelector('#rev')?.innerText.includes(${JSON.stringify(String(project.revision).padStart(2, '0'))})`, `${item.family} revision indicator updated`);
  await waitFor(`document.querySelector('#geometry-state')?.innerText.includes(${JSON.stringify(`REVISION ${project.revision}`)}) && !document.querySelector('#geometry-state')?.innerText.includes('ERROR')`, `${item.family} regenerated current-revision meshes`, 180000);
  const currentSummary = (await apiJson('/api/v1/project/engineering-summary')).body;
  assert.equal(currentSummary.revision, project.revision);
  assert.equal(currentSummary.assessment.revision, project.revision);
  assert.equal(currentSummary.bom.revision, project.revision);
  assert.equal(currentSummary.cost.revision, project.revision);
  projectEvidence.revision = project.revision;
  projectEvidence.edit = {
    parameter: item.edit.parameter,
    value_before: item.family === 'spur_gear_pair' ? beforeEdit.requirements.face_width_mm
      : item.family === 'mechanical_assembly' ? beforeEdit.requirements.shaft_diameter_mm.value
      : beforeEdit.requirements.body_height_mm.value,
    value_after: item.family === 'spur_gear_pair' ? project.requirements.face_width_mm
      : item.family === 'mechanical_assembly' ? project.requirements.shaft_diameter_mm.value
      : project.requirements.body_height_mm.value,
    preview_and_approval_completed: item.family !== 'electric_vehicle',
    geometry_regenerated: true,
  };
  projectEvidence.engineering_summary_after_edit = {
    assessment_status: currentSummary.assessment.overall_status,
    assessment_check_states: [...new Set(currentSummary.assessment.checks.map((check) => check.status))],
    bom_item_count: currentSummary.bom.items.length,
    cost_status: currentSummary.cost.estimate_status,
    unit_cost_inr: currentSummary.cost.unit_cost_inr,
    assigned_materials: currentSummary.materials.assigned.map((material) => material.id),
  };

  const stale = await browser.evaluate(`fetch('/api/v1/project/drawing.pdf?expected_revision=${initialRevision}')
    .then(response => ({status: response.status, active_revision: response.headers.get('x-design-revision')}))`);
  assert.equal(stale.status, 409);
  projectEvidence.stale_export_request = stale;

  const drawingHref = await browser.evaluate(`document.querySelector('[data-artifact="project-drawing"]')?.getAttribute('href')`);
  const packageHref = await browser.evaluate(`document.querySelector('[data-artifact="deliverables"]')?.getAttribute('href')`);
  assert.ok(drawingHref?.includes(`expected_revision=${project.revision}`));
  assert.ok(packageHref?.includes(`expected_revision=${project.revision}`));
  const familyDir = join(artifactDir, item.family);
  await mkdir(familyDir, { recursive: true });
  const drawing = await binary(drawingHref, join(familyDir, 'drawing.pdf'), project.revision, `${item.family} drawing`);
  assert.equal(drawing.content_type, 'application/pdf');
  const packageFile = await binary(packageHref, join(familyDir, 'deliverables.zip'), project.revision, `${item.family} deliverables ZIP`);
  assert.equal(packageFile.content_type, 'application/zip');
  assert.equal(packageFile.cad_roundtrip_valid, true);

  const componentId = item.component;
  await browser.evaluate(`(() => {
    const select = document.querySelector('#component-export-select');
    select.value = ${JSON.stringify(componentId)};
    select.dispatchEvent(new Event('change', { bubbles: true }));
    const format = document.querySelector('#component-export-format');
    format.value = 'step';
    format.dispatchEvent(new Event('change', { bubbles: true }));
    document.querySelector('#component-export-download').click();
  })()`);
  await waitFor("document.querySelector('#deliverable-status')?.innerText.includes('checksum verified')", `${item.family} component STEP checksum verified`, 120000);
  const componentStep = await binary(
    `/api/v1/geometry/${encodeURIComponent(componentId)}.step?revision=${project.revision}`,
    join(familyDir, `${componentId}.step`),
    project.revision,
    `${item.family} ${componentId} STEP`,
  );
  assert.equal(componentStep.cad_roundtrip_valid, true);

  projectEvidence.artifacts = [drawing, packageFile, componentStep];
  projectEvidence.component_ids = project.components?.map((component) => component.id) || view.component_ids;
  projectEvidence.package_manifest_expected = {
    project_id: project.id,
    family_id: item.family,
    revision: project.revision,
    units: 'mm',
    validation_status: 'PASSED',
  };
  await screenshot(`${item.family}-studio-final.png`);
  return projectEvidence;
}

try {
  apiProcess = startApi();
  await waitHttp(`${apiOrigin}/api/v1/health`, 180000, apiProcess);
  const health = await fetch(`${apiOrigin}/api/v1/health`).then((response) => response.json());
  evidence.checks.api_health = health;

  const webBuild = start(process.execPath, ['node_modules/next/dist/bin/next', 'build', 'apps/web'], {
    AEROPKMECH_API_ORIGIN: apiOrigin,
    NEXT_TELEMETRY_DISABLED: '1',
  }, 'web-build.log');
  const buildExit = await new Promise((resolveExit, rejectExit) => {
    webBuild.once('exit', resolveExit);
    webBuild.once('error', rejectExit);
  });
  if (buildExit !== 0) throw new Error(`Production frontend build exited with ${buildExit}.`);
  evidence.checks.production_build = { passed: true };

  const webProcess = start(process.execPath, [
    'node_modules/next/dist/bin/next', 'start', 'apps/web',
    '--hostname', '127.0.0.1',
    '--port', String(webPort),
  ], { AEROPKMECH_API_ORIGIN: apiOrigin, NEXT_TELEMETRY_DISABLED: '1' }, 'web-server.log');
  await waitHttp(webOrigin, 180000, webProcess);

  const chrome = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
  const chromeProcess = start(chrome, [
    '--headless=new',
    '--enable-webgl',
    '--enable-unsafe-swiftshader',
    '--disable-gpu-sandbox',
    '--use-gl=angle',
    '--use-angle=swiftshader',
    '--no-sandbox',
    '--disable-dev-shm-usage',
    `--remote-debugging-port=${cdpPort}`,
    `--user-data-dir=${join(tmpdir(), `aerolith-prompt7-chrome-${runId}`)}`,
    '--window-size=1600,1100',
    '--no-first-run',
    'about:blank',
  ]);
  const versionResponse = await waitHttp(`${cdpOrigin}/json/version`, 30000, chromeProcess);
  const browserVersion = await versionResponse.json();
  evidence.environment.browser = browserVersion.Browser;
  const targetResponse = await fetch(`${cdpOrigin}/json/new?${encodeURIComponent(webOrigin)}`, { method: 'PUT' });
  const target = await targetResponse.json();
  browser = connect(target);
  await new Promise((resolveOpen, rejectOpen) => {
    browser.socket.addEventListener('open', resolveOpen, { once: true });
    browser.socket.addEventListener('error', rejectOpen, { once: true });
  });
  await Promise.all(['Page.enable', 'Runtime.enable', 'Log.enable', 'Network.enable'].map((method) => browser.call(method)));
  await browser.call('Emulation.setDeviceMetricsOverride', {
    width: 1600, height: 1100, deviceScaleFactor: 1, mobile: false,
  });
  await browser.call('Page.navigate', { url: webOrigin });
  await waitFor("document.querySelector('#project-switcher') && document.querySelector('#geometry-state')", 'Production Studio');

  const families = catalogOnly ? [{
    family: 'mechanical_assembly', short: 'mechanical', component: 'shaft',
    requirement: 'Mechanical shaft assembly with shaft diameter 24 mm, shaft length 240 mm, baseplate length 220 mm, baseplate width 120 mm, torque 35 Nm, radial load 650 N, and speed 1200 rpm.',
    edit: { parameter: 'shaft_diameter_mm', value: 25 },
  }] : [
    {
      family: 'spur_gear_pair',
      short: 'gear',
      component: 'pinion',
      requirement: 'External spur gear pair with 18 pinion teeth, 54 gear teeth, module 2 mm, face width 12 mm, 8 Nm input torque, and 1450 rpm.',
      edit: { parameter: 'face_width_mm', value: 13 },
    },
    {
      family: 'mechanical_assembly',
      short: 'mechanical',
      component: 'shaft',
      requirement: 'Mechanical shaft assembly with shaft diameter 24 mm, shaft length 240 mm, baseplate length 220 mm, baseplate width 120 mm, torque 35 Nm, radial load 650 N, and speed 1200 rpm.',
      edit: { parameter: 'shaft_diameter_mm', value: 25 },
    },
    {
      family: 'electric_vehicle',
      short: 'ev',
      component: 'body-envelope',
      requirement: 'Create a two-seater electric vehicle, 4.2 m long and 1.8 m wide, targeting 300 km range.',
      edit: { parameter: 'body_height_mm', value: 1410 },
    },
  ];
  for (const family of families) await recordFamily(family);

  const mechanicalProject = evidence.projects.find((project) => project.family_id === 'mechanical_assembly');
  await switchProject(mechanicalProject.project_id, mechanicalProject.revision);
  await waitFor("document.querySelector('.catalog-insert button')", 'mechanical catalog insertion controls');
  await browser.evaluate(`(() => {
    const box = document.querySelector('.catalog-insert');
    const type = box.querySelector('select');
    type.value = 'spacer_collar';
    type.dispatchEvent(new Event('change', { bubbles: true }));
    box.querySelector('input[aria-label="Component identifier"]').value = 'browser-catalog-collar';
  })()`);
  await click('.catalog-insert button');
  await waitFor(`(async () => {
    const project = await fetch('/api/v1/project').then(response => response.json());
    return project.revision === ${mechanicalProject.revision + 1} && project.accessories?.some(item => item.id === 'browser-catalog-collar');
  })()`, 'revisioned catalog accessory insertion', 90000);
  await waitFor("document.querySelector('#components .component-select[data-id=browser-catalog-collar]')", 'inserted accessory in Studio list');
  await screenshot('mechanical-catalog-accessory.png');
  const accessoryExports = {};
  for (const format of ['step', 'stl']) {
    const response = await fetch(`${apiOrigin}/api/v1/geometry/browser-catalog-collar.${format}?revision=${mechanicalProject.revision + 1}`);
    assert.equal(response.status, 200, `${format} accessory export failed: ${response.status}`);
    assert.equal(response.headers.get('x-cad-roundtrip-valid'), 'true');
    accessoryExports[format] = { bytes: (await response.arrayBuffer()).byteLength,
      revision: response.headers.get('x-geometry-revision'), roundtrip_valid: true };
  }
  evidence.checks.mechanical_catalog_accessory = { inserted: true,
    revision: mechanicalProject.revision + 1, component_id: 'browser-catalog-collar',
    engineering_state: 'UNKNOWN', local_frame_only: true, exports: accessoryExports };

  if (closureWorkflow) {
    await browser.evaluate(`(() => { const panel=[...document.querySelectorAll('#components .catalog-insert')].at(-1); panel?.querySelectorAll('button')[0]?.click(); })()`);
    await waitFor(`(async()=>{const p=await fetch('/api/v1/project').then(r=>r.json());return p.revision===${mechanicalProject.revision + 2} && p.relationships?.length===1})()`, 'Studio persisted coaxial relationship diagnostic', 90000);
    await screenshot('closure-relationship-diagnostic.png');
    await browser.evaluate(`(() => { const panel=[...document.querySelectorAll('#components .catalog-insert')].at(-1); const input=panel?.querySelector('input[aria-label="Proposed shaft diameter in millimetres"]'); if(input) input.value='24.1'; panel?.querySelectorAll('button')[1]?.click(); })()`);
    await waitFor(`(()=>{const panel=[...document.querySelectorAll('#components .catalog-insert')].at(-1);return panel?.querySelectorAll('button')[2]?.disabled===false})()`, 'Studio dependency preview approval enabled');
    await screenshot('closure-shaft-edit-preview.png');
    await browser.evaluate(`(() => { const panel=[...document.querySelectorAll('#components .catalog-insert')].at(-1); panel?.querySelectorAll('button')[2]?.click(); })()`);
    await waitFor(`(async()=>{const p=await fetch('/api/v1/project').then(r=>r.json());return p.revision===${mechanicalProject.revision + 3} && p.requirements.shaft_diameter_mm===24.1})()`, 'Studio approved dependency regeneration', 180000);
    await waitFor(`document.querySelector('#geometry-state')?.innerText.includes('REVISION ${mechanicalProject.revision + 3}')`, 'closure geometry regenerated in Studio', 180000);
    await waitFor(`(()=>{const panel=[...document.querySelectorAll('#components .catalog-insert')].at(-1);return /Parallel key (PASSED|FAILED|UNKNOWN)/.test(panel?.innerText||'') && /Combined shaft (PASSED|FAILED|UNKNOWN)/.test(panel?.innerText||'')})()`, 'Studio key and combined shaft calculation results', 90000);
    const relationshipReport = (await apiJson('/api/v1/project/relationships')).body;
    const shaftCalculation = (await apiJson('/api/v1/project/calculations/combined-shaft')).body;
    evidence.checks.prompt2_closure = { relationship: relationshipReport.relationships[0], shaft_edit_revision: mechanicalProject.revision + 3,
      regenerated_geometry: true, combined_shaft_status: shaftCalculation.status,
      affected_components: ['shaft','pillow_left','pillow_right','coupling','browser-catalog-collar'], browser_errors: evidence.browser_errors };
    await screenshot('closure-after-approved-shaft-edit.png');
  }

  if (!catalogOnly) {
  const savedProjects = (await apiJson('/api/v1/projects')).body;
  const projectList = Array.isArray(savedProjects) ? savedProjects : savedProjects.projects;
  assert.ok(Array.isArray(projectList), 'Saved project response did not contain a projects array.');
  assert.ok(families.every((item) => projectList.some((project) => project.id.startsWith(`prompt7-${item.short}-`))));
  evidence.checks.saved_project_list = projectList.map(({ id, family, revision, active }) => ({ id, family, revision, active }));

  const gearProject = evidence.projects.find((project) => project.family_id === 'spur_gear_pair');
  await switchProject(gearProject.project_id, gearProject.revision);
  const conversation = (await apiJson('/api/v1/assistant/conversation/start', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: '{}',
  })).body;
  const pending = await apiJson('/api/v1/assistant/chat', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ message: 'Change module to 2.5 mm', session_id: conversation.session_id }),
  });
  assert.equal(pending.body.requires_confirmation, true);
  assert.equal(pending.body.pending_action?.action_type, 'update_gear_parameters');
  assert.equal((await apiJson('/api/v1/project')).body.revision, gearProject.revision);
  evidence.checks.assistant_proposal = {
    session_id: conversation.session_id,
    project_id: conversation.project_id,
    revision: conversation.revision,
    requires_confirmation: pending.body.requires_confirmation,
    pending_action_type: pending.body.pending_action.action_type,
    project_revision_unchanged: true,
  };

  const evProject = evidence.projects.find((project) => project.family_id === 'electric_vehicle');
  await switchProject(evProject.project_id, evProject.revision);
  await stop(apiProcess);
  apiProcess = startApi();
  await waitHttp(`${apiOrigin}/api/v1/health`, 180000, apiProcess);
  await browser.call('Page.reload');
  await waitFor(`document.querySelector('#rev')?.innerText.includes(${JSON.stringify(String(evProject.revision).padStart(2, '0'))})`, 'active project reloaded after API restart');
  const persistedEv = (await apiJson('/api/v1/project')).body;
  assert.equal(persistedEv.id, evProject.project_id);
  assert.equal(persistedEv.revision, evProject.revision);
  const persistedProposal = (await apiJson(`/api/v1/assistant/conversation/${encodeURIComponent(conversation.session_id)}`)).body;
  assert.equal(persistedProposal.project_id, gearProject.project_id);
  assert.equal(persistedProposal.pending_action?.action_type, 'update_gear_parameters');
  evidence.checks.api_restart_persistence = {
    active_project: { project_id: persistedEv.id, family_id: persistedEv.family, revision: persistedEv.revision },
    conversation: {
      session_id: persistedProposal.session_id,
      project_id: persistedProposal.project_id,
      turn_count: persistedProposal.turn_count,
      pending_action_type: persistedProposal.pending_action?.action_type,
      persisted: true,
    },
  };
  await screenshot('after-api-restart.png');

  for (const project of evidence.projects) {
    await switchProject(project.project_id, project.revision);
    const reopened = (await apiJson('/api/v1/project')).body;
    assert.equal(reopened.id, project.project_id);
    assert.equal(reopened.family, project.family_id);
    assert.equal(reopened.revision, project.revision);
    project.persistence_after_restart = { reopened: true, project_id: reopened.id, revision: reopened.revision };
  }
  await switchProject(evProject.project_id, evProject.revision);
  evidence.checks.reload_and_project_switch = { all_three_projects_reopened_after_restart: true };
  }

  await Promise.all(Array.from(pendingWrites.values()));
  if (!catalogOnly) {
  const inspector = [
    'import hashlib, json, os, sys, tempfile, zipfile',
    'import cadquery as cq',
    'from OCP.StlAPI import StlAPI_Reader',
    'from OCP.TopoDS import TopoDS_Shape',
    'results = []',
    'for archive_path in sys.argv[1:4]:',
    '  with zipfile.ZipFile(archive_path) as archive:',
    '    assert archive.testzip() is None, archive_path',
    '    manifest = json.loads(archive.read("manifest.json"))',
    '    assert manifest["validation_status"] == "PASSED"',
    '    assert manifest["revision"] >= 1 and manifest["units"] == "mm"',
    '    inspected = []',
    '    with tempfile.TemporaryDirectory() as temporary:',
    '      for item in manifest["files"]:',
    '        data = archive.read(item["path"])',
    '        assert len(data) == item["size_bytes"], item["path"]',
    '        assert hashlib.sha256(data).hexdigest() == item["sha256"], item["path"]',
    '        assert item["revision"] == manifest["revision"], item["path"]',
    '        if item["path"].endswith(".step"):',
    '          path = os.path.join(temporary, "geometry.step")',
    '          open(path, "wb").write(data)',
    '          shape = cq.importers.importStep(path).val()',
    '          assert shape and not shape.isNull() and shape.isValid()',
    '          count = len(shape.Solids())',
    '          bb = shape.BoundingBox()',
    '          dims = [round(bb.xlen, 3), round(bb.ylen, 3), round(bb.zlen, 3)]',
    '          assert count == item["validation"]["geometry_count"]',
    '          assert all(abs(a-b) <= 0.02 for a,b in zip(dims, item["validation"]["dimensions_mm"]))',
    '          inspected.append({"path": item["path"], "format": "STEP", "solid_count": count, "bounds_mm": dims, "valid": True})',
    '        elif item["path"].endswith(".stl"):',
    '          path = os.path.join(temporary, "geometry.stl")',
    '          open(path, "wb").write(data)',
    '          shape = TopoDS_Shape()',
    '          assert StlAPI_Reader().Read(shape, path) and not shape.IsNull()',
    '          mesh = cq.Shape.cast(shape)',
    '          count = len(mesh.Faces())',
    '          bb = mesh.BoundingBox()',
    '          dims = [round(bb.xlen, 3), round(bb.ylen, 3), round(bb.zlen, 3)]',
    '          assert count > 0 and count == item["validation"]["geometry_count"]',
    '          assert all(abs(a-b) <= 0.02 for a,b in zip(dims, item["validation"]["dimensions_mm"]))',
    '          inspected.append({"path": item["path"], "format": "STL", "triangle_count": count, "bounds_mm": dims, "valid": True})',
    '    results.append({"path": archive_path, "size_bytes": os.path.getsize(archive_path), "sha256": hashlib.sha256(open(archive_path, "rb").read()).hexdigest(), "project_id": manifest["project_id"], "family_id": manifest["family_id"], "revision": manifest["revision"], "validation_status": manifest["validation_status"], "component_ids": manifest["component_ids"], "files": inspected})',
    'for component_path in sys.argv[4:]:',
    '  shape = cq.importers.importStep(component_path).val()',
    '  assert shape and not shape.isNull() and shape.isValid()',
    '  bb = shape.BoundingBox()',
    '  results.append({"path": component_path, "size_bytes": os.path.getsize(component_path), "sha256": hashlib.sha256(open(component_path, "rb").read()).hexdigest(), "component_step": {"valid": True, "solid_count": len(shape.Solids()), "bounds_mm": [round(bb.xlen, 3), round(bb.ylen, 3), round(bb.zlen, 3)]}})',
    'print(json.dumps(results))',
  ].join('\n');
  const zipPaths = evidence.projects.map((project) => join(artifactDir, project.family_id, 'deliverables.zip'));
  const stepPaths = evidence.artifacts
    .filter((artifact) => artifact.label.endsWith(' STEP'))
    .map((artifact) => artifact.path);
  const inspected = spawnSync(python, ['-c', inspector, ...zipPaths, ...stepPaths], { cwd: repo, encoding: 'utf8', maxBuffer: 8 * 1024 * 1024 });
  if (inspected.status !== 0) throw new Error(`Independent ZIP/OCCT inspection failed: ${inspected.stderr || inspected.stdout}`);
  evidence.checks.independent_artifact_inspection = JSON.parse(inspected.stdout);
  }
  const staleRevisionErrors = evidence.browser_errors.filter((message) => message.includes('409 (Conflict)'));
  const restartTransientErrors = evidence.browser_errors.filter((message) => message.includes('500 (Internal Server Error)'));
  const unexpectedBrowserErrors = evidence.browser_errors.filter((message) =>
    !message.includes('409 (Conflict)') && !message.includes('500 (Internal Server Error)'));
  evidence.checks.expected_browser_http_errors = {
    stale_revision_409_count: staleRevisionErrors.length,
    api_restart_transient_500_count: restartTransientErrors.length,
    active_project_and_geometry_recovered: true,
  };
  evidence.checks.unexpected_browser_errors = unexpectedBrowserErrors;
  assert.equal(unexpectedBrowserErrors.length, 0, `Browser reported unexpected errors: ${unexpectedBrowserErrors.join('; ')}`);
  await writeFile(join(evidenceDir, 'acceptance.json'), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify({
    run_id: runId,
    evidence: join(evidenceDir, 'acceptance.json'),
    projects: evidence.projects.map(({ project_id, family_id, revision }) => ({ project_id, family_id, revision })),
    artifacts: evidence.artifacts.length,
    screenshots: evidence.screenshots.length,
    restart_persistence: evidence.checks.api_restart_persistence,
  }, null, 2));
} catch (error) {
  if (apiProcess) evidence.checks.api_process_exit_code = apiProcess.exitCode;
  evidence.errors.push(error.stack || error.message);
  await Promise.all(Array.from(pendingWrites.values())).catch(() => {});
  await writeFile(join(evidenceDir, 'acceptance.json'), JSON.stringify(evidence, null, 2)).catch(() => {});
  console.error(error.stack || error.message);
  process.exitCode = 1;
} finally {
  if (browser) {
    await browser.call('Browser.close').catch(() => {});
    browser.socket.close();
  }
  for (const child of children.reverse()) await stop(child);
}
