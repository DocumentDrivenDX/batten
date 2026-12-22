export default async function hook(call, context, proceed) {
  await proceed();
  throw new Error("fabricated read failure");
}
