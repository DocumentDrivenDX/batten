// What the desk and the read-only page both show.
import type {RequestRecord} from './api';

export function element<T extends HTMLElement>(selector: string): T {
  const value = document.querySelector<T>(selector);
  if (!value) throw new Error('Missing app control: ' + selector);
  return value;
}

export const notice = element<HTMLElement>('#notice');

export function message(text: string, error = false): void {
  notice.textContent = text;
  notice.dataset.error = String(error);
  notice.hidden = false;
}

// Report a failure, after what the notice already says if `keep`.
export function fail(text: string, keep = true): void {
  message((keep && !notice.hidden ? notice.textContent + ' ' : '') + text, true);
}

function statusLabel(state: string): string {
  return ({pending: 'Pending review', approved: 'Approved', rejected: 'Rejected'} as Record<string,string>)[state] || state;
}

export function person(id: string): string {
  return ({alex: 'Alex', blake: 'Blake', casey: 'Casey'} as Record<string,string>)[id] || id;
}

function badge(state: string): HTMLSpanElement {
  const value = document.createElement('span');
  value.className = 'badge ' + state;
  value.textContent = statusLabel(state);
  return value;
}

export function row(record: RequestRecord, pressed: boolean, open: () => void): HTMLLIElement {
  const item = document.createElement('li');
  const button = document.createElement('button');
  button.type = 'button';
  button.setAttribute('aria-pressed', String(pressed));
  const title = document.createElement('strong');
  title.textContent = record.title;
  const meta = document.createElement('span');
  meta.className = 'row-meta';
  const owner = document.createElement('span');
  owner.textContent = person(record.owner);
  meta.append(badge(record.state), owner);
  button.append(title, meta);
  button.addEventListener('click', open);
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

export function facts(record: RequestRecord): HTMLElement[] {
  const heading = document.createElement('h3'); heading.textContent = record.title;
  const list = document.createElement('dl');
  info('Requested by', person(record.owner), list);
  info('Current decision', statusLabel(record.state), list);
  if (record.decided_by) info('Decided by', person(record.decided_by), list);
  info('Revision', record.revision.slice(0, 12), list);
  return [badge(record.state), heading, list];
}
