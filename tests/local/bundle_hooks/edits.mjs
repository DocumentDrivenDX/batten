export default async function hook(call, context, proceed) {
  if (call.inputs.forward === "all") return proceed();
  const edits = JSON.parse(call.inputs.edits);
  return proceed({ count: String(edits.length) });
}
