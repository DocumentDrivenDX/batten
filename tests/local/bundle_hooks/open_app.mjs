export default async function hook(call, context) {
  let found;
  try {
    found = await context.storage("definitions").read(`apps/${call.inputs.app}.json`);
  } catch (error) {
    if (error.code === "not_found") {
      return { status: "invalid", code: "unknown_app" };
    }
    throw error;
  }
  return { status: "succeeded", result: { definition: JSON.parse(found.data.toString("utf8")) } };
}
