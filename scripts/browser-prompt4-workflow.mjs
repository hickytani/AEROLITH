import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdir, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const repo = resolve(fileURLToPath(new URL('..', import.meta.url)));
const runId = new Date().toISOString().replaceAll(':', '-').replaceAll('.', '-');
const runDir = join(repo, 'artifacts', `prompt4-browser-${runId}`);
const outputDir = join(repo, 'docs', 'evidence', 'prompt4-of-7', runId);
const dataDir = join(runDir, 'data');
const profileDir = join(runDir, 'chrome-profile');
const apiPort = 8174;
const webPort = 3174;
const cdpPort = 9234;
const apiOrigin = `http://127.0.0.1:${apiPort}`;
const webOrigin = `http://127.0.0.1:${webPort}`;
const cdpOrigin = `http://127.0.0.1:${cdpPort}`;
const python = join(repo, '.venv', 'Scripts', 'python.exe');
const chrome = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const evidence = { run_id: runId, rendering: 'Chrome headless with SwiftShader software WebGL', projects: {}, screenshots: [], failures: [], http_errors: [], console_errors: [], page_errors: [] };
const children = [];

await mkdir(outputDir, { recursive: true });
await mkdir(runDir, { recursive: true });
await mkdir(dataDir, { recursive: true });

function start(command, args, env, logName) {
  const child = spawn(command, args, { cwd: repo, env: { ...process.env, ...env }, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
  children.push(child);
  const log = [];
  child.stdout.on('data', (chunk) => log.push(chunk.toString()));
  child.stderr.on('data', (chunk) => log.push(chunk.toString()));
  child.on('exit', (code) => { evidence.failures.push(`${logName} exited (${code}).`); });
  child.on('close', async () => writeFile(join(outputDir, `${logName}.log`), log.join('')).catch(() => {}));
  return child;
}

async function waitHttp(url, description, timeoutMs = 90_000) {
  const started = Date.now();
  let lastError = '';
  while (Date.now() - started < timeoutMs) {
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(1500) });
      if (response.ok) return response;
      lastError = `HTTP ${response.status}`;
    } catch (error) { lastError = error.message; }
    await new Promise((resolveWait) => setTimeout(resolveWait, 350));
  }
  throw new Error(`${description} did not become ready: ${lastError}`);
}

function cdpConnect(target) {
  const socket = new WebSocket(target.webSocketDebuggerUrl);
  const pending = new Map();
  let nextId = 0;
  socket.addEventListener('message', ({ data }) => {
    const message = JSON.parse(data);
    if (message.id) {
      const entry = pending.get(message.id);
      if (entry) {
        pending.delete(message.id);
        message.error ? entry.reject(new Error(message.error.message)) : entry.resolve(message.result);
      }
      return;
    }
    if (message.method === 'Network.responseReceived' && message.params.response.status >= 400) {
      evidence.http_errors.push({ url: message.params.response.url, status: message.params.response.status });
    }
    if (message.method === 'Runtime.exceptionThrown') evidence.page_errors.push(message.params.exceptionDetails.text);
    if (message.method === 'Log.entryAdded' && message.params.entry.level === 'error') evidence.console_errors.push(message.params.entry.text);
  });
  function call(method, params = {}) {
    const id = ++nextId;
    return new Promise((resolveCall, reject) => {
      pending.set(id, { resolve: resolveCall, reject });
      socket.send(JSON.stringify({ id, method, params }));
    });
  }
  async function evaluate(expression) {
    const result = await call('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.text);
    return result.result.value;
  }
  return { socket, call, evaluate };
}

const existingApi = await fetch(`${apiOrigin}/api/v1/health`, { signal: AbortSignal.timeout(1000) }).catch(() => null);
if (existingApi?.ok) throw new Error('Acceptance API port is already occupied. Choose a free API port before running this script.');

try {
  start(python, ['-m', 'uvicorn', 'aeropkmech.main:app', '--app-dir', 'services/api', '--host', '127.0.0.1', '--port', String(apiPort), '--timeout-keep-alive', '75'], { AEROPKMECH_DATA_DIR: dataDir, PYTHONUNBUFFERED: '1' }, 'api');
  await waitHttp(`${apiOrigin}/api/v1/health`, 'Isolated API');
  start(process.execPath, ['node_modules/next/dist/bin/next', 'start', 'apps/web', '--hostname', '127.0.0.1', '--port', String(webPort)], { AEROPKMECH_API_ORIGIN: apiOrigin, NEXT_TELEMETRY_DISABLED: '1' }, 'web');
  await waitHttp(`${webOrigin}/designs/new`, 'Next.js design page');
  start(chrome, ['--headless=new', '--enable-webgl', '--use-angle=swiftshader', '--no-sandbox', '--disable-dev-shm-usage', `--remote-debugging-port=${cdpPort}`, `--user-data-dir=${profileDir}`, '--window-size=1440,1000', '--no-first-run', 'about:blank'], {}, 'chrome');
  const version = await waitHttp(`${cdpOrigin}/json/version`, 'Chrome DevTools endpoint').then((response) => response.json());
  const pageTarget = await fetch(`${cdpOrigin}/json/new?${encodeURIComponent(`${webOrigin}/designs/new`)}`, { method: 'PUT' }).then((response) => response.json());
  const browser = cdpConnect(pageTarget);
  await new Promise((resolveOpen, rejectOpen) => {
    browser.socket.addEventListener('open', resolveOpen, { once: true });
    browser.socket.addEventListener('error', rejectOpen, { once: true });
  });
  const { call, evaluate } = browser;
  await Promise.all([call('Page.enable'), call('Runtime.enable'), call('Network.enable'), call('Log.enable')]);
  await call('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false });

  async function waitFor(expression, description, timeoutMs = 35_000) {
    const started = Date.now();
    while (Date.now() - started < timeoutMs) {
      if (await evaluate(expression).catch(() => false)) return;
      await new Promise((resolveWait) => setTimeout(resolveWait, 250));
    }
    const state = await evaluate('({url:location.href,title:document.title,text:document.body?.innerText.slice(0,1000)})').catch((error) => ({ error: error.message }));
    throw new Error(`Timed out waiting for ${description}: ${JSON.stringify(state)}`);
  }

  async function setValue(id, value) {
    const result = await evaluate(`(() => { const element=document.getElementById(${JSON.stringify(id)}); if(!element) return false; const setter=Object.getOwnPropertyDescriptor(element.constructor.prototype,'value')?.set; setter ? setter.call(element,${JSON.stringify(value)}) : element.value=${JSON.stringify(value)}; element.dispatchEvent(new Event('input',{bubbles:true})); element.dispatchEvent(new Event('change',{bubbles:true})); return true; })()`);
    assert.equal(result, true, `Input #${id} exists`);
  }

  async function clickText(label, selector = 'button') {
    const clicked = await evaluate(`(() => { const button=[...document.querySelectorAll(${JSON.stringify(selector)})].find((item)=>item.textContent.trim().includes(${JSON.stringify(label)})); if(!button || button.disabled) return false; button.click(); return true; })()`);
    assert.equal(clicked, true, `Enabled ${selector} containing '${label}' exists`);
  }

  async function screenshot(name) {
    const { data } = await call('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
    const path = join(outputDir, name);
    await writeFile(path, Buffer.from(data, 'base64'));
    evidence.screenshots.push(path);
    return path;
  }

  async function activeProject() {
    return evaluate("fetch('/api/v1/project').then((r)=>r.json())");
  }

  async function proveKernelExports(projectId, expectedFamily) {
    const result = await evaluate(`(async()=>{const project=await fetch('/api/v1/project').then(r=>r.json());if(project.id!==${JSON.stringify(projectId)}||project.family!==${JSON.stringify(expectedFamily)})throw new Error('Unexpected active project');const validationResponse=await fetch('/api/v1/project/cad-validation');const validation=await validationResponse.json();if(!validationResponse.ok||!validation.overall_valid)throw new Error('CAD validation failed: '+JSON.stringify(validation.issues||[]));const exports={};for(const format of ['step','stl']){const response=await fetch('/api/v1/export/'+format);const metadata={status:response.status,format:response.headers.get('x-cad-roundtrip-format'),roundtrip_valid:response.headers.get('x-cad-roundtrip-valid'),geometry_count:Number(response.headers.get('x-cad-roundtrip-geometry-count')),revision:Number(response.headers.get('x-design-revision'))};const bytes=await response.arrayBuffer();metadata.bytes=bytes.byteLength;if(!response.ok||metadata.roundtrip_valid!=='true'||metadata.bytes<100||metadata.revision!==project.revision)throw new Error('Invalid '+format+' export: '+JSON.stringify(metadata)+' '+new TextDecoder().decode(bytes.slice(0,600)));if(format==='step'&&!new TextDecoder().decode(bytes.slice(0,32)).startsWith('ISO-10303-21;'))throw new Error('STEP signature missing');exports[format]=metadata;}return {project_id:project.id,family:project.family,revision:project.revision,validation:{overall_valid:validation.overall_valid,components:validation.solids?.length,solids:validation.solids?.reduce((sum,item)=>sum+item.solid_count,0)},exports};})()`);
    evidence.projects[`${expectedFamily}_kernel_exports`] = result;
    return result;
  }

  async function createFromRequirement({ family, id, prompt, clarificationFirst = false }) {
    await call('Page.navigate', { url: `${webOrigin}/designs/new` });
    await waitFor("document.querySelector('#creation-project-id') && !!document.querySelector('input[name=design-family]')", 'design creation form');
    await setValue('creation-project-id', id);
    if (family !== 'spur_gear_pair') {
      const selected = await evaluate(`document.querySelector('input[name="design-family"][value="${family}"]')?.click(); true`);
      assert.equal(selected, true);
    }
    if (clarificationFirst) {
      const partial = prompt.replace(/,?\s*(?:input )?speed\s+\d+(?:\.\d+)?\s*rpm/i, '');
      await setValue('creation-requirement', partial);
      await clickText('Interpret requirement');
      await waitFor("document.querySelector('.creation-review')?.innerText.includes('Clarification required')", `${family} clarification state`);
      evidence.projects.gear_missing_clarification = await evaluate("document.querySelector('.creation-review').innerText.includes('input speed rpm')");
      assert.equal(evidence.projects.gear_missing_clarification, true);
    }
    await setValue('creation-requirement', prompt);
    await clickText('Interpret requirement');
    await waitFor("document.querySelector('.creation-review') && [...document.querySelectorAll('.creation-review button')].some((button)=>button.textContent.includes('Create reviewed project'))", `${family} review ready`);
    evidence.projects[`${family}_review`] = await evaluate("document.querySelector('.creation-review').innerText.slice(0,1500)");
    await screenshot(`${family}-review.png`);
    await clickText('Create reviewed project');
    await waitFor("location.pathname==='/' && document.querySelector('#family-label') && document.querySelector('#rev')?.textContent.includes('REVISION')", `${family} Studio opened`, 90_000);
    await waitFor("document.querySelectorAll('.component-select').length > 0", `${family} component list loaded`, 90_000);
    await waitFor("document.querySelector('#geometry-state')?.innerText.includes('COMPONENT MESHES')", `${family} geometry loaded`, 90_000);
    const created = await activeProject();
    assert.equal(created.id, id);
    assert.equal(created.family, family);
    evidence.projects[family] = { id, revision: created.revision, component_count: created.derived?.components?.length ?? created.components?.length, label: await evaluate("document.querySelector('#family-label').innerText"), geometry_state: await evaluate("document.querySelector('#geometry-state').innerText") };
    await screenshot(`${family}-studio.png`);
    return created;
  }

  async function askAssistant(message) {
    const priorAssistantCount = await evaluate("document.querySelectorAll('#ai-chat-log .msg-assistant').length");
    await setValue('ai-chat-input', message);
    const before = await evaluate("({value:document.querySelector('#ai-chat-input')?.value,disabled:document.querySelector('#ai-chat-send')?.disabled,disposed:window.__aerolithDisposed})");
    assert.equal(before.value, message, `Assistant input populated: ${JSON.stringify(before)}`);
    await clickText('Ask', '#ai-chat-send');
    await waitFor(`document.querySelectorAll('#ai-chat-log .msg-assistant').length>${priorAssistantCount} && !document.querySelector('#ai-confirm-modal')?.hidden`, 'assistant proposal confirmation card', 25_000);
    const debug = await evaluate("({log:document.querySelector('#ai-chat-log')?.innerText,status:document.querySelector('#ai-chat-status')?.innerText,disabled:document.querySelector('#ai-chat-send')?.disabled,hidden:document.querySelector('#ai-confirm-modal')?.hidden})");
    if (debug.hidden) throw new Error(`Assistant did not produce a confirmation proposal: ${JSON.stringify(debug)}`);
    const card = await evaluate("({description:document.querySelector('#ai-confirm-message')?.innerText,reply:document.querySelector('#ai-chat-log')?.innerText})");
    assert.match(card.reply, /Proposed (?:EV )?change|Proposed change/i);
    evidence.projects.last_assistant_proposal = card;
    return card;
  }

  async function decideAssistant(decision) {
    await screenshot(`assistant-${decision}-proposal.png`);
    await clickText(decision === 'accepted' ? 'Confirm' : 'Cancel', decision === 'accepted' ? '#ai-confirm-yes' : '#ai-confirm-no');
    await waitFor("document.querySelector('#ai-confirm-modal')?.hidden", `assistant ${decision} completed`);
    if (decision === 'accepted') await waitFor("document.querySelector('#ai-chat-log')?.innerText.includes('Done. Design is now at revision')", 'assistant confirmation completed');
  }

  await waitFor("document.querySelector('a.brand')?.innerText.includes('AEROLITH')", 'AEROLITH branding and favicon metadata');
  evidence.icon = await evaluate("({icon:document.querySelector('link[rel=icon]')?.getAttribute('href'),brand:document.querySelector('a.brand')?.innerText})");
  const iconPath = evidence.icon.icon?.split('?')[0];
  assert.ok(iconPath, 'Next app icon link exists');
  assert.equal((await fetch(`${webOrigin}${iconPath}`)).status, 200, 'favicon/icon asset is served');

  const suffix = runId.replaceAll('-', '').slice(-8);
  const gear = await createFromRequirement({
    family: 'spur_gear_pair', id: `p3-gear-${suffix}`,
    prompt: 'External spur gear pair: pinion 18 teeth, driven gear 54 teeth, module 2 mm, face width 20 mm, input torque 12 Nm, input speed 1450 rpm.',
    clarificationFirst: true,
  });
  assert.ok(gear.components.length >= 2);
  const gearProposal = await askAssistant('Change module to 2.5 mm');
  assert.match(gearProposal.reply, /Affected components/);
  const gearRevision = gear.revision;
  await decideAssistant('rejected');
  const gearAfterReject = await activeProject();
  assert.equal(gearAfterReject.revision, gearRevision, 'Rejected gear proposal preserves revision');
  await evaluate("sessionStorage.removeItem('aerolith_session_id')");
  await call('Page.reload');
  await waitFor(`document.querySelector('#project-switcher')?.value==='p3-gear-${suffix}' && !document.querySelector('#ai-chat-send')?.disabled`, 'gear Studio ready after rejected-proposal reload', 90_000);
  await askAssistant('Change module to 2.5 mm');
  await decideAssistant('accepted');
  const gearAfterAccept = await activeProject();
  assert.equal(gearAfterAccept.revision, gearRevision + 1);
  assert.equal(gearAfterAccept.requirements.module_mm, 2.5);
  await waitFor("document.querySelector('#geometry-state')?.innerText.includes('COMPONENT MESHES')", 'accepted gear revision geometry reloaded', 90_000);
  evidence.projects.gear_approval = { rejected_revision_preserved: true, accepted_revision: gearAfterAccept.revision, module_mm: gearAfterAccept.requirements.module_mm };
  await proveKernelExports(gear.id, 'spur_gear_pair');

  const mechanical = await createFromRequirement({
    family: 'mechanical_assembly', id: `p3-mech-${suffix}`,
    prompt: 'Mechanical shaft and pillow block assembly: shaft diameter 25 mm, shaft length 280 mm, baseplate length 240 mm, baseplate width 140 mm, torque 60 Nm, radial load 800 N, speed 1500 rpm.',
  });
  assert.equal(mechanical.family, 'mechanical_assembly');
  assert.equal(mechanical.derived?.components?.length ?? mechanical.components?.length, 6);
  await evaluate("document.querySelector('.isolate-btn[data-isolate=shaft]')?.click()");
  await waitFor("document.querySelectorAll('.eye[aria-pressed=false]').length===5", 'mechanical component isolation');
  await evaluate("document.querySelector('#restore-visibility')?.click()");
  await waitFor("document.querySelectorAll('.eye[aria-pressed=true]').length===6", 'mechanical visibility restored');
  await evaluate("document.querySelector('.component-select[data-id=shaft]')?.click()");
  await waitFor("document.querySelector('#component-edit-form input[data-mechanical-parameter=shaft_length_mm]')", 'mechanical component parameter editor');
  const mechanicalOriginalRevision = mechanical.revision;
  // Use the stable data attribute because the displayed label retains the
  // canonical backend field name as its edit contract.
  await evaluate("(()=>{const input=document.querySelector('#component-edit-form input[data-mechanical-parameter=shaft_length_mm]');const set=Object.getOwnPropertyDescriptor(input.constructor.prototype,'value')?.set;set?set.call(input,'300'):input.value='300';input.dispatchEvent(new Event('input',{bubbles:true}));input.dispatchEvent(new Event('change',{bubbles:true}));return true})()");
  await clickText('Preview change impact', '#btn-preview-component-edit');
  await waitFor("document.querySelector('#component-lifecycle-badge')?.textContent.includes('VALIDATED') && document.querySelector('#component-impact-preview')?.innerText.includes('Target: R')", 'mechanical edit preview validated');
  evidence.projects.mechanical_edit_preview = await evaluate("document.querySelector('#component-impact-preview').innerText");
  await evaluate("document.querySelector('#component-editor-content')?.scrollIntoView({block:'center'})");
  await screenshot('mechanical-edit-preview.png');
  await clickText('Accept modification', '#btn-apply-component-edit');
  await waitFor(`fetch('/api/v1/project').then(r=>r.json()).then(p=>p.revision===${mechanicalOriginalRevision + 1}&&p.requirements.shaft_length_mm===300)`, 'mechanical shaft and dependent geometry regenerated', 90_000);
  await waitFor("document.querySelector('#geometry-state')?.innerText.includes('6 COMPONENT MESHES · REVISION 3')", 'mechanical revision 3 meshes loaded', 90_000);
  const mechanicalEdited = await activeProject();
  evidence.projects.mechanical_edit = { revision: mechanicalEdited.revision, shaft_length_mm: mechanicalEdited.requirements.shaft_length_mm, generated_components: mechanicalEdited.components.length };
  await evaluate("document.querySelector('#component-editor-content')?.scrollIntoView({block:'center'})");
  await screenshot('mechanical-edited.png');
  await evaluate("window.scrollTo({top:0,behavior:'instant'})");
  await waitFor("document.querySelector('#geometry-state')?.innerText.includes('6 COMPONENT MESHES · REVISION 3')", 'mechanical regenerated model view');
  await screenshot('mechanical-regenerated-model.png');
  await proveKernelExports(mechanical.id, 'mechanical_assembly');
  const shaftMesh = await evaluate("(async()=>{const r=await fetch('/api/v1/geometry/shaft.stl?revision='+document.querySelector('#rev').textContent.match(/\\d+/)[0]);const b=await r.arrayBuffer();return {status:r.status,component:r.headers.get('x-geometry-component-id'),roundtrip:r.headers.get('x-cad-roundtrip-valid'),bytes:b.byteLength}})()");
  assert.equal(shaftMesh.status, 200);
  assert.equal(shaftMesh.component, 'shaft');
  assert.equal(shaftMesh.roundtrip, 'true');
  evidence.projects.mechanical_component_export = shaftMesh;
  await call('Page.reload');
  await waitFor(`document.querySelector('#project-switcher')?.value==='p3-mech-${suffix}' && fetch('/api/v1/project').then(r=>r.json()).then(p=>p.requirements.shaft_length_mm===300)`, 'mechanical edit persisted after reload', 90_000);
  await waitFor("document.querySelector('#geometry-state')?.innerText.includes('6 COMPONENT MESHES · REVISION 3')", 'reloaded mechanical assembly meshes restored', 90_000);
  const mechanicalReloaded = await activeProject();
  const mechanicalReloadValidation = await evaluate("fetch('/api/v1/project/cad-validation').then(r=>r.json())");
  assert.equal(mechanicalReloadValidation.overall_valid, true);
  assert.equal(mechanicalReloadValidation.solids.find(item=>item.component_id==='fasteners')?.solid_count, 4);
  evidence.projects.mechanical_reload = { revision: mechanicalReloaded.revision, shaft_length_mm: mechanicalReloaded.requirements.shaft_length_mm, all_solids_valid: mechanicalReloadValidation.overall_valid, component_count: mechanicalReloaded.components.length };

  const ev = await createFromRequirement({
    family: 'electric_vehicle', id: `p3-ev-${suffix}`,
    prompt: 'Create a two-seater electric vehicle, 4.2 m long, 1.8 m wide, targeting a 300 km range.',
  });
  assert.equal(ev.family, 'electric_vehicle');
  assert.ok((ev.derived?.components?.length ?? ev.components?.length) >= 20);
  const evRevision = ev.revision;
  const evProposal = await askAssistant('Change wheelbase to 2600 mm');
  assert.match(evProposal.reply, /wheelbase_mm/);
  assert.match(evProposal.reply, /Affected components and dependencies/);
  await decideAssistant('rejected');
  const evAfterReject = await activeProject();
  assert.equal(evAfterReject.revision, evRevision, 'Rejected EV proposal preserves revision');
  assert.equal(evAfterReject.requirements.wheelbase_mm.value, ev.requirements.wheelbase_mm.value);
  await evaluate("sessionStorage.removeItem('aerolith_session_id')");
  await call('Page.reload');
  await waitFor(`document.querySelector('#project-switcher')?.value==='p3-ev-${suffix}' && !document.querySelector('#ai-chat-send')?.disabled`, 'EV Studio ready after rejected-proposal reload', 90_000);
  await askAssistant('Change wheelbase to 2600 mm');
  await decideAssistant('accepted');
  let evAfterAccept = await activeProject();
  assert.equal(evAfterAccept.revision, evRevision + 1);
  assert.equal(evAfterAccept.requirements.wheelbase_mm.value, 2600);
  await waitFor("document.querySelector('#vehicle-edit-fields input[name=wheelbase_mm]')?.value==='2600' && document.querySelector('#geometry-state')?.innerText.includes('COMPONENT MESHES')", 'accepted EV parameter and regenerated geometry', 90_000);
  evidence.projects.ev_approval = { rejected_revision_preserved: true, accepted_revision: evAfterAccept.revision, wheelbase_mm: evAfterAccept.requirements.wheelbase_mm.value, component_count: evAfterAccept.derived?.components?.length ?? evAfterAccept.components?.length };
  await screenshot('electric_vehicle-edited.png');
  await proveKernelExports(ev.id, 'electric_vehicle');

  await call('Page.reload');
  await waitFor(`document.querySelector('#project-switcher')?.value==='p3-ev-${suffix}' && document.querySelector('#vehicle-edit-fields input[name=wheelbase_mm]')?.value==='2600'`, 'EV project and accepted parameter persisted through reload', 90_000);
  evAfterAccept = await activeProject();
  assert.equal(evAfterAccept.requirements.wheelbase_mm.value, 2600);
  evidence.projects.reload = { id: evAfterAccept.id, revision: evAfterAccept.revision, wheelbase_mm: evAfterAccept.requirements.wheelbase_mm.value };
  await waitFor("document.querySelector('#geometry-state')?.innerText.includes('31 COMPONENT MESHES · REVISION 3')", 'EV geometry restored from saved project after reload', 90_000);
  await screenshot('electric_vehicle-reloaded.png');

  const reloadedCad = await evaluate("fetch('/api/v1/project/cad-validation').then(r=>r.json())");
  assert.equal(reloadedCad.overall_valid, true, 'Reloaded EV geometry remains kernel-valid');
  assert.equal(reloadedCad.solids.length, 31, 'Reloaded EV retains all stable component identities');
  evidence.projects.reload.cad_validation = { overall_valid: reloadedCad.overall_valid, component_count: reloadedCad.solids.length };

  assert.deepEqual(evidence.page_errors, [], 'No uncaught browser exceptions');
  assert.deepEqual(evidence.console_errors.filter((message) => !message.includes('409 (Conflict)')), [], 'No unexpected browser console errors');
  const unexpectedGeometryErrors = evidence.http_errors.filter((item) => /\/geometry\//.test(item.url) && item.status === 404);
  evidence.expected_stale_geometry_responses = evidence.http_errors.filter((item) => /\/geometry\//.test(item.url) && item.status === 409);
  assert.deepEqual(unexpectedGeometryErrors, [], `No abandoned geometry response errors: ${JSON.stringify(unexpectedGeometryErrors)}`);
  evidence.api_health = await fetch(`${apiOrigin}/api/v1/health`).then((response) => response.json());
  evidence.finished_at = new Date().toISOString();
  await writeFile(join(outputDir, 'acceptance.json'), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify(evidence, null, 2));
} catch (error) {
  evidence.failures.push(error.stack || error.message);
  evidence.finished_at = new Date().toISOString();
  await writeFile(join(outputDir, 'acceptance.json'), JSON.stringify(evidence, null, 2)).catch(() => {});
  console.error(`Prompt 4 browser acceptance failed. Evidence: ${join(outputDir, 'acceptance.json')}`);
  console.error(error.stack || error.message);
  process.exitCode = 1;
} finally {
  for (const child of children.reverse()) {
    if (child.exitCode === null) child.kill();
  }
  await new Promise((resolveDone) => setTimeout(resolveDone, 250));
}
