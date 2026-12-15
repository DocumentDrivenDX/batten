import {invoke, login, session, type Actor, type Call, type Outcome, type RequestRecord} from './api';
import {element, facts, fail, message, notice, person, recheck, row, settled} from './view';

const actorSelect = element<HTMLSelectElement>('#actor');
const requests = element<HTMLUListElement>('#requests');
const detail = element<HTMLElement>('#detail');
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

function savePending(call: Call): void {
  pending = call;
  if (actor) localStorage.setItem(PENDING + actor.id, JSON.stringify(call));
}

// Tabs share the stored record, so it may by now hold another change.
function stored(owner: string, call: Call): boolean {
  return !!localStorage.getItem(PENDING + owner)?.includes(`"key":"${call.key}"`);
}

// The answer to `call` is definite. Its sender still has to hear it.
function keep(owner: string, call: Call, saved: boolean): void {
  if (stored(owner, call)) localStorage.setItem(PENDING + owner, JSON.stringify({...call, saved}));
}

function forget(owner: string, call: Call): void {
  if (pending?.key === call.key) {pending = null; render();}
  if (stored(owner, call)) localStorage.removeItem(PENDING + owner);
}

const became = (saved: boolean): string => `Your earlier change was ${saved ? '' : 'not '}saved.`;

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
  input.disabled = busy; // The answer draws this again, and a draft typed meanwhile would be lost.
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
  detail.append(...facts(record));
  if (record.state !== 'pending') return;
  if (record.owner === actor?.id) {editable(record); return;}
  if (!actor?.can_review) return;
  const hint = document.createElement('p'); hint.textContent = 'Your decision applies to the revision shown. If the request changes, inspect it again.';
  const controls = document.createElement('div'); controls.className = 'actions';
  controls.append(action('Approve request', 'decide', {id: record.id, revision: record.revision, decision: 'approved'}), action('Reject request', 'decide', {id: record.id, revision: record.revision, decision: 'rejected'}, 'reject'));
  detail.append(hint, controls);
}

function render(): void {
  requests.replaceChildren(...records.map(record => row(record, record.id === selected?.id, () => {selected = record; render(); detail.focus();})));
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
  await settled();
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
  catch {await settled(); if (current === epoch) fail('The host is unavailable. Your records have not been changed.', note === undefined);}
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

// An answer that came while the page asked who is signed in, or after it moved on, waits in the sender's record.
async function conclude(call: Call, outcome: Outcome, first: boolean, owner: string, current: number): Promise<void> {
  const known = definite(outcome, first);
  if (known) keep(owner, call, outcome.status === 'succeeded');
  await settled();
  const here = known && actor?.id === owner;
  if (here) forget(owner, call);
  if (current === epoch) await settle(call, outcome, first, owner);
  else if (here) {message(became(outcome.status === 'succeeded')); await load('');}
}

async function mutate(call: Call, phase = 'invoke'): Promise<void> {
  const first = phase === 'invoke';
  if (!actor || busy || !claim(call, first)) return;
  const current = epoch; const owner = actor.id;
  busy = true; render();
  try {await conclude(call, await invoke(call, owner, phase), first, owner, current);}
  catch {await settled(); if (current === epoch) message('The response was lost. Check the original outcome; do not submit a new command.', true);}
  finally {if (current === epoch) {busy = false; ready();}}
}

function restorePending(): void {
  if (!actor) return;
  const text = localStorage.getItem(PENDING + actor.id);
  if (!text) return;
  try {
    const value = JSON.parse(text);
    if (!['submit', 'edit', 'decide'].includes(value.operation) || typeof value.key !== 'string' || !value.inputs || typeof value.inputs !== 'object') throw new Error('Invalid recovery identity');
    if (typeof value.saved === 'boolean') {forget(actor.id, value); fail(became(value.saved)); return;}
    savePending(value);
    fail('An earlier operation needs its original outcome checked.');
  } catch {fail('The saved recovery record is unreadable. Inspect records before making another change.'); needsRefresh = true;}
}

function announce(note = ''): void {
  fail((actor ? 'Another person signed in, in this browser. ' : 'You are signed out in this browser. ') + note);
}

async function arrive(chosen: string, note?: string, confirmed?: Actor | null): Promise<void> {
  const current = epoch;
  if (chosen) await login(chosen);
  const value = confirmed === undefined ? await session() : confirmed;
  if (current !== epoch) return;
  summary.value = ''; actor = value; actorSelect.value = value?.id || '';
  if (note !== undefined || (chosen && value?.id !== chosen)) announce(note);
  restorePending();
  await load();
}

// Clear the page, log in as `chosen` if given, then show `confirmed`, or else whoever the session says is signed in.
async function enter(chosen = '', note?: string, confirmed?: Actor | null): Promise<void> {
  const current = ++epoch;
  busy = false; actor = null; records = []; selected = null; pending = null; needsRefresh = false; lookAgain = false;
  summary.value = ''; // An edit draft goes with the detail.
  actorSelect.disabled = true; notice.hidden = true; requests.setAttribute('aria-busy', 'false'); render();
  try {await arrive(chosen, note, confirmed);}
  catch {if (current === epoch) fail((chosen ? 'This local identity is unavailable. ' : 'Start the local host to use this app. ') + (note || ''));}
  finally {if (current === epoch) {actorSelect.disabled = false; ready();}}
}

// What to tell a person whose view is replaced; nothing if nobody was signed in.
function left(): string | undefined {
  if (!actor) return undefined;
  return pending ? unconfirmed(actor.id) : '';
}

function entering(): boolean {
  return !actor && actorSelect.disabled;
}

function ready(): void {
  render();
  if (lookAgain) void look();
}

async function leave(value: Actor | null): Promise<void> {
  if (entering()) lookAgain = true;
  else await enter('', left(), value);
}

// While someone is being signed in the question waits, so that `enter` keeps its note.
async function look(): Promise<void> {
  if (document.hidden) return;
  lookAgain = entering();
  if (!lookAgain) await recheck(() => actor, leave);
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
