'use client';

import Link from 'next/link';
import { useEffect, useMemo, useState } from 'react';
import ProductHeader from '../../components/ProductHeader';

type Parameter = { name: string; meaning?: string; value: number | string | null; unit?: string; source?: string; status?: string; evidence?: string | null; derivation?: string | null };
type Family = { id: string; display_name: string; category: string; schema_version: string; parameters: Array<{ name: string; unit: string; minimum?: number; maximum?: number; minimum_exclusive?: number; default?: number; optional?: boolean }>; capabilities: string[]; limitations: string[]; artifacts: string[]; exporters: Array<{ type: string; implementation: string }>; verification_checks: string[] };
type Review = { interpretation: any; specification: any | null; text: string };
type Registry = { families: Family[]; planned_areas: string[]; persistence: string };

async function api(path: string, init?: RequestInit) {
  const response = await fetch(`/api/v1${path}`, init);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `Request failed (HTTP ${response.status}).`);
  return data;
}

function json(init: object) {
  return { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(init) };
}

function parameterDisplay(parameter: Parameter) {
  if (parameter.value === null || parameter.value === undefined) return 'Needs clarification';
  return `${parameter.value}${parameter.unit ? ` ${parameter.unit}` : ''}`;
}

export default function NewDesignPage() {
  const [registry, setRegistry] = useState<Registry | null>(null);
  const [familyId, setFamilyId] = useState('spur_gear_pair');
  const [projectId, setProjectId] = useState('new-design');
  const [requirement, setRequirement] = useState('');
  const [review, setReview] = useState<Review | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const family = useMemo(() => registry?.families.find((item) => item.id === familyId) ?? null, [registry, familyId]);

  useEffect(() => {
    const controller = new AbortController();
    fetch('/api/v1/design-families', { signal: controller.signal }).then(async (response) => {
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Family registry unavailable.');
      if (!controller.signal.aborted) setRegistry(data);
    }).catch((reason) => { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : 'Family registry unavailable.'); });
    return () => controller.abort();
  }, []);

  function chooseFamily(id: string) {
    setFamilyId(id);
    setReview(null);
    setError('');
  }

  async function interpret() {
    const text = requirement.trim();
    if (!family || text.length < 8) { setError('Choose an implemented family and enter a requirement of at least 8 characters.'); return; }
    setBusy(true); setError(''); setReview(null);
    try {
      const interpretation = await api('/orchestrate/interpret', { ...json({ text, family_id: family.id }) });
      const specification = family.id === 'mechanical_assembly' ? null : await api('/specifications/propose', json({ text }));
      if (interpretation.domain?.family_id !== family.id) throw new Error(`The request was classified as ${interpretation.domain?.family_id || 'unknown'}; select that family or clarify the requirement.`);
      setReview({ interpretation, specification, text });
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not interpret the requirement.'); }
    finally { setBusy(false); }
  }

  function readiness(reviewState: Review) {
    const source = reviewState.specification || reviewState.interpretation;
    return Boolean(source.can_commit)
      && !(source.missing_parameters?.length)
      && !(source.unresolved_questions?.some((item: string) => /^Provide /i.test(item)))
      && !(source.conflicts?.length)
      && !(source.validation_issues?.length)
      && !(source.unsupported_requests?.length);
  }

  async function createProject(useDefaults = false) {
    if (!family || busy) return;
    const id = projectId.trim();
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{1,79}$/.test(id)) { setError('Use a project ID with 2–80 letters, numbers, hyphens, or underscores.'); return; }
    if (!useDefaults && (!review || !readiness(review))) { setError('Resolve the missing or invalid requirements before creating this design.'); return; }
    setBusy(true); setError('');
    let created = false;
    try {
      let project = await api('/projects', json({
        project_id: id,
        family_id: family.id,
        ...(review?.interpretation?.material_id ? { material_id: review.interpretation.material_id } : {}),
      }));
      created = true;
      if (!useDefaults && review) {
        if (family.id === 'spur_gear_pair') {
          const parameters: Record<string, any> = {};
          const sources: Record<string, string> = {};
          const evidence: Record<string, string> = {};
          for (const item of review.specification.parameters as Parameter[]) {
            if (['pinion_teeth', 'gear_teeth', 'module_mm', 'face_width_mm', 'pressure_angle_deg', 'input_torque_Nm', 'input_speed_rpm'].includes(item.name) && item.value !== null) {
              parameters[item.name] = item.value;
              sources[item.name] = item.source || 'user-provided';
              if (item.evidence) evidence[item.name] = item.evidence;
            }
          }
          project = await api('/project', { method: 'PATCH', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ ...parameters, expected_revision: project.revision, source_prompt: review.text, requirement_sources: sources, requirement_evidence: evidence }) });
        } else if (family.id === 'mechanical_assembly') {
          project = await api('/project/mechanical', { method: 'PATCH', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ ...review.interpretation.extracted_parameters, expected_revision: project.revision, source_prompt: review.text }) });
        } else {
          const requirementValues = project.requirements;
          const valueOf = (value: any) => value && typeof value === 'object' && 'value' in value ? value.value : value;
          const fields = ['overall_length_mm', 'overall_width_mm', 'occupant_capacity', 'target_range_km', 'body_height_mm', 'wheelbase_mm', 'front_track_mm', 'rear_track_mm', 'tire_outer_diameter_mm', 'tire_width_mm', 'ground_clearance_mm', 'frame_rail_width_mm', 'frame_rail_height_mm', 'body_width_mm', 'body_length_mm', 'battery_pack_length_mm', 'battery_pack_width_mm', 'battery_pack_height_mm', 'brake_rotor_diameter_mm'];
          const values: Record<string, any> = Object.fromEntries(fields.map((name) => [name, valueOf(requirementValues[name])]));
          const provenance: Record<string, string> = {};
          const evidence: Record<string, string> = {};
          for (const item of review.specification.parameters as Parameter[]) {
            if (item.name in values && item.value !== null && typeof item.value === 'number') values[item.name] = item.value;
            if (item.source) provenance[item.name] = item.source === 'user-provided' ? 'USER_PROVIDED' : 'ASSUMED';
            if (item.evidence) evidence[item.name] = item.evidence;
          }
          project = await api('/project/vehicle/generate', json({ ...values, expected_revision: project.revision, provenance, evidence, source_prompt: review.text }));
        }
      }
      window.location.assign('/');
    } catch (reason) {
      const detail = reason instanceof Error ? reason.message : 'Design creation failed.';
      setError(created ? `The project was saved with validated family defaults, but the reviewed requirements were not applied. ${detail} The saved project remains available in Studio.` : detail);
    } finally { setBusy(false); }
  }

  const proposalSource = review?.specification || review?.interpretation;
  const extractedMechanical = review?.interpretation?.extracted_parameters || {};
  const parameters: Parameter[] = review?.specification?.parameters
    || (family?.id === 'mechanical_assembly'
      ? family.parameters.map((item) => {
        const supplied = Object.prototype.hasOwnProperty.call(extractedMechanical, item.name);
        const value = supplied ? extractedMechanical[item.name] : item.default ?? null;
        return {
          name: item.name,
          value: value as number | string | null,
          unit: item.unit,
          source: supplied ? 'user-provided' : value === null ? 'not specified' : 'family default',
          status: supplied ? 'REVIEWED INPUT' : value === null ? 'NOT SPECIFIED' : 'DOCUMENTED DEFAULT',
        };
      })
      : Object.entries(extractedMechanical).map(([name, value]) => ({ name, value: value as number | string | null, source: (value === null ? 'missing' : 'user-provided') })));
  const mechanicalDefaults = family?.id === 'mechanical_assembly'
    ? family.parameters.filter((item) => !Object.prototype.hasOwnProperty.call(extractedMechanical, item.name))
    : [];
  const missing = proposalSource?.unresolved_questions?.filter((item: string) => /^Provide /i.test(item)) || proposalSource?.missing_parameters || [];
  const conflicts = proposalSource?.conflicts || proposalSource?.contradictions || [];
  const validationIssues = proposalSource?.validation_issues || [];
  const unsupported = proposalSource?.unsupported_requests || [];

  return <><ProductHeader active="new"/><main className="product-main">
    <p className="eyebrow">AEROLITH / DESIGN WORKSPACE</p><h1>Create an engineering project</h1>
    <p className="sub">Describe one supported design. A deterministic interpreter will prepare a reviewable proposal; the project is created only after you review it.</p>
    {error && <p className="inline-error" role="alert">{error}</p>}
    {!registry && !error && <p role="status">Loading registered design families…</p>}
    <section className="creation-workflow" aria-label="Design creation">
      <label className="creation-field">Project ID<input id="creation-project-id" value={projectId} maxLength={80} onChange={(event) => setProjectId(event.target.value)} disabled={busy}/><small>Projects are saved separately and can be reopened from the Studio switcher.</small></label>
      <fieldset className="creation-families"><legend>Choose a supported design family</legend>{registry?.families.map((item) => <label key={item.id} className={`creation-family ${familyId === item.id ? 'selected' : ''}`}><input type="radio" name="design-family" value={item.id} checked={familyId === item.id} onChange={() => chooseFamily(item.id)} disabled={busy}/><span><strong>{item.display_name}</strong><small>{item.category}</small></span></label>)}</fieldset>
      {family && <div className="creation-family-notes"><strong>Generator scope</strong><ul>{family.capabilities.map((item) => <li key={item}>{item}</li>)}</ul><strong>Limitations</strong><ul>{family.limitations.map((item) => <li key={item}>{item}</li>)}</ul></div>}
      <label className="creation-field" htmlFor="creation-requirement">Engineering requirement<textarea id="creation-requirement" rows={5} maxLength={4000} value={requirement} onChange={(event) => { setRequirement(event.target.value); setReview(null); }} placeholder={familyId === 'electric_vehicle' ? 'Example: Create a two-seater electric vehicle, 4.2 m long, 1.8 m wide, targeting 300 km range.' : familyId === 'mechanical_assembly' ? 'Example: Shaft diameter 25 mm, shaft length 280 mm, baseplate length 240 mm, baseplate width 140 mm, torque 60 Nm, radial load 800 N and speed 1500 rpm.' : 'Example: Spur gear pair with 18 pinion teeth, 54 gear teeth, module 2 mm, face width 20 mm, 12 Nm input torque and 1450 rpm.'} disabled={busy}/></label>
      <div className="creation-actions"><button className="primary" disabled={busy || !family} onClick={() => interpret()}>{busy ? 'Working…' : 'Interpret requirement'}</button><button className="secondary-button" disabled={busy || !family} onClick={() => createProject(true)}>Create with validated family defaults</button></div>
      <p className="provenance">Default creation is an explicit action and uses the selected family's documented defaults. It does not imply that the defaults meet an unstated requirement.</p>
    </section>
    {review && <section className="creation-review" aria-live="polite">
      <p className="eyebrow">REVIEW BEFORE GENERATION</p><h2>{review.specification?.system_name || family?.display_name}</h2>
      <p>Selected family: <strong>{family?.id}</strong>. This interpretation is a proposal and has not changed any project.</p>
      <div className="creation-table" role="table" aria-label="Interpreted requirements">{parameters.map((item) => <div className="creation-param" role="row" key={item.name}><strong role="cell">{item.meaning || item.name.replaceAll('_', ' ')}</strong><span role="cell">{parameterDisplay(item)}</span><small>{item.status || item.source || 'PROPOSED'}{item.evidence ? ` · evidence: “${item.evidence}”` : ''}{item.derivation ? ` · ${item.derivation}` : ''}</small></div>)}</div>
      {missing.length > 0 && <div className="creation-notice error"><strong>Clarification required</strong><ul>{missing.map((item: string) => <li key={item}>{item}</li>)}</ul><p>Update the requirement above with these details, then interpret it again. No missing value will be filled silently.</p></div>}
      {conflicts.length > 0 && <div className="creation-notice error"><strong>Conflicting requirements</strong><ul>{conflicts.map((item: string) => <li key={item}>{item}</li>)}</ul></div>}
      {validationIssues.length > 0 && <div className="creation-notice error"><strong>Outside supported input limits</strong><ul>{validationIssues.map((item: string) => <li key={item}>{item}</li>)}</ul></div>}
      {unsupported.length > 0 && <div className="creation-notice warning"><strong>Unsupported scope requested</strong><ul>{unsupported.map((item: string) => <li key={item}>{item}</li>)}</ul><p>Narrow the request to the generator scope above before creating this project.</p></div>}
      {review.specification?.assumptions?.length > 0 && <div className="creation-notice warning"><strong>Assumptions to review</strong><ul>{review.specification.assumptions.map((item: string) => <li key={item}>{item}</li>)}</ul></div>}
      {mechanicalDefaults.length > 0 && <div className="creation-notice warning"><strong>Mechanical family defaults and omissions</strong><p>Unmentioned supported fields keep the listed family defaults; a null default remains unspecified. Defaults are not evidence that the design meets an unstated requirement.</p><ul>{mechanicalDefaults.map((item) => <li key={item.name}>{item.name.replaceAll('_', ' ')}: {item.default === undefined || item.default === null ? 'not specified' : `${item.default} ${item.unit}`}</li>)}</ul></div>}
      {review.specification?.limitations?.length > 0 && <div className="creation-notice"><strong>Engineering limitations</strong><ul>{review.specification.limitations.map((item: string) => <li key={item}>{item}</li>)}</ul></div>}
      {readiness(review) ? <button className="primary" disabled={busy} onClick={() => createProject(false)}>{busy ? 'Creating project…' : 'Create reviewed project and open Studio'}</button> : <p className="inline-status">This proposal cannot generate a project yet. Clarify missing inputs, resolve conflicts, and remove unsupported requests.</p>}
    </section>}
    {registry && <section className="planned-panel"><h2>Planned design areas</h2><p>These are not selectable and do not generate a project.</p><ul>{registry.planned_areas.map((area) => <li key={area}>{area} · unavailable</li>)}</ul></section>}
    <p><Link className="text-link" href="/">Back to Studio</Link></p>
  </main></>;
}
