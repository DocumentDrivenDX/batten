// Runner for protocol batten.hook.node/1 (SD-007 §4).
//
// The host writes this file and the admitted module (hook.mjs) into a fresh directory and
// starts Node on this file with the permission model on. Messages are one JSON object per
// line: stdin carries start, result and proceeded; stdout carries capability, proceed and
// done. Everything else the module prints goes to stderr, which the host keeps only as a
// bounded excerpt. The module runs in this process, so this runner is not a boundary
// against it: the host checks every message.

import { Console } from "node:console";
import { createInterface } from "node:readline";

const PROTOCOL = "batten.hook.node/1";
const stdout = process.stdout;

// console.* writes to stderr, on the global object itself so every reference sees it.
const quiet = new Console({ stdout: process.stderr, stderr: process.stderr });
for (const name of Object.keys(console)) {
  if (typeof console[name] === "function" && typeof quiet[name] === "function") {
    console[name] = quiet[name].bind(quiet);
  }
}

function send(message) {
  const line = `${JSON.stringify({ protocol: PROTOCOL, ...message })}\n`;
  return new Promise((resolve, reject) => {
    stdout.write(line, (error) => (error ? reject(error) : resolve()));
  });
}

/** A refusal from a capability; `code` is what a Python hook would catch. */
class CapabilityError extends Error {
  constructor(code) {
    super(code);
    this.name = "CapabilityError";
    this.code = code;
  }
}

const pending = new Map();
const proceeding = [];
let nextId = 0;
let begin;
const started = new Promise((resolve) => {
  begin = resolve;
});

async function ask(capability, method, args) {
  nextId += 1;
  const id = nextId;
  const reply = new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject });
  });
  await send({ type: "capability", id, capability, method, args });
  return reply;
}

function settle(message) {
  const waiting = pending.get(message.id);
  if (waiting === undefined) {
    throw new Error("result for an unknown request");
  }
  pending.delete(message.id);
  if (message.ok === true) {
    waiting.resolve(message.value);
  } else {
    waiting.reject(new CapabilityError(message.error));
  }
}

function receive(line) {
  const message = JSON.parse(line);
  if (message.protocol !== PROTOCOL) {
    throw new Error("unexpected protocol");
  }
  if (message.type === "start") {
    begin(message.call);
  } else if (message.type === "result") {
    settle(message);
  } else if (message.type === "proceeded" && proceeding.length > 0) {
    proceeding.shift()(message.outcome);
  } else {
    throw new Error(`unexpected message ${message.type}`);
  }
}

const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
lines.on("line", receive);
lines.on("close", () => process.exit(1));

const base64 = (data) => Buffer.from(data).toString("base64");

function storage(resource) {
  const use = (method, args) => ask("storage", method, { resource, ...args });
  return Object.freeze({
    write: (key, data, options = {}) => use("write", { key, data: base64(data), ...options }),
    read: async (key, options = {}) => {
      const found = await use("read", { key, ...options });
      return { ...found, data: Buffer.from(found.data, "base64") };
    },
    stat: (key, options = {}) => use("stat", { key, ...options }),
    list: (options = {}) => use("list", { ...options }),
    delete: (key, options = {}) => use("delete", { key, ...options }),
  });
}

function run(job, runId) {
  const use = (method) => ask("jobs", method, { job, run_id: runId });
  return Object.freeze({
    job,
    run_id: runId,
    status: () => use("status"),
    cancel: () => use("cancel"),
    record: () => use("record"),
  });
}

function job(id) {
  return Object.freeze({
    start: async (inputs, options = {}) => {
      const handle = await ask("jobs", "start", { job: id, inputs, ...options });
      return run(handle.job, handle.run_id);
    },
    runs: (limit = 20) => ask("jobs", "runs", { job: id, limit }),
  });
}

const context = Object.freeze({
  egress: () =>
    Object.freeze({
      connection: (id) =>
        Object.freeze({
          request: (method, path, options = {}) =>
            ask("egress", "request", { connection: id, method, path, ...options }),
        }),
    }),
  storage,
  jobs: () => Object.freeze({ job }),
});

// proceed() runs the operation with the caller's inputs; proceed(inputs) with inputs the
// hook worked out (the host checks them as it checks a caller's).
function proceed(inputs) {
  const outcome = new Promise((resolve) => {
    proceeding.push(resolve);
  });
  const message = inputs === undefined ? { type: "proceed" } : { type: "proceed", inputs };
  return send(message).then(() => outcome);
}

const loaded = await import(new URL("./hook.mjs", import.meta.url).href);
if (typeof loaded.default !== "function") {
  throw new TypeError("the hook module must export a default async function");
}
const outcome = await loaded.default(await started, context, proceed);
await send({ type: "done", outcome });
process.exit(0);
