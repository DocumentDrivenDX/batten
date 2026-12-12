import {randomUUID} from 'node:crypto';
import {test, expect, type Browser, type Page} from '@playwright/test';
import {AppHost} from './host.js';
import {api, choose, front, trace, twoTabs} from './fixtures.js';

const GRAPHQL = '**/api/graphql';
const CHANGED = 'Another person signed in, in this browser.';
let app: AppHost;
test.beforeAll(async ({browser}) => {
  test.setTimeout(300_000);
  app = await AppHost.create();
  const page = await browser.newPage();
  await page.goto(app.url + '/apps/approval-desk/');
  for (const [actor, count] of [['casey', 1], ['alex', 12]] as const) {
    await choose(page, actor);
    for (let index = 1; index <= count; index++) expect((await api(page, 'submit', {title: `Fabricated ${actor} ${index}`}, randomUUID())).status).toBe('succeeded');
  }
  await page.close();
});
test.afterAll(() => app.stop());

/** The desk and the read-only page in two tabs that share one cookie, and the answers the page got. */
async function tabs(browser: Browser, actor: string): Promise<{desk: Page; page: Page; calls: string[]}> {
  const [desk, page] = await twoTabs(browser);
  await desk.goto(app.url + '/apps/approval-desk/');
  await choose(desk, actor);
  const calls = trace(page);
  await page.goto(app.url + '/apps/approval-desk/assets/requests.html');
  return {desk, page, calls};
}
/** Keep the host's next answer from the page. `sent` resolves once the host gave it; `release` delivers it. */
async function hold(page: Page, url: string): Promise<{sent: Promise<void>; release: () => Promise<void>}> {
  let [taken, give, open] = [false, (): void => {}, (): void => {}];
  const sent = new Promise<void>(done => {give = done;});
  const opened = new Promise<void>(done => {open = done;});
  // Not `times: 1`: when the last such route is done, Playwright lets other held requests go.
  await page.route(url, async route => {
    if (taken) return route.fallback();
    taken = true;
    const response = await route.fetch();
    give();
    await opened;
    await route.fulfill({response});
  });
  return {sent, release: async () => {
    const arrived = page.waitForResponse(url);
    open();
    await (await arrived).finished();
    await page.waitForTimeout(300);
  }};
}
const rows = (page: Page) => page.locator('#requests strong');
const SESSION = 'session undefined 200';
const LIST = 'query documentsRequestsQuery alex';

test('two people read the list, the next page and one request', async ({browser}) => {
  const {desk, page, calls} = await tabs(browser, 'alex');
  await expect(page.locator('#who')).toHaveText('Alex');
  await expect(page.locator('#count')).toHaveText('Requests 1 to 10');
  const first = await rows(page).allTextContents();
  await page.locator('#next').click();
  await expect(page.locator('#count')).toHaveText('Requests 11 to 12');
  await expect(page.locator('#next')).toBeHidden();
  const all = [...first, ...await rows(page).allTextContents()];
  expect(new Set(all)).toEqual(new Set(Array.from({length: 12}, (_, index) => `Fabricated alex ${index + 1}`)));
  await rows(page).first().click();
  await expect(page.locator('#detail h3')).toHaveText(all[10]);
  await expect(page.locator('#detail dl')).toContainText('Alex');
  expect(calls).toEqual([SESSION, LIST + ' 200', LIST + ' 200', 'query documentsRequestQuery alex 200']);
  // A request that is gone for this person says so.
  await page.route(GRAPHQL, route => route.continue({postData: {...route.request().postDataJSON() as object, variables: {id: 'f'.repeat(32)}}}), {times: 1});
  await rows(page).last().click();
  await expect(page.locator('#detail')).toHaveText('This request is no longer available to you.');
  // Blake reviews, so Blake sees everybody's. The old rows go when the tab comes to the front.
  await choose(desk, 'blake');
  await front(page);
  await expect(page.locator('#notice')).toHaveText(CHANGED);
  await expect(page.locator('#who')).toHaveText('Blake');
  await expect(page.locator('#count')).toHaveText('Requests 1 to 10');
  await page.locator('#next').click();
  await expect(page.locator('#count')).toHaveText('Requests 11 to 13');
  await page.getByRole('link', {name: 'Sign in or make a change'}).click();
  await expect(page.locator('#actor')).toHaveValue('blake');
});

test('a login in another tab or an ended session clears the rows', async ({browser}) => {
  const {desk, page} = await tabs(browser, 'alex');
  await expect(rows(page)).toHaveCount(10);
  await rows(page).first().click();
  await expect(page.locator('#detail h3')).toBeVisible();
  await choose(desk, 'casey');
  await page.locator('#next').click();
  await expect(page.locator('#notice')).toHaveText(CHANGED);
  await expect(rows(page)).toHaveText(['Fabricated casey 1']);
  await expect(page.locator('#detail')).not.toContainText('alex');
  // The host forgets its sessions when it restarts; the cookie stays, as it does on expiry.
  await app.stop();
  await app.start();
  await rows(page).first().click();
  await expect(page.locator('#notice')).toHaveText('You are signed out in this browser.');
  await expect(page.locator('#who')).toHaveText('Nobody');
  await expect(rows(page)).toHaveCount(0);
  await expect(page.locator('#detail')).not.toContainText('casey');
});

test('a late answer is discarded', async ({browser}) => {
  const {desk, page} = await tabs(browser, 'alex');
  await expect(rows(page)).toHaveCount(10);
  const late = await hold(page, GRAPHQL);
  await page.locator('#refresh').click();
  await late.sent;
  await choose(desk, 'casey');
  await front(page);
  await expect(rows(page)).toHaveText(['Fabricated casey 1']);
  await late.release();
  await expect(rows(page)).toHaveText(['Fabricated casey 1']);
  // Reading one draws the list again, so rows kept in memory would show too.
  await rows(page).first().click();
  await expect(page.locator('#detail h3')).toHaveText('Fabricated casey 1');
  await expect(rows(page)).toHaveText(['Fabricated casey 1']);
  await expect(page.locator('#who')).toHaveText('Casey');
});

test('nothing is shown or drawn until the host says who is signed in', async ({browser}) => {
  const {desk, page, calls} = await tabs(browser, 'alex');
  await page.locator('#next').click();
  await expect(rows(page)).toHaveCount(2);
  const [first, last] = await rows(page).allTextContents();
  const ask = async (index: number) => {
    const [detail, who] = [await hold(page, GRAPHQL), await hold(page, '**/api/session')];
    await rows(page).nth(index).click();
    await detail.sent;
    return {detail, who};
  };
  const hidden = async (): Promise<void> => {
    await expect(page.locator('#count')).toHaveText('Checking who is signed in…');
    await expect(rows(page)).toHaveCount(0);
    await expect(page.locator('#detail')).toBeHidden();
    await expect(page.locator('#next')).toBeHidden();
    await expect(page.locator('body')).not.toContainText('Alex');
  };
  // The same person: the rows and the late answer come back.
  const same = await ask(0);
  await front(page);
  await hidden();
  await same.detail.release();
  await hidden();
  await same.who.release();
  await expect(page.locator('#detail h3')).toHaveText(first);
  await expect(rows(page)).toHaveText([first, last]);
  await expect(page.locator('#count')).toHaveText('Requests 11 to 12');
  // Another person: the old answer is never drawn.
  const other = await ask(1);
  await choose(desk, 'casey');
  await front(page);
  await other.detail.release();
  await hidden();
  await other.who.release();
  await expect(page.locator('#who')).toHaveText('Casey');
  await expect(rows(page)).toHaveText(['Fabricated casey 1']);
  await expect(page.locator('#detail')).not.toContainText('alex');
  // The tab stays in front: the host itself refuses a read that was on its way when Alex signed in.
  await page.route(GRAPHQL, async route => {await choose(desk, 'alex'); await route.continue();}, {times: 1});
  calls.length = 0;
  await rows(page).first().click();
  await expect(page.locator('#who')).toHaveText('Alex');
  await expect(page.locator('#detail')).not.toContainText('casey');
  expect(calls[0]).toMatch(/^query documentsRequestQuery casey 4(01|09)$/);
});

test('a host without GraphQL or with another schema is explained once', async ({browser}) => {
  const {page, calls} = await tabs(browser, 'alex');
  await expect(rows(page)).toHaveCount(10);
  await page.route(GRAPHQL, route => route.fulfill({status: 403, json: {errors: [{extensions: {code: 'DENIED'}}]}}), {times: 1});
  await rows(page).first().click();
  await expect(page.locator('#notice')).toHaveText('The host refused that, so the list was read again.');
  await expect(rows(page)).toHaveCount(10);
  let loads = 0;
  page.on('load', () => {loads++;});
  await page.route(GRAPHQL, route => route.fulfill({status: 404, body: 'Not Found'}));
  await page.reload();
  await expect(page.locator('#notice')).toHaveText('This installation has no GraphQL, so this page cannot show requests. Use the approval desk instead.');
  await expect(page.locator('#count')).toHaveText('Requests could not be read.');
  await page.unroute(GRAPHQL);
  await page.route(GRAPHQL, route => route.continue({headers: {...route.request().headers(), 'x-lintel-api': '0'.repeat(64)}}));
  calls.length = 0;
  await page.reload();
  await expect(page.locator('#notice')).toHaveText('This page and the host do not match. Reload the page once. If this message stays, the installation needs an update.');
  await page.waitForTimeout(500);
  expect([loads, calls]).toEqual([2, [SESSION, LIST + ' 412']]);
});
