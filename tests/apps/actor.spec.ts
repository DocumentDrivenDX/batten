import {test, expect, type Browser, type Page} from '@playwright/test';
import {AppHost} from './host.js';
import {choose, front, hidden, hold, loseResponse, trace, twoTabs} from './fixtures.js';

const SUBMIT = '**/api/operations/submit';
const CHANGED = 'Another person signed in, in this browser.';
const KEPT = ' The earlier change is still not confirmed. Sign in as Alex to check it.';
let app: AppHost;
test.beforeAll(async () => {test.setTimeout(300_000); app = await AppHost.create();});
test.afterAll(() => app.stop());

/** Two tabs that share one cookie, and the API answers the first one got. */
async function tabs(browser: Browser): Promise<{first: Page; second: Page; calls: string[]}> {
  const [first, second] = await twoTabs(browser);
  for (const page of [first, second]) await page.goto(app.url + '/apps/approval-desk/');
  return {first, second, calls: trace(first)};
}
async function submit(page: Page, title: string): Promise<void> {
  await page.locator('#title').fill(title);
  await page.locator('#submit').click();
}
async function shows(page: Page, actor: string, text: string): Promise<void> {
  await expect(page.locator('#notice')).toHaveText(text);
  await expect(page.locator('#actor')).toHaveValue(actor);
}
const rows = (page: Page) => page.locator('#requests strong');
const pending = (page: Page): Promise<string | null> => page.evaluate(() => localStorage.getItem('batten.approval.pending.alex'));

test('a change or read for the person before is refused and the tab follows', async ({browser}) => {
  const {first, second, calls} = await tabs(browser);
  await choose(second, 'casey');
  await submit(second, 'Fabricated by Casey');
  await expect(rows(second)).toHaveText('Fabricated by Casey');
  await choose(first, 'alex');
  await submit(first, 'Fabricated by Alex');
  await expect(rows(first)).toHaveText('Fabricated by Alex');
  await choose(second, 'casey');
  calls.length = 0;
  let typable = true;
  await first.route('**/api/session', async route => {typable = await first.locator('#title').isEnabled(); await route.continue();}, {times: 1});
  await submit(first, 'Fabricated stale change');
  await shows(first, 'casey', CHANGED + ' The change was not saved.');
  expect(typable).toBe(false);
  await expect(first.locator('#title')).toBeEnabled();
  await expect(rows(first)).toHaveText('Fabricated by Casey');
  await expect(first.locator('#detail')).not.toContainText('Alex');
  await expect(first.locator('#observe')).toBeHidden();
  expect(await pending(first)).toBeNull();
  await first.waitForTimeout(500); // No loop, and the change is not sent again.
  expect(calls).toEqual(['submit alex 409', 'session undefined 200', 'list casey 200']);
  // Alex is not locked out.
  await choose(first, 'alex');
  await submit(first, 'Fabricated second try');
  await expect(rows(first)).toHaveCount(2);
  await second.locator('#refresh').click();
  await shows(second, 'alex', CHANGED);
  // A tab that comes to the front asks who is signed in.
  await choose(second, 'casey');
  for (const draft of ['#title', '#edit-title']) await first.locator(draft).fill('Fabricated draft');
  calls.length = 0;
  await front(first);
  await shows(first, 'casey', CHANGED);
  await expect(first.locator('#title')).toHaveValue('');
  await expect(first.locator('#edit-title')).toHaveValue('Fabricated by Casey');
  await expect(rows(first)).toHaveText('Fabricated by Casey');
  expect(calls).toEqual(['session undefined 200', 'list casey 200']);
});

test('an unconfirmed change survives a check refused for another person', async ({browser}) => {
  const {first, second} = await tabs(browser);
  await choose(first, 'alex');
  await first.route(SUBMIT, loseResponse);
  await submit(first, 'Fabricated lost answer');
  await expect(first.locator('#notice')).toContainText('response was lost');
  await first.unroute(SUBMIT, loseResponse);
  const kept = await pending(first);
  expect(kept).toContain('Fabricated lost answer');
  await choose(second, 'casey');
  await first.locator('#observe').click();
  await shows(first, 'casey', CHANGED + KEPT);
  expect(await pending(first)).toBe(kept);
  await choose(first, 'alex');
  await second.evaluate(() => fetch('./api/logout', {method: 'POST'}));
  await first.locator('#observe').click();
  await shows(first, '', 'You are signed out in this browser.' + KEPT);
  await expect(rows(first)).toHaveCount(0);
  expect(await pending(first)).toBe(kept);
  await choose(first, 'alex');
  await first.locator('#observe').click();
  await shows(first, 'alex', 'The original outcome is confirmed.');
  await expect(rows(first).filter({hasText: 'Fabricated lost answer'})).toHaveCount(1);
  expect(await pending(first)).toBeNull();
});

test('a lost answer still lets the tab follow, and a refused check keeps the change', async ({browser}) => {
  const {first, second} = await tabs(browser);
  await choose(first, 'alex');
  await first.route(SUBMIT, async route => {
    await route.fetch();
    await choose(second, 'casey');
    await front(first);
    await route.abort('failed');
  }, {times: 1});
  await submit(first, 'Fabricated during a switch');
  await shows(first, 'casey', CHANGED + KEPT);
  await expect(first.locator('#requests')).not.toContainText('Alex');
  const kept = await pending(first);
  expect(kept).toContain('Fabricated during a switch');
  // The same person, but the check is refused.
  await choose(first, 'alex');
  await first.route(SUBMIT, route => route.fulfill({status: 403, json: {status: 'denied', code: 'DENIED'}}), {times: 1});
  await first.locator('#observe').click();
  await shows(first, 'alex', 'The original outcome is still not confirmed. Check it again before doing anything else.');
  expect(await pending(first)).toBe(kept);
  await first.locator('#observe').click();
  await shows(first, 'alex', 'The original outcome is confirmed.');
  expect(await pending(first)).toBeNull();
});

test('two tabs of one person keep each other\'s unconfirmed change', async ({browser}) => {
  const {first, second} = await tabs(browser);
  for (const page of [first, second]) await choose(page, 'alex');
  await second.route(SUBMIT, loseResponse, {times: 1});
  await submit(second, 'Fabricated in the second tab');
  await expect(second.locator('#notice')).toContainText('response was lost');
  const kept = await pending(first);
  await submit(first, 'Fabricated in the first tab');
  await shows(first, 'alex', 'An earlier operation needs its original outcome checked.');
  expect(await pending(first)).toBe(kept);
  await first.locator('#observe').click();
  await shows(first, 'alex', 'The original outcome is confirmed.');
  await expect(first.locator('#title')).toHaveValue('Fabricated in the first tab');
  await second.locator('#observe').click();
  await shows(second, 'alex', 'Another tab already settled that change.');
  // The stored record became another change before the answer came.
  await first.route(SUBMIT, async route => {
    await second.evaluate(record => localStorage.setItem('batten.approval.pending.alex', record!), kept);
    await route.continue();
  }, {times: 1});
  await submit(first, 'Fabricated in the first tab');
  await shows(first, 'alex', 'The current record has been saved.');
  await expect(rows(first).filter({hasText: 'in the first tab'})).toHaveCount(1);
  expect(await pending(first)).toBe(kept);
});

test('the desk shows and draws nothing until the host says who is signed in', async ({browser}) => {
  const {first, second} = await tabs(browser);
  await choose(first, 'alex');
  await submit(first, 'Fabricated and kept');
  await first.locator('#edit-title:enabled').waitFor();
  // No draft can be typed while the page is about to draw its field again.
  const reload = await hold(first, '**/api/operations/list');
  await submit(first, 'Fabricated and kept as well');
  await shows(first, 'alex', 'The current record has been saved.');
  await expect(first.locator('#edit-title')).toBeDisabled();
  await reload.release();
  for (const draft of ['#title', '#edit-title']) await first.locator(draft).fill('Fabricated draft of Alex');
  // The same person: the rows and both drafts come back as they were.
  let who = await hold(first, '**/api/session');
  await front(first);
  await hidden(first);
  await who.release();
  await expect(rows(first).first()).toBeVisible();
  for (const draft of ['#title', '#edit-title']) await expect(first.locator(draft)).toHaveValue('Fabricated draft of Alex');
  // The same person, with a change on its way: its answer waits and is then shown.
  let [sent, read] = [await hold(first, SUBMIT), await hold(first, '**/api/session')];
  await first.locator('#submit').click();
  await sent.sent;
  await front(first);
  await sent.release();
  await hidden(first);
  await read.release();
  await shows(first, 'alex', 'The current record has been saved.');
  expect(await pending(first)).toBeNull();
  // Another person: a late list is never drawn, and the late answer to a change waits for its sender.
  for (const [url, button] of [['**/api/operations/list', '#refresh'], [SUBMIT, '#submit']]) {
    await first.locator('#title').fill('Fabricated late change');
    [sent, who] = [await hold(first, url), await hold(first, '**/api/session')];
    await first.locator(button).click();
    await sent.sent;
    await choose(second, 'casey');
    await front(first);
    await hidden(first);
    await sent.release();
    await hidden(first);
    await who.release();
    await shows(first, 'casey', CHANGED + (url === SUBMIT ? KEPT : ''));
    await expect(first.locator('#title')).toHaveValue('');
    await expect(first.locator('main')).not.toContainText('late change');
    await expect(first.locator('#observe')).toBeHidden();
    if (url === SUBMIT) expect(await pending(first)).toContain('Fabricated late change');
    await choose(first, 'alex');
  }
  await shows(first, 'alex', 'Your earlier change was saved.');
  await expect(rows(first).filter({hasText: 'Fabricated late change'})).toHaveCount(1);
  expect(await pending(first)).toBeNull();
});

test('both pages ask one question at a time, again until the host answers, and then no more', async ({browser}) => {
  const {first, second} = await tabs(browser);
  for (const path of ['', 'assets/requests.html']) {
    await choose(second, 'alex');
    await first.goto(app.url + '/apps/approval-desk/' + path);
    await first.locator('#refresh:enabled').waitFor();
    const asked: string[] = [];
    let down = true;
    await first.route('**/api/session', route => {asked.push(down ? 'lost' : 'answered'); return down ? route.abort('failed') : route.continue();});
    const status = first.locator('#checking');
    await front(first);
    await expect(status).toHaveText('The host does not answer. Trying again…');
    await first.waitForTimeout(700); // Two chains would ask at different times.
    await front(first);
    await expect.poll(() => asked.length, {timeout: 10_000}).toBe(3); // Two focuses and one retry, not two.
    await expect(status).toHaveText('The host does not answer. Trying again…');
    await expect(first.locator('#requests')).toBeHidden();
    await choose(second, 'casey');
    down = false;
    await expect(status).toBeHidden();
    await expect(first.locator('#notice')).toHaveText(CHANGED);
    await first.waitForTimeout(2500);
    expect(asked).toEqual(['lost', 'lost', 'lost', 'answered']);
    await first.unroute('**/api/session');
  }
});
