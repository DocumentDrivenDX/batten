// Calls proceed a second time, which the host refuses.
export default async function hook(call, context, proceed) {
  await proceed();
  return proceed();
}
