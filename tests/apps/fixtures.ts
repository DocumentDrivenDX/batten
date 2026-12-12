import {test as base, type Browser, type Page, type Route} from '@playwright/test';
import {AppHost} from './host.js';

export const test = base.extend<object, {app: AppHost}>({
  app: [async ({}, use) => {
    const app = await AppHost.create();
    try {await use(app);} finally {await app.stop();}
  }, {scope: 'worker', timeout: 300_000}],
});
export {expect} from '@playwright/test';

export interface RequestRow {
  id: string; owner: string; state: string; decided_by: string | null;
  title: string; revision: string;
}
export interface Outcome {
  http: number; status: string; result?: {rows: RequestRow[]; cursor: string | null};
}
export async function login(browser: Browser, url: string, actor: string): Promise<Page> {
  const page = await browser.newPage();
  await page.goto(url);
  await page.getByRole('link', {name: 'Open Approval desk', exact: true}).click();
  await page.locator('#actor').selectOption(actor);
  await page.locator('#actor:enabled').waitFor();
  await page.locator('#refresh:enabled').waitFor();
  return page;
}
export async function api(page: Page, operation: string, inputs: Record<string, string>, key?: string): Promise<Outcome> {
  return await page.evaluate(async ({operation, inputs, key}) => {
    const response = await fetch('./api/operations/' + operation, {method: 'POST', headers: {'content-type': 'application/json'}, body: JSON.stringify({inputs, ...(key ? {key} : {})})});
    return {http: response.status, ...await response.json()};
  }, {operation, inputs, key});
}
export async function loseResponse(route: Route): Promise<void> {
  await route.fetch();
  await route.abort('failed');
}
export async function choose(page: Page, actor: string): Promise<void> {
  await page.locator('#actor').selectOption(actor);
  await page.locator('#refresh:enabled').waitFor();
}
// A tab that comes to the front.
export const front = (page: Page): Promise<boolean> => page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
/** Two tabs that share one cookie. */
export async function twoTabs(browser: Browser): Promise<[Page, Page]> {
  const context = await browser.newContext();
  return [await context.newPage(), await context.newPage()];
}
/** The API answers a page gets: the query or endpoint, the actor sent and the status. */
export function trace(page: Page): string[] {
  const calls: string[] = [];
  page.on('response', response => {
    const [name, request] = [response.url().split('/').pop(), response.request()];
    if (!response.url().includes('/api/')) return;
    const asked = name === 'graphql' ? (request.postDataJSON() as {query: string}).query.split('(')[0] : name;
    calls.push(`${asked} ${request.headers()['x-batten-actor']} ${response.status()}`);
  });
  return calls;
}
