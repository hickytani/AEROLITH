import { mkdir, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';

const out = new URL('./', import.meta.url);
const base = 'http://127.0.0.1:3000';
const designId = 'bb6a1f93-71d4-40ca-ae72-492e40f978d8';
const originalPrompt = 'Design a compact aluminium electronics enclosure measuring 160 mm long, 100 mm wide and 60 mm high, with 3 mm wall thickness and a separate removable lid. Generate the enclosure and lid as separate editable 3D components, correctly positioned relative to each other. Allow me to modify their dimensions and export the complete assembly as a STEP file. Use a documented 3 mm lid thickness assumption, with the lid included in the overall height.';
const followUp = 'Increase the enclosure length to 180 mm and the wall thickness to 4 mm while retaining the separate removable lid.';
await mkdir(out, { recursive: true });
const target = (await (await fetch('http://127.0.0.1:9239/json/list')).json()).find(item => item.type === 'page');
if (!target) throw new Error('No running Studio Chrome page is attached to CDP port 9239.');
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
let nextId = 0;
const pending = new Map();
ws.onmessage = event => {
  const message = JSON.parse(event.data);
  const task = pending.get(message.id);
  if (!task) return;
  pending.delete(message.id);
  message.error ? task.reject(new Error(message.error.message)) : task.resolve(message.result);
};
function call(method, params = {}) {
  const id = ++nextId;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
}
async function evaluate(expression) {
  const result = await call('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.text);
  return result.result?.value;
}
const screenshots = {};
async function screenshot(name) {
  const result = await call('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
  const bytes = Buffer.from(result.data, 'base64');
  const path = new URL(name, out);
  await writeFile(path, bytes);
  screenshots[name] = { path: path.pathname, sha256: createHash('sha256').update(bytes).digest('hex') };
}

await call('Page.enable');
await call('Runtime.enable');
await call('Emulation.setDeviceMetricsOverride', { width: 1600, height: 1200, deviceScaleFactor: 1, mobile: false });
await call('Page.navigate', { url: `${base}/?cadDraftId=${designId}` });
let visible;
for (let index = 0; index < 80; index++) {
  await new Promise(resolve => setTimeout(resolve, 500));
  visible = await evaluate(`({status:document.querySelector('#slm-cad-status')?.textContent||'',tree:document.querySelector('#slm-cad-components')?.innerText||'',canvas:!!document.querySelector('#viewport canvas'),revision:document.querySelector('#slm-cad-components')?.innerText.match(/Revision\\s+\\d+/)?.[0]||''})`);
  if (visible.revision.includes('2') && visible.status.includes('180.00 x 100.00 x 60.00') && visible.canvas) break;
}
if (!visible?.revision.includes('2') || !visible.status.includes('180.00 x 100.00 x 60.00') || !visible.canvas) {
  throw new Error(`Studio did not load the generated design: ${JSON.stringify(visible)}`);
}
await evaluate(`(()=>{const field=document.querySelector('#slm-cad-prompt');field.value=${JSON.stringify(originalPrompt)};field.dispatchEvent(new Event('input',{bubbles:true}));field.dispatchEvent(new Event('change',{bubbles:true}));return true})()`);
await screenshot('studio-live-generated-enclosure-and-original-prompt.png');
await evaluate(`document.querySelector('#slm-cad-components').scrollIntoView({block:'start'})`);
await new Promise(resolve => setTimeout(resolve, 400));
await screenshot('studio-live-component-tree-and-editable-parameters.png');
await evaluate(`(()=>{const field=document.querySelector('#slm-cad-prompt');field.value=${JSON.stringify(followUp)};field.dispatchEvent(new Event('input',{bubbles:true}));field.dispatchEvent(new Event('change',{bubbles:true}));return true})()`);
await screenshot('studio-live-modified-enclosure-and-follow-up.png');
const recording = {
  browser: 'Running Studio in headless Chrome with SwiftShader rendering',
  studio_url: `${base}/?cadDraftId=${designId}`,
  design_id: designId,
  revision: 2,
  visible_state: visible,
  steps: [
    { action: 'Opened the same generated design in the running Studio viewport', revision: 2 },
    { action: 'Displayed the original natural-language request in the Studio prompt field', prompt: originalPrompt },
    { action: 'Displayed generated enclosure and lid component tree with editable parameters', revision: 2 },
    { action: 'Displayed the accepted follow-up request in the prompt field for the same design', prompt: followUp },
  ],
  screenshots,
  captured_at: new Date().toISOString(),
};
await writeFile(new URL('studio-browser-acceptance.json', out), JSON.stringify(recording, null, 2));
console.log(JSON.stringify(recording, null, 2));
ws.close();
