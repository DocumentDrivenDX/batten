// A read that proceeds, then fails: nothing ran, so the call is unavailable, not uncertain.
export default async function hook(call, context, proceed) {
  await proceed();
  throw new Error("fabricated read failure");
}
