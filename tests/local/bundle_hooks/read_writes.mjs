// A read that tries to write: it returns the code its store refused with.
export default async function hook(call, context) {
  try {
    await context.storage("definitions").write(`apps/${call.inputs.app}.json`, "{}");
  } catch (error) {
    return { status: "succeeded", result: { refused: error.code } };
  }
  return { status: "succeeded", result: { refused: null } };
}
