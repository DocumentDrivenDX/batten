// Stores the caller's text, then has the operation record where it went.
export default async function hook(call, context, proceed) {
  const key = `notes/${call.inputs.id}.txt`;
  await context.storage("notes").write(key, call.inputs.text);
  const { text, ...rest } = call.inputs;
  return proceed({ ...rest, stored_at: key });
}
