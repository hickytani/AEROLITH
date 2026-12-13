import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { mkdir, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const repo = resolve(fileURLToPath(new URL('..', import.meta.url)));
const runId = new Date().toISOString().replaceAll(':', '-').replaceAll('.', '-');
const evidenceDir = join(repo, 'docs', 'evidence', 'prompt6-of-7', runId);
const artifactDir = join(evidenceDir, 'artifacts');
const dataDir = join(evidenceDir, 'local-data');
const apiPort = 8186, webPort = 3186, cdpPort = 9286;
const apiOrigin = `http://127.0.0.1:${apiPort}`;
const webOrigin = `http://127.0.0.1:${webPort}`;
const cdpOrigin = `http://127.0.0.1:${cdpPort}`;
const children = [];
const evidence = {
  run_id: runId,
  api_origin: apiOrigin,
  studio_origin: webOrigin,
  checks: {},
  artifacts: [],
  screenshots: [],
  errors: [],
};
await mkdir(artifactDir, { recursive: true });
await mkdir(dataDir, { recursive: true });

function start(command, args, env = {}) {
  const child = spawn(command, args, {
    cwd: repo,
    env: { ...process.env, ...env },
    windowsHide: true,
    stdio: 'inherit',
  });
  children.push(child);
  child.on('error', (error) => evidence.errors.push(`Process failed to start: ${command}: ${error.message}`));
  return child;
}

function stop(child) {
  if (!child || child.exitCode !== null || child.killed) return Promise.resolve();
  child.kill();
  child.unref();
  return new Promise((resolveStop) => setTimeout(resolveStop, 500));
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
  const activeRequests = new Map();
  let lastNetworkActivity = Date.now();
  let nextId = 0;
  socket.addEventListener('message', ({ data }) => {
    const message = JSON.parse(data);
    if (message.method === 'Network.requestWillBeSent') {
      activeRequests.set(message.params.requestId, message.params.request.url);
    }
    if (message.method === 'Network.loadingFinished' || message.method === 'Network.loadingFailed') {
      activeRequests.delete(message.params.requestId);
    }
    if (message.method?.startsWith('Network.')) lastNetworkActivity = Date.now();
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
  const waitForNetworkIdle = async (timeout = 15000, quietPeriod = 2500) => {
    const started = Date.now();
    while (Date.now() - started < timeout) {
      if (activeRequests.size === 0 && Date.now() - lastNetworkActivity >= quietPeriod) {
        return { idle: true, remaining_requests: [] };
      }
      await new Promise((resolveWait) => setTimeout(resolveWait, 250));
    }
    return { idle: false, remaining_requests: Array.from(activeRequests.values()) };
  };
  return { socket, call, evaluate, waitForNetworkIdle };
}

async function screenshot(browser, name) {
  const image = await browser.call('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  const path = join(evidenceDir, name);
  await writeFile(path, Buffer.from(image.data, 'base64'));
  evidence.screenshots.push({ path, size_bytes: Buffer.byteLength(image.data, 'base64') });
}

async function waitFor(browser, expression, label, timeout = 45000) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    if (await browser.evaluate(expression).catch(() => false)) return;
    await new Promise((resolveWait) => setTimeout(resolveWait, 250));
  }
  const state = await browser.evaluate(`({
    url: location.href,
    family: document.querySelector('#family-label')?.innerText,
    revision: document.querySelector('#artifact-revision')?.innerText,
    status: document.querySelector('#deliverable-status')?.innerText
  })`).catch((error) => ({ error: error.message }));
  throw new Error(`Timed out waiting for ${label}: ${JSON.stringify(state)}`);
}

async function saveBrowserResponse(browser, relativePath, outputPath, expectedRevision) {
  const result = await browser.evaluate(`(async () => {
    const response = await fetch(${JSON.stringify(relativePath)});
    const bytes = new Uint8Array(await response.arrayBuffer());
    let binary = '';
    for (let offset = 0; offset < bytes.length; offset += 32768) {
      binary += String.fromCharCode(...bytes.subarray(offset, Math.min(offset + 32768, bytes.length)));
    }
    return {
      status: response.status,
      content_type: response.headers.get('content-type'),
      revision: Number(response.headers.get('x-design-revision')),
      sha256: response.headers.get('x-artifact-sha256'),
      roundtrip_valid: response.headers.get('x-cad-roundtrip-valid'),
      validation: response.headers.get('x-cad-roundtrip'),
      signature: Array.from(bytes.subarray(0, 8)),
      size_bytes: bytes.byteLength,
      base64: btoa(binary)
    };
  })()`);
  assert.equal(result.status, 200, `${relativePath}: ${JSON.stringify(result)}`);
  assert.equal(result.revision, expectedRevision);
  const bytes = Buffer.from(result.base64, 'base64');
  await writeFile(outputPath, bytes);
  const artifact = {
    path: outputPath,
    size_bytes: bytes.length,
    revision: result.revision,
    content_type: result.content_type,
    sha256: result.sha256,
    cad_roundtrip_valid: result.roundtrip_valid,
    validation_header: result.validation,
    signature_hex: Buffer.from(result.signature).toString('hex'),
  };
  if (result.content_type === 'application/pdf') {
    const pdf = bytes.toString('latin1');
    const startXref = /startxref\s+(\d+)\s+%%EOF/.exec(pdf);
    const pageCount = Array.from(pdf.matchAll(/\/Type\s*\/Page(?:\s|\/)/g)).length;
    assert.ok(pdf.startsWith('%PDF-') && startXref, `Invalid PDF structure: ${outputPath}`);
    assert.equal(pdf.slice(Number(startXref[1]), Number(startXref[1]) + 4), 'xref');
    assert.ok(pageCount > 0, `PDF has no page objects: ${outputPath}`);
    artifact.pdf_validation = { valid_header: true, xref_offset_valid: true, page_count: pageCount };
  }
  evidence.artifacts.push(artifact);
  return artifact;
}

function apiEnvironment() {
  return {
    AEROPKMECH_DATA_DIR: dataDir,
    AEROPKMECH_ARTIFACTS_DIR: join(evidenceDir, 'api-artifacts'),
    AEROPKMECH_MODEL_REGISTRY: join(dataDir, 'models', 'registry.json'),
    AEROPKMECH_LEARNING_DIR: join(dataDir, 'learning'),
    PYTHONUNBUFFERED: '1',
  };
}

const python = join(repo, '.venv', 'Scripts', 'python.exe');
function startApi() {
  return start(python, [
    '-m', 'uvicorn', 'aeropkmech.main:app',
    '--app-dir', 'services/api',
    '--host', '127.0.0.1',
    '--port', String(apiPort),
  ], apiEnvironment());
}

let browser;
try {
  let apiProcess = startApi();
  await waitHttp(`${apiOrigin}/api/v1/health`, 180000, apiProcess);

  const webBuild = start(process.execPath, ['node_modules/next/dist/bin/next', 'build', 'apps/web'], {
    AEROPKMECH_API_ORIGIN: apiOrigin,
    NEXT_TELEMETRY_DISABLED: '1',
  });
  await new Promise((resolveBuild, rejectBuild) => {
    webBuild.once('exit', (code) => code === 0
      ? resolveBuild()
      : rejectBuild(new Error(`Next.js production build exited with ${code}`)));
    webBuild.once('error', rejectBuild);
  });
  start(process.execPath, [
    'node_modules/next/dist/bin/next', 'start', 'apps/web',
    '--hostname', '127.0.0.1',
    '--port', String(webPort),
  ], { AEROPKMECH_API_ORIGIN: apiOrigin, NEXT_TELEMETRY_DISABLED: '1' });
  await waitHttp(webOrigin);

  const chrome = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
  start(chrome, [
    '--headless=new',
    '--enable-webgl',
    '--use-angle=swiftshader',
    '--no-sandbox',
    '--disable-dev-shm-usage',
    `--remote-debugging-port=${cdpPort}`,
    `--user-data-dir=${join(tmpdir(), `aerolith-prompt6-chrome-${runId}`)}`,
    '--window-size=1440,1000',
    '--no-first-run',
    'about:blank',
  ]);
  await waitHttp(`${cdpOrigin}/json/version`);
  const target = await fetch(`${cdpOrigin}/json/new?${encodeURIComponent(webOrigin)}`, { method: 'PUT' }).then((response) => response.json());
  browser = connect(target);
  await new Promise((resolveOpen, rejectOpen) => {
    browser.socket.addEventListener('open', resolveOpen, { once: true });
    browser.socket.addEventListener('error', rejectOpen, { once: true });
  });
  await Promise.all(['Page.enable', 'Runtime.enable', 'Network.enable'].map((method) => browser.call(method)));
  await browser.call('Emulation.setDeviceMetricsOverride', {
    width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false,
  });
  await browser.call('Page.navigate', { url: webOrigin });
  await waitFor(browser, "!!document.querySelector('#component-export-download')", 'Studio deliverables panel');

  const expectedFamilies = [
    { family: 'spur_gear_pair', label: 'Gear', component: 'pinion' },
    { family: 'mechanical_assembly', label: 'Mechanical', component: null },
    { family: 'electric_vehicle', label: 'EV', component: null },
  ];
  for (const item of expectedFamilies) {
    const initialized = await browser.evaluate(`(async () => {
      const response = await fetch('/api/v1/project/initialize', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ family_id: ${JSON.stringify(item.family)} })
      });
      if (!response.ok) throw new Error(await response.text());
      return response.json();
    })()`);
    await browser.call('Page.reload');
    await waitFor(browser, `document.querySelector('#rev')?.innerText.includes(${JSON.stringify(String(initialized.revision))})`, `${item.label} saved revision in Studio`);
    await waitFor(browser, `document.querySelector('[data-artifact="project-drawing"]')?.getAttribute('href').includes(${JSON.stringify(`expected_revision=${initialized.revision}`)})`, `${item.label} revision-bound drawing link`, 120000);
    await waitFor(
      browser,
      `document.querySelector('#geometry-state')?.innerText.includes(${JSON.stringify(`REVISION ${initialized.revision}`)}) && !document.querySelector('#geometry-state')?.innerText.includes('ERROR')`,
      `${item.label} current-revision component meshes`,
      120000,
    );

    const current = await browser.evaluate("fetch('/api/v1/project').then(response => response.json())");
    assert.equal(current.family, item.family);
    assert.equal(current.revision, initialized.revision);
    let componentIds = current.components?.map((component) => component.id) ?? [];
    if (item.family === 'spur_gear_pair') {
      const actual = {
        tangential_load_N: current.derived.tangential_load_N,
        pinion_lewis_stress_MPa: current.derived.pinion_bending_stress_MPa,
        gear_lewis_stress_MPa: current.derived.gear_bending_stress_MPa,
      };
      assert.ok(Math.abs(actual.tangential_load_N - 444.444) < 0.001);
      assert.ok(Math.abs(actual.pinion_lewis_stress_MPa - 59.930) < 0.001);
      assert.ok(Math.abs(actual.gear_lewis_stress_MPa - 44.709) < 0.001);
      evidence.checks.gear_reference_calculations = {
        inputs: { teeth: [18, 54], module_mm: 2, face_width_mm: 12, torque_Nm: 8 },
        expected: { tangential_load_N: 444.444, pinion_lewis_stress_MPa: 59.930, gear_lewis_stress_MPa: 44.709 },
        actual,
      };
    } else if (item.family === 'mechanical_assembly') {
      const actual = current.derived.shaft_torsional_stress_MPa;
      assert.ok(Math.abs(actual - 12.8945) < 0.0003);
      evidence.checks.shaft_torsion_reference = {
        inputs: { torque_Nm: 35, diameter_mm: 24 },
        expected_stress_MPa: 12.8945,
        actual_stress_MPa: actual,
      };
    } else {
      const vehicleManifest = await browser.evaluate("fetch('/api/v1/vehicle/manifest.json').then(response => response.json())");
      componentIds = vehicleManifest.components.map((component) => component.id);
    }
    const drawingHref = await browser.evaluate("document.querySelector('[data-artifact=\"project-drawing\"]')?.getAttribute('href')");
    const packageHref = await browser.evaluate("document.querySelector('[data-artifact=\"deliverables\"]')?.getAttribute('href')");
    assert.ok(drawingHref.includes(`expected_revision=${current.revision}`), `${item.label} drawing link must be revision-bound`);
    assert.ok(packageHref.includes(`expected_revision=${current.revision}`), `${item.label} package link must be revision-bound`);

    const familyDir = join(artifactDir, item.family);
    await mkdir(familyDir, { recursive: true });
    const drawing = await saveBrowserResponse(
      browser,
      drawingHref,
      join(familyDir, 'drawing.pdf'),
      current.revision,
    );
    assert.equal(drawing.content_type, 'application/pdf');
    assert.equal(drawing.signature_hex.slice(0, 10), '255044462d');

    const bundle = await saveBrowserResponse(
      browser,
      packageHref,
      join(familyDir, 'deliverables.zip'),
      current.revision,
    );
    assert.equal(bundle.content_type, 'application/zip');
    assert.equal(bundle.cad_roundtrip_valid, 'true');
    evidence.checks[item.family] = {
      project_id: current.id,
      revision: current.revision,
      drawing: { path: drawing.path, size_bytes: drawing.size_bytes, valid_pdf_signature: true },
      package: { path: bundle.path, size_bytes: bundle.size_bytes, roundtrip_valid: bundle.cad_roundtrip_valid },
      component_ids: componentIds,
    };

    const stale = await browser.evaluate(`fetch('/api/v1/project/drawing.pdf?expected_revision=${current.revision - 1}')
      .then(response => ({ status: response.status, current_revision: response.headers.get('x-design-revision') }))`);
    assert.equal(stale.status, 409);
    evidence.checks[item.family].stale_request = stale;

    const componentId = item.component ?? await browser.evaluate(`(async () => {
      const select = document.querySelector('#component-export-select');
      return select?.options[0]?.value || '';
    })()`);
    await browser.evaluate(`(() => {
      const select = document.querySelector('#component-export-select');
      select.value = ${JSON.stringify(componentId)};
      select.dispatchEvent(new Event('change', { bubbles: true }));
      document.querySelector('#component-export-format').value = 'step';
      document.querySelector('#component-export-download').click();
    })()`);
    await waitFor(browser, "document.querySelector('#deliverable-status')?.innerText.includes('checksum verified')", `${item.label} component STEP export`);
    const indexed = await browser.evaluate("fetch('/api/v1/artifacts').then(response => response.json())");
    const componentArtifact = indexed.artifacts.find((artifact) =>
      artifact.kind === componentId && artifact.filename.endsWith('.step') &&
      artifact.revision === current.revision && !artifact.stale);
    assert.ok(componentArtifact, `${item.label} component STEP should be indexed at active revision`);
    const componentExport = await saveBrowserResponse(
      browser,
      `/api/v1/geometry/${encodeURIComponent(componentId)}.step?revision=${current.revision}`,
      join(familyDir, `${componentId}.step`),
      current.revision,
    );
    assert.equal(componentExport.cad_roundtrip_valid, 'true');
    evidence.checks[item.family].component_step = {
      component_id: componentId,
      path: componentExport.path,
      size_bytes: componentExport.size_bytes,
      revision: componentExport.revision,
      cad_roundtrip_valid: componentExport.cad_roundtrip_valid,
      checksum_verified_by_studio: true,
    };
    await screenshot(browser, `${item.family}-studio.png`);
  }

  const beforeRestart = await browser.evaluate("fetch('/api/v1/project').then(response => response.json())");
  await stop(apiProcess);
  apiProcess = null;
  await new Promise((resolveWait) => setTimeout(resolveWait, 500));
  apiProcess = startApi();
  await waitHttp(`${apiOrigin}/api/v1/health`, 180000, apiProcess);
  await browser.call('Page.reload');
  await waitFor(browser, `document.querySelector('#rev')?.innerText.includes(${JSON.stringify(String(beforeRestart.revision))})`, 'reloaded project after API restart');
  await waitFor(
    browser,
    `document.querySelector('#geometry-state')?.innerText.includes(${JSON.stringify(`REVISION ${beforeRestart.revision}`)}) && !document.querySelector('#geometry-state')?.innerText.includes('ERROR')`,
    'current-revision component meshes after API restart',
    120000,
  );
  const afterRestart = await browser.evaluate("fetch('/api/v1/project').then(response => response.json())");
  assert.equal(afterRestart.id, beforeRestart.id);
  assert.equal(afterRestart.revision, beforeRestart.revision);
  const artifactIndex = await browser.evaluate("fetch('/api/v1/artifacts').then(response => response.json())");
  assert.ok(artifactIndex.artifacts.some((artifact) =>
    artifact.kind === 'project-deliverables' && artifact.revision === afterRestart.revision && !artifact.stale));
  evidence.checks.server_restart_persistence = {
    project_id: afterRestart.id,
    revision_before: beforeRestart.revision,
    revision_after: afterRestart.revision,
    current_deliverable_retained: true,
  };
  await screenshot(browser, 'post-restart-studio.png');

  const pyInspection = [
    'import json, sys, zipfile',
    'result = []',
    'for path in sys.argv[1:]:',
    '  with zipfile.ZipFile(path) as archive:',
    '    assert archive.testzip() is None, path',
    '    manifest = json.loads(archive.read("manifest.json"))',
    '    assert manifest["validation_status"] == "PASSED", path',
    '    assert all(item["revision"] == manifest["revision"] for item in manifest["files"]), path',
    '    assert archive.read("drawing.pdf").startswith(b"%PDF-"), path',
    '    geometry = [item for item in manifest["files"] if item["path"].endswith((".step", ".stl"))]',
    '    assert geometry and all(item["validation"]["valid"] for item in geometry), path',
    '    result.append({"path": path, "size_bytes": __import__("os").path.getsize(path), "project_id": manifest["project_id"], "family_id": manifest["family_id"], "revision": manifest["revision"], "validation_status": manifest["validation_status"], "component_ids": manifest["component_ids"], "geometry_validation": [{"path": item["path"], "result": item["validation"]} for item in geometry]})',
    'print(json.dumps(result))',
  ].join('\n');
  const zipPaths = expectedFamilies.map((item) => join(artifactDir, item.family, 'deliverables.zip'));
  const inspected = spawnSync(python, ['-c', pyInspection, ...zipPaths], { cwd: repo, encoding: 'utf8' });
  if (inspected.status !== 0) throw new Error(`ZIP artifact inspection failed: ${inspected.stderr}`);
  evidence.zip_inspection = JSON.parse(inspected.stdout);
  await writeFile(join(evidenceDir, 'acceptance.json'), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify({
    run_id: runId,
    evidence: join(evidenceDir, 'acceptance.json'),
    families: Object.keys(evidence.checks),
    artifacts: evidence.artifacts.length,
    restart_persistence: evidence.checks.server_restart_persistence,
  }, null, 2));
} catch (error) {
  evidence.errors.push(error.stack || error.message);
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
