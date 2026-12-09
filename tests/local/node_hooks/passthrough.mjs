// Proceeds and returns the wrapped outcome unchanged.
export default async function hook(call, context, proceed) {
  return proceed();
}
