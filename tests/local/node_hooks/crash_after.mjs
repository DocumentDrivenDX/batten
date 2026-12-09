// Fails after proceed has run.
export default async function hook(call, context, proceed) {
  await proceed();
  throw new Error("failed after proceed");
}
