// Takes a batch of edits sent as one JSON string; the worker gets only a summary.
// `forward: "all"` passes the caller's inputs on unchanged.
export default async function hook(call, context, proceed) {
  if (call.inputs.forward === "all") return proceed();
  const edits = JSON.parse(call.inputs.edits);
  return proceed({ count: String(edits.length) });
}
