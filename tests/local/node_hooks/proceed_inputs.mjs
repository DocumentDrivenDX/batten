// Proceeds with inputs it worked out in place of the caller's.
export default async function hook(call, context, proceed) {
  return proceed({ ...call.inputs, stored_at: "objects/v2" });
}
