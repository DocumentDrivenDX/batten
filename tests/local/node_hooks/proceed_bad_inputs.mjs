// Proceeds with inputs that are not an object.
export default async function hook(call, context, proceed) {
  return proceed(["not", "an", "object"]);
}
