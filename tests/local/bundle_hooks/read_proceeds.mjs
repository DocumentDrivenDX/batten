// A read that tries to run an action: it returns what `proceed` answered.
export default async function hook(call, context, proceed) {
  return proceed();
}
