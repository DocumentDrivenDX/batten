// Runs proceed, then calls storage: a host bug in the capability must follow the same rules.
export default async function hook(call, context, proceed) {
  await proceed();
  await context.storage("attachments").write("late.txt", Buffer.from("x"));
  return { status: "succeeded", result: {} };
}
