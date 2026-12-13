import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdir, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const repo = resolve(fileURLToPath(new URL('..', import.meta.url)));
const runId = new Date().toISOString().replaceAll(':', '-').replaceAll('.', '-');
const runDir = join(repo, 'artifacts', `prompt5-browser-${runId}`);
const evidenceDir = join(repo, 'docs', 'evidence', 'prompt5-of-7', runId);
const dataDir = join(runDir, 'data');
const apiPort = 8185, webPort = 3185, cdpPort = 9285;
const apiOrigin = `http://127.0.0.1:${apiPort}`, webOrigin = `http://127.0.0.1:${webPort}`, cdpOrigin = `http://127.0.0.1:${cdpPort}`;
const children = [];
const evidence = { run_id: runId, api_origin: apiOrigin, web_origin: webOrigin, screenshots: [], checks: {}, errors: [] };
await mkdir(evidenceDir, { recursive: true });
await mkdir(dataDir, { recursive: true });

function start(command, args, env = {}) {
  const child = spawn(command, args, { cwd: repo, env: { ...process.env, ...env }, windowsHide: true, stdio: 'ignore' });
  children.push(child);
  child.on('exit', (code) => { if (code !== null && code !== 0) evidence.errors.push(`Process exited with ${code}: ${command}`); });
  return child;
}
async function waitHttp(url, timeout = 90000) {
  const startAt = Date.now();
  while (Date.now() - startAt < timeout) {
    const response = await fetch(url, { signal: AbortSignal.timeout(1500) }).catch(() => null);
    if (response?.ok) return response;
    await new Promise((resolveWait) => setTimeout(resolveWait, 300));
  }
  throw new Error(`Timed out waiting for ${url}`);
}
function connect(target) {
  const socket = new WebSocket(target.webSocketDebuggerUrl), pending = new Map(); let nextId = 0;
  socket.addEventListener('message', ({ data }) => {
    const msg = JSON.parse(data);
    if (!msg.id) return;
    const item = pending.get(msg.id); if (!item) return; pending.delete(msg.id);
    msg.error ? item.reject(new Error(msg.error.message)) : item.resolve(msg.result);
  });
  const call = (method, params = {}) => new Promise((resolveCall, reject) => { const id = ++nextId; pending.set(id, { resolve: resolveCall, reject }); socket.send(JSON.stringify({ id, method, params })); });
  const evaluate = async (expression) => {
    const result = await call('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.text);
    return result.result.value;
  };
  return { socket, call, evaluate };
}
async function screenshot(browser, name) {
  const image = await browser.call('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  const path = join(evidenceDir, name); await writeFile(path, Buffer.from(image.data, 'base64')); evidence.screenshots.push(path);
}
async function waitFor(browser, expression, label, timeout = 30000) {
  const startAt = Date.now();
  while (Date.now() - startAt < timeout) {
    if (await browser.evaluate(expression).catch(() => false)) return;
    await new Promise((resolveWait) => setTimeout(resolveWait, 250));
  }
  const state = await browser.evaluate("({url:location.href,rev:document.querySelector('#rev')?.innerText,assessment:document.querySelector('#assessment-summary')?.innerText,bom:document.querySelector('#bom-summary')?.innerText,errors:document.querySelectorAll('#assessment-summary .loading-error').length})").catch((error) => ({ error: error.message }));
  throw new Error(`Timed out waiting for ${label}: ${JSON.stringify(state)}`);
}

try {
  const py = join(repo, '.venv', 'Scripts', 'python.exe');
  start(py, ['-m', 'uvicorn', 'aeropkmech.main:app', '--app-dir', 'services/api', '--host', '127.0.0.1', '--port', String(apiPort)], {
    AEROPKMECH_DATA_DIR: dataDir, AEROPKMECH_ARTIFACTS_DIR: join(runDir, 'artifacts'), AEROPKMECH_MODEL_REGISTRY: join(dataDir, 'models', 'registry.json'), AEROPKMECH_LEARNING_DIR: join(dataDir, 'learning'), PYTHONUNBUFFERED: '1',
  });
  await waitHttp(`${apiOrigin}/api/v1/health`);
  const webBuild = start(process.execPath, ['node_modules/next/dist/bin/next', 'build', 'apps/web'], {
    AEROPKMECH_API_ORIGIN: apiOrigin,
    NEXT_TELEMETRY_DISABLED: '1',
  });
  await new Promise((resolveBuild, rejectBuild) => {
    webBuild.once('exit', (code) => code === 0 ? resolveBuild() : rejectBuild(new Error(`Next.js build exited with ${code}`)));
    webBuild.once('error', rejectBuild);
  });
  start(process.execPath, ['node_modules/next/dist/bin/next', 'start', 'apps/web', '--hostname', '127.0.0.1', '--port', String(webPort)], { AEROPKMECH_API_ORIGIN: apiOrigin, NEXT_TELEMETRY_DISABLED: '1' });
  await waitHttp(webOrigin);
  const chrome = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
  start(chrome, ['--headless=new', '--enable-webgl', '--use-angle=swiftshader', '--no-sandbox', '--disable-dev-shm-usage', `--remote-debugging-port=${cdpPort}`, `--user-data-dir=${join(runDir, 'chrome-profile')}`, '--window-size=1440,1000', '--no-first-run', 'about:blank']);
  await waitHttp(`${cdpOrigin}/json/version`);
  const target = await fetch(`${cdpOrigin}/json/new?${encodeURIComponent(webOrigin)}`, { method: 'PUT' }).then((r) => r.json());
  const browser = connect(target);
  await new Promise((resolveOpen, rejectOpen) => { browser.socket.addEventListener('open', resolveOpen, { once: true }); browser.socket.addEventListener('error', rejectOpen, { once: true }); });
  await Promise.all(['Page.enable', 'Runtime.enable', 'Network.enable', 'Log.enable'].map((method) => browser.call(method)));
  await browser.call('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false });
  await browser.call('Page.navigate', { url: webOrigin });
  await waitFor(browser, "!!document.querySelector('#assessment-refresh') && !!document.querySelector('#bom-refresh')", 'Studio engineering panels');
  await waitFor(browser, "document.querySelector('#rev')?.innerText.includes('REVISION')", 'Studio application hydration and active revision');
  await new Promise((resolveWait) => setTimeout(resolveWait, 1000));

  let project = await browser.evaluate("fetch('/api/v1/project').then(r=>r.json())");
  let assessment = await browser.evaluate("fetch('/api/v1/project/assessment').then(r=>r.json())");
  const unknownCheck = assessment.checks.find((item) => item.check_id === 'gear.pinion_static_sf' || item.check_id === 'gear.pinion_lewis_static_sf');
  evidence.checks.gear_unknown_material = { project_id: project.id, revision: project.revision, status: unknownCheck?.status || null };
  assert.equal(unknownCheck?.status, 'UNKNOWN');
  await browser.evaluate("document.querySelector('#assessment-refresh').click()");
  await waitFor(browser, "document.querySelector('#assessment-summary')?.innerText.includes('Status:')", 'assessment response visible');
  evidence.checks.gear_unknown_material.studio_summary = await browser.evaluate("document.querySelector('#assessment-summary')?.innerText");
  assert.match(evidence.checks.gear_unknown_material.studio_summary, /UNKNOWN/);
  await browser.evaluate("document.querySelector('#assessment-summary').scrollIntoView({block:'center'})");
  await screenshot(browser, 'gear-unknown-assessment.png');
  await browser.evaluate("document.querySelector('#bom-refresh').click()");
  await waitFor(browser, "document.querySelector('#bom-summary')?.innerText.includes('1 × Pinion')", 'gear BOM visible');
  const initialBom = await browser.evaluate("fetch('/api/v1/project/bom').then(r=>r.json())");
  assert.equal(initialBom.items.length, 2);

  let result = await browser.evaluate(`(async()=>{let p=await fetch('/api/v1/project').then(r=>r.json());let m=await fetch('/api/v1/project/material',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({material_id:'aisi_1045_steel',component_id:'pinion',expected_revision:p.revision})});if(!m.ok)throw new Error(await m.text());p=await m.json();const a=await fetch('/api/v1/project/assessment').then(r=>r.json());return {revision:p.revision,status:a.checks.find(x=>x.check_id==='gear.pinion_lewis_static_sf')?.status};})()`);
  assert.ok(['PASS', 'FAIL'].includes(result.status));
  const beforeEdit = result.status;
  result = await browser.evaluate(`(async()=>{let p=await fetch('/api/v1/project').then(r=>r.json());let e=await fetch('/api/v1/project',{method:'PATCH',headers:{'content-type':'application/json'},body:JSON.stringify({input_torque_Nm:60,expected_revision:p.revision})});if(!e.ok)throw new Error(await e.text());p=await e.json();const a=await fetch('/api/v1/project/assessment').then(r=>r.json());return {revision:p.revision,status:a.checks.find(x=>x.check_id==='gear.pinion_lewis_static_sf')?.status};})()`);
  evidence.checks.gear_material_edit = { before: beforeEdit, after: result.status, revision: result.revision };
  assert.notEqual(result.status, beforeEdit);
  await browser.call('Page.reload');
  await waitFor(browser, "document.querySelector('#bom-refresh')", 'Studio reload');
  await screenshot(browser, 'gear-recalculated-revision.png');

  for (const family of ['mechanical_assembly', 'electric_vehicle']) {
    const initialized = await browser.evaluate(`fetch('/api/v1/project/initialize',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({family_id:${JSON.stringify(family)}})}).then(async r=>{if(!r.ok)throw new Error(await r.text());return r.json()})`);
    await browser.call('Page.reload'); await waitFor(browser, `document.querySelector('#family-label')?.innerText.toLowerCase().includes(${JSON.stringify(family === 'mechanical_assembly' ? 'mechanical' : 'electric vehicle')})`, `${family} Studio hydration`);
    await browser.evaluate("document.querySelector('#bom-refresh').click();document.querySelector('#cost-refresh').click()");
    await waitFor(browser, "document.querySelector('#bom-summary')?.innerText.includes('Revision')", `${family} BOM visible`);
    await waitFor(browser, "document.querySelector('#cost-summary')?.innerText.length>20", `${family} cost visible`);
    const familyBom = await browser.evaluate("fetch('/api/v1/project/bom').then(r=>r.json())");
    const cost = await browser.evaluate("fetch('/api/v1/project/costing').then(r=>r.json())");
    assert.equal(familyBom.revision, initialized.revision);
    evidence.checks[`${family}_bom_cost`] = { revision: familyBom.revision, rows: familyBom.items.length, ids: familyBom.items.map(i=>i.item_id), estimate_status: cost.estimate_status, missing_prices: cost.missing_prices };
    if (family === 'electric_vehicle') {
      assert.ok(familyBom.items.some((item) => item.quantity === 4));
      assert.equal(cost.estimate_status, 'PARTIAL');
      const pdf = await browser.evaluate("fetch('/api/v1/report.pdf').then(async r=>({ok:r.ok,revision:r.headers.get('x-design-revision'),bytes:await r.arrayBuffer()})).then(x=>({ok:x.ok,revision:Number(x.revision),signature:new TextDecoder().decode(x.bytes.slice(0,8)),size:x.bytes.byteLength}))");
      assert.equal(pdf.signature.slice(0, 4), '%PDF'); assert.equal(pdf.revision, initialized.revision);
      evidence.checks.report_pdf = pdf;
    }
    await screenshot(browser, `${family}-bom-cost.png`);
    await browser.call('Page.reload'); await waitFor(browser, "!!document.querySelector('#bom-refresh')", `${family} reload`);
    const reloaded = await browser.evaluate("fetch('/api/v1/project').then(r=>r.json())");
    assert.equal(reloaded.revision, initialized.revision);
    evidence.checks[`${family}_reload`] = { project_id: reloaded.id, revision: reloaded.revision };
  }
  await writeFile(join(evidenceDir, 'acceptance.json'), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify({ run_id: runId, evidence: join(evidenceDir, 'acceptance.json'), checks: evidence.checks, screenshots: evidence.screenshots }, null, 2));
} catch (error) {
  evidence.errors.push(error.stack || error.message);
  await writeFile(join(evidenceDir, 'acceptance.json'), JSON.stringify(evidence, null, 2)).catch(() => {});
  console.error(error.stack || error.message);
  process.exitCode = 1;
} finally {
  for (const child of children.reverse()) if (child.exitCode === null) child.kill();
}
