import {invoke, login, session, type Actor, type Call, type Outcome, type RequestRecord} from './api';

function element<T extends HTMLElement>(selector: string): T {
  const value = document.querySelector<T>(selector);
  if (!value) throw new Error('Missing app control: ' + selector);
  return value;
}

const actorSelect = element<HTMLSelectElement>('#actor');
const requests = element<HTMLUListElement>('#requests');
const detail = element<HTMLElement>('#detail');
const notice = element<HTMLElement>('#notice');
const observe = element<HTMLButtonElement>('#observe');
const submit = element<HTMLButtonElement>('#submit');
const summary = element<HTMLTextAreaElement>('#title');
const refresh = element<HTMLButtonElement>('#refresh');
let actor: Actor | null = null;
let records: RequestRecord[] = [];
let selected: RequestRecord | null = null;
let pending: Call | null = null;
let epoch = 0;
let busy = false;
let needsRefresh = false;
let lookAgain = false;
const PENDING = 'batten.approval.pending.';

function message(text: string, error = false): void {
  notice.textContent = text;
  notice.dataset.error = String(error);
  notice.hidden = false;
}

// Report a failure, after what the notice already says if `keep`.
function fail(text: string, keep = true): void {
  message((keep && !notice.hidden ? notice.textContent + ' ' : '') + text, true);
}

function statusLabel(state: string): string {
  return ({pending: 'Pending review', approved: 'Approved', rejected: 'Rejected'} as Record<string,string>)[state] || state;
}

function person(id: string): string {
  return ({alex: 'Alex', blake: 'Blake', casey: 'Casey'} as Record<string,string>)[id] || id;
}

function savePending(call: Call): void {
  pending = call;
  if (actor) localStorage.setItem(PENDING + actor.id, JSON.stringify(call));
}

// The answer to `call` is definite. Tabs share the stored record, so it may by now hold another change.
function forget(owner: string, call: Call): void {
  if (pending?.key === call.key) {pending = null; render();}
  if (localStorage.getItem(PENDING + owner)?.includes(`"key":"${call.key}"`)) localStorage.removeItem(PENDING + owner);
}

function badge(state: string): HTMLSpanElement {
  const value = document.createElement('span');
  value.className = 'badge ' + state;
  value.textContent = statusLabel(state);
  return value;
}

function row(record: RequestRecord): HTMLLIElement {
  const item = document.createElement('li');
  const button = document.createElement('button');
  button.type = 'button';
  button.setAttribute('aria-pressed', String(record.id === selected?.id));
  const title = document.createElement('strong');
  title.textContent = record.title;
  const meta = document.createElement('span');
  meta.className = 'row-meta';
  const owner = document.createElement('span');
  owner.textContent = person(record.owner);
  meta.append(badge(record.state), owner);
  button.append(title, meta);
  button.addEventListener('click', () => {selected = record; render(); detail.focus();});
  item.append(button);
  return item;
}

function info(label: string, text: string, list: HTMLDListElement): void {
  const term = document.createElement('dt');
  term.textContent = label;
  const description = document.createElement('dd');
  description.textContent = text;
  list.append(term, description);
}

function action(label: string, operation: string, inputs: Record<string,string>, className = ''): HTMLButtonElement {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = label;
  button.className = className;
  button.disabled = busy || !!pending || needsRefresh;
  button.addEventListener('click', () => void mutate({operation, inputs, key: crypto.randomUUID()}));
  return button;
}

function editable(record: RequestRecord): void {
  const label = document.createElement('label');
  label.htmlFor = 'edit-title'; label.textContent = 'Update the pending summary';
  const input = document.createElement('textarea');
  input.id = 'edit-title'; input.value = record.title; input.maxLength = 240;
  const button = document.createElement('button');
  button.textContent = 'Save changes'; button.type = 'button';
  button.disabled = busy || !!pending || needsRefresh;
  button.addEventListener('click', () => {
    if (!input.value.trim()) {message('Add a request summary first.', true); input.focus(); return;}
    void mutate({operation: 'edit', inputs: {id: record.id, title: input.value.trim(), revision: record.revision}, key: crypto.randomUUID()});
  });
  const controls = document.createElement('div'); controls.className = 'actions'; controls.append(button);
  detail.append(label, input, controls);
}

function renderDetail(): void {
  detail.replaceChildren();
  if (!selected) {
    const text = document.createElement('p'); text.className = 'detail-placeholder';
    text.textContent = 'Select a request to inspect its current record.'; detail.append(text); return;
  }
  const record = selected;
  const heading = document.createElement('h3'); heading.textContent = record.title;
  const list = document.createElement('dl');
  info('Requested by', person(record.owner), list);
  info('Current decision', statusLabel(record.state), list);
  if (record.decided_by) info('Decided by', person(record.decided_by), list);
  info('Revision', record.revision.slice(0, 12), list);
  detail.append(badge(record.state), heading, list);
  if (record.state !== 'pending') return;
  if (record.owner === actor?.id) {editable(record); return;}
  if (!actor?.can_review) return;
  const hint = document.createElement('p'); hint.textContent = 'Your decision applies to the revision shown. If the request changes, inspect it again.';
  const controls = document.createElement('div'); controls.className = 'actions';
  controls.append(action('Approve request', 'decide', {id: record.id, revision: record.revision, decision: 'approved'}), action('Reject request', 'decide', {id: record.id, revision: record.revision, decision: 'rejected'}, 'reject'));
  detail.append(hint, controls);
}

function render(): void {
  requests.replaceChildren(...records.map(row));
  element('#empty').hidden = records.length > 0;
  element('#count').textContent = actor ? `${records.length} requests in this view` : 'Choose an identity to begin.';
  submit.disabled = !actor || busy || !!pending;
  summary.disabled = !actor;
  refresh.disabled = !actor || busy;
  observe.hidden = !pending;
  renderDetail();
}

// After a refusal, show whoever is signed in if that is no longer the person shown. True: the page moved on.
async function follow(outcome: Outcome, note: string): Promise<boolean> {
  const current = epoch;
  const changed = outcome.status === 'actor_changed'
    || (outcome.status === 'denied' && (await session().catch(() => null))?.id !== actor?.id);
  if (changed && current === epoch) await enter('', note);
  return current !== epoch;
}

async function list(person: Actor, note?: string): Promise<void> {
  const current = epoch;
  const outcome = await invoke({operation: 'list', inputs: {}}, person.id);
  if (current !== epoch) return;
  if (outcome.status === 'succeeded') {
    records = outcome.result?.rows || [];
    selected = records.find(record => record.id === selected?.id) || records[0] || null;
  } else {
    records = []; selected = null; render();
    if (note !== undefined && await follow(outcome, note)) return;
    fail('This view is unavailable or your access has changed. Refresh to try again.', note === undefined);
  }
  needsRefresh = false; render();
}

// `note` is added to the news that the person changed. Without it, a refusal is shown and not followed,
// so that entering never repeats itself.
async function load(note?: string): Promise<void> {
  if (!actor) return;
  const current = epoch;
  requests.setAttribute('aria-busy', 'true');
  try {await list(actor, note);}
  catch {if (current === epoch) fail('The host is unavailable. Your records have not been changed.', note === undefined);}
  finally {if (current === epoch) requests.setAttribute('aria-busy', 'false');}
}

function explain(outcome: Outcome): void {
  if (outcome.status === 'precondition_failed') message('This request changed or cannot be decided by this identity. Refresh and inspect the current record.', true);
  else if (outcome.status === 'denied') message('Your current identity cannot perform this action.', true);
  else if (outcome.status === 'uncertain') message('The outcome is not confirmed. Check the original outcome before doing anything again.', true);
  else if (outcome.status === 'invalid') message('Check the supplied values. No valid change was accepted.', true);
  else message('The operation is unavailable. Keep the original outcome identity for recovery.', true);
}

const REFUSED = ['actor_changed', 'denied', 'invalid', 'precondition_failed'];
function definite(outcome: Outcome, first: boolean): boolean {
  if (outcome.status === 'succeeded') return true;
  // A refused check says nothing about the change. Only its receipt, which shows no effect, does.
  return first ? REFUSED.includes(outcome.status) : outcome.code === 'stale_or_denied';
}

function refused(outcome: Outcome): void {
  needsRefresh = outcome.status === 'precondition_failed';
  explain(outcome);
}

function unconfirmed(owner: string): string {
  return `The earlier change is still not confirmed. Sign in as ${person(owner)} to check it.`;
}

async function settle(call: Call, outcome: Outcome, first: boolean, owner: string): Promise<void> {
  if (outcome.status === 'succeeded') {
    message(first ? 'The current record has been saved.' : 'The original outcome is confirmed.');
    if (call.operation === 'submit' && call.inputs.title === summary.value.trim()) summary.value = '';
    await load('Your change was saved.');
    return;
  }
  if (await follow(outcome, first ? 'The change was not saved.' : unconfirmed(owner))) return;
  if (first || definite(outcome, first)) refused(outcome);
  else message('The original outcome is still not confirmed. Check it again before doing anything else.', true);
}

// Record a new change before it is sent, unless another tab has one open: then show that one.
function claim(call: Call, first: boolean): boolean {
  if (!first) return true;
  notice.hidden = true; restorePending();
  if (!pending) savePending(call);
  render();
  return pending === call;
}

async function check(): Promise<void> {
  if (!pending || !actor || busy) return;
  if (localStorage.getItem(PENDING + actor.id)) {await mutate(pending, 'observe'); return;}
  pending = null; message('Another tab already settled that change.'); render();
  await load('');
}

async function mutate(call: Call, phase = 'invoke'): Promise<void> {
  const first = phase === 'invoke';
  if (!actor || busy || !claim(call, first)) return;
  const current = epoch; const owner = actor.id;
  busy = true; render();
  try {
    const outcome = await invoke(call, owner, phase);
    if (definite(outcome, first)) forget(owner, call);
    if (current === epoch) await settle(call, outcome, first, owner);
  } catch {if (current === epoch) message('The response was lost. Check the original outcome; do not submit a new command.', true);}
  finally {if (current === epoch) {busy = false; ready();}}
}

function restorePending(): void {
  if (!actor) return;
  const stored = localStorage.getItem(PENDING + actor.id);
  if (!stored) return;
  try {
    const value = JSON.parse(stored);
    if (!['submit', 'edit', 'decide'].includes(value.operation) || typeof value.key !== 'string' || !value.inputs || typeof value.inputs !== 'object') throw new Error('Invalid recovery identity');
    savePending(value);
    fail('An earlier operation needs its original outcome checked.');
  } catch {fail('The saved recovery record is unreadable. Inspect records before making another change.'); needsRefresh = true;}
}

function announce(note = ''): void {
  fail((actor ? 'Another person signed in, in this browser. ' : 'You are signed out in this browser. ') + note);
}

async function arrive(chosen: string, note?: string): Promise<void> {
  const current = epoch;
  if (chosen) await login(chosen);
  const value = await session();
  if (current !== epoch) return;
  summary.value = ''; actor = value; actorSelect.value = value?.id || '';
  if (note !== undefined || (chosen && value?.id !== chosen)) announce(note);
  restorePending();
  await load();
}

// Clear the page, log in as `chosen` if given, then show whoever the session says is signed in.
async function enter(chosen = '', note?: string): Promise<void> {
  const current = ++epoch;
  busy = false; actor = null; records = []; selected = null; pending = null; needsRefresh = false; lookAgain = false;
  summary.value = ''; // An edit draft goes with the detail.
  actorSelect.disabled = true; notice.hidden = true; requests.setAttribute('aria-busy', 'false'); render();
  try {await arrive(chosen, note);}
  catch {if (current === epoch) fail((chosen ? 'This local identity is unavailable. ' : 'Start the local host to use this app. ') + (note || ''));}
  finally {if (current === epoch) {actorSelect.disabled = false; ready();}}
}

// What to tell a person whose view is replaced; nothing if nobody was signed in.
function left(): string | undefined {
  if (!actor) return undefined;
  return pending ? unconfirmed(actor.id) : '';
}

function ready(): void {
  render();
  if (lookAgain) void look();
}

// Another tab may have signed in or out. While this page is busy, the question waits.
async function look(): Promise<void> {
  lookAgain = busy || actorSelect.disabled;
  if (document.hidden || lookAgain) return;
  const current = epoch;
  const value = await session().catch(() => actor); // The next request reports a host that is down.
  if (current !== epoch || value?.id === actor?.id) return;
  if (busy) lookAgain = true;
  else await enter('', left());
}

actorSelect.addEventListener('change', () => void enter(actorSelect.value));
refresh.addEventListener('click', () => void load(''));
document.addEventListener('visibilitychange', () => void look());
observe.addEventListener('click', () => void check());
element<HTMLFormElement>('#submit-form').addEventListener('submit', event => {
  event.preventDefault();
  if (!summary.value.trim()) {summary.focus(); return;}
  void mutate({operation: 'submit', inputs: {title: summary.value.trim()}, key: crypto.randomUUID()});
});
void enter();
