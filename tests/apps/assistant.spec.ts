// SD-010 slice 4: the desk assistant in a browser, over Tether's mounted API.
import {expect, test as base, type Browser, type Page} from '@playwright/test';
import {AgentHost} from './agent_host.js';

const test = base.extend<object, {agent: AgentHost}>({
  agent: [async ({}, use) => {
    const host = await AgentHost.create();
    try {await use(host);} finally {await host.stop();}
  }, {scope: 'worker', timeout: 300_000}],
});

type Trace = {kind: string; text?: string}[];

async function assistant(browser: Browser, url: string, actor: string): Promise<Page> {
  const page = await browser.newPage();
  // Record the page's provisional text and turn completion, in order.
  await page.addInitScript(() => {
    const trace: {kind: string; text?: string}[] = [];
    (window as unknown as {trace: typeof trace}).trace = trace;
    document.addEventListener('assistant-delta', event => trace.push({kind: 'delta', text: (event as CustomEvent<string>).detail}));
    document.addEventListener('assistant-complete', () => trace.push({kind: 'complete'}));
  });
  await page.goto(url + '/apps/approval-desk/');
  await page.locator('#actor').selectOption(actor);
  await page.locator('#refresh:enabled').waitFor();
  await page.goto(url + '/apps/approval-desk/assets/assistant.html');
  await page.locator('#send:enabled').waitFor();
  return page;
}

async function ask(page: Page, text: string): Promise<Trace> {
  await page.evaluate(() => {(window as unknown as {trace: Trace}).trace.length = 0;});
  await page.locator('#text').fill(text);
  await page.locator('#send').click();
  await page.waitForFunction(() => (window as unknown as {trace: Trace}).trace.some(item => item.kind === 'complete'));
  return await page.evaluate(() => (window as unknown as {trace: Trace}).trace);
}

function streamed(trace: Trace, reply: string): void {
  const done = trace.findIndex(item => item.kind === 'complete');
  const deltas = trace.slice(0, done).filter(item => item.kind === 'delta');
  expect(deltas.length).toBeGreaterThanOrEqual(2);
  expect(deltas.at(-1)?.text).toBe(reply);
  expect(deltas[0].text?.length).toBeLessThan(reply.length);
}

test('an answer streams, a reload resumes and follows, and other people are kept out', async ({agent, browser}) => {
  const blake = await assistant(browser, agent.url, 'blake');
  streamed(await ask(blake, 'Does anything wait for me?'), 'Nothing waits for you.');
  await expect(blake.locator('#log li[data-role="assistant"]')).toHaveText(['Nothing waits for you.']);
  const session = await blake.evaluate(() => localStorage.getItem('batten.desk.assistant.blake'));
  expect(session).toBeTruthy();

  // A reload reads the conversation back, follows /events again and streams the next answer.
  await blake.reload();
  await expect(blake.locator('#log li[data-role="user"]')).toHaveText(['Does anything wait for me?']);
  await expect(blake.locator('#log li[data-role="assistant"]')).toHaveText(['Nothing waits for you.']);
  await blake.locator('#send:enabled').waitFor();
  streamed(await ask(blake, 'And now?'), 'Nothing waits for you.');

  const changed = await blake.evaluate(async id => (await fetch(`../api/agent/sessions/${id}`, {headers: {'x-batten-actor': 'alex'}})).status, session);
  expect(changed).toBe(409);
  const alex = await assistant(browser, agent.url, 'alex');
  const foreign = await alex.evaluate(async id => (await fetch(`../api/agent/sessions/${id}`)).status, session);
  expect(foreign).toBe(404);
});

test('text after an emoji is assembled whole, and a reset drops provisional text', async ({agent, browser}) => {
  const blake = await assistant(browser, agent.url, 'blake');
  const greeting = '\u{1f44b} Hello \u{1f468}\u200d\u{1f4bb} reviewer.';
  const trace = await ask(blake, 'Say hello.');
  streamed(trace, greeting);
  for (const item of trace.filter(entry => entry.kind === 'delta')) {
    expect(greeting.startsWith(item.text ?? '')).toBe(true);
    expect(item.text).not.toMatch(/\p{Surrogate}/u);
  }

  // A stream that resets its attempt leaves no provisional text behind.
  const event = (name: string, data: object): string => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;
  await blake.route(/\/events\?/, route => route.fulfill({
    contentType: 'text/event-stream',
    body: 'retry: 600000\n\n' + event('reply_text', {attempt_id: 'a', offset: 0, text: 'Abandoned'}) + event('reply_reset', {attempt_id: 'a', reason: 'outage'}),
  }));
  await blake.reload();
  await blake.waitForFunction(() => (window as unknown as {trace: Trace}).trace.some(item => item.text === 'Abandoned'));
  await expect(blake.locator('#live')).toBeHidden();
});

test('the conversation is read past one page of history', async ({agent, browser}) => {
  const blake = await assistant(browser, agent.url, 'blake');
  const starts: string[] = [];
  // Two history slots per page, so one turn spans several pages.
  await blake.route(/\/history\?/, async route => {
    const url = new URL(route.request().url());
    starts.push(url.searchParams.get('start') ?? '');
    url.searchParams.set('limit', '2');
    await route.continue({url: url.href});
  });
  await blake.locator('#new').click();
  await ask(blake, 'Does anything wait for me?');
  await expect(blake.locator('#log li[data-role="user"]')).toHaveText(['Does anything wait for me?']);
  await expect(blake.locator('#log li[data-role="assistant"]')).toHaveText(['Nothing waits for you.']);
  expect(starts.filter(start => start !== '0').length).toBeGreaterThan(0);

  // A waiting call whose arguments cannot be shown cannot be approved.
  await blake.route(/\/pending$/, route => route.fulfill({
    json: {invocation_id: 'fabricated', tool: 'decide', arguments: null, history_status: 'denied'},
  }));
  await blake.reload();
  await expect(blake.locator('#pending')).toBeVisible();
  await expect(blake.locator('#approve')).toBeDisabled();
  await expect(blake.locator('#pending-text')).toContainText('cannot be shown');
});

test('an approval shows what will run before the reviewer decides', async ({agent, browser}) => {
  const alex = await assistant(browser, agent.url, 'alex');
  const submitted = await alex.evaluate(async () => (await fetch('../api/operations/submit', {
    method: 'POST', headers: {'content-type': 'application/json'},
    body: JSON.stringify({inputs: {title: 'Fabricated laptop request'}, key: crypto.randomUUID().replaceAll('-', '')}),
  })).status);
  expect(submitted).toBe(200);
  const blake = await assistant(browser, agent.url, 'blake');
  await blake.locator('#new').click();
  await ask(blake, "Approve Alex's laptop request.");
  await expect(blake.locator('#pending')).toBeVisible();
  const shown = blake.locator('#pending-arguments');
  await expect(shown.locator('dt')).toHaveText(['decision', 'id', 'revision']);
  await expect(shown.locator('dd').nth(0)).toHaveText('approved');
  await expect(shown.locator('dd').nth(1)).toHaveText(/^[a-f0-9]{32}$/);
  await expect(shown.locator('dd').nth(2)).toHaveText(/^[a-f0-9]{32}$/);
  await expect(blake.locator('#approve')).toBeEnabled();
  await blake.locator('#approve').click();
  await expect(blake.locator('#pending')).toBeHidden();
  await expect(blake.locator('#log li[data-role="assistant"]').last()).toHaveText('The decision is recorded.');
});
