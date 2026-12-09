// Uses storage, egress and jobs through the context, then proceeds once.
export default async function hook(call, context, proceed) {
  const files = context.storage("attachments");
  await files.write("note.txt", `hello ${call.actor}`);
  const read = await files.read("note.txt");
  const listed = await files.list({ limit: 10 });
  const info = await files.stat("note.txt");
  const removed = await files.delete("note.txt");
  const crm = await context.egress().connection("crm").request("GET", "/people", {
    query: { q: "ada" },
  });
  let refused = null;
  try {
    await context.egress().connection("unbound").request("GET", "/");
  } catch (error) {
    refused = error.code;
  }
  const run = await context.jobs().job("import").start({ day: 1 }, { run_key: "day-1" });
  const status = await run.status();
  const history = await context.jobs().job("import").runs(5);
  const cancelled = await run.cancel();
  const inner = await proceed();
  return {
    status: "succeeded",
    invocation: inner.invocation,
    result: {
      ...inner.result,
      stored: new TextDecoder().decode(read.data),
      keys: listed.items.map((item) => item.key),
      crm: crm.json,
      refused,
      status,
      runs: history.length,
      size: info.size_bytes,
      removed: removed.outcome,
      cancelled: cancelled.state,
    },
  };
}
