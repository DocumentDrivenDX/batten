// Collects the refusal codes from capabilities this context does not have bound.
async function code(action) {
  try {
    await action();
    return "allowed";
  } catch (error) {
    return error.code;
  }
}

export default async function hook(call, context) {
  return {
    status: "succeeded",
    result: {
      storage: await code(() => context.storage("attachments").write("a.txt", "x")),
      egress: await code(() => context.egress().connection("crm").request("GET", "/")),
      jobs: await code(() => context.jobs().job("import").runs()),
      badArguments: await code(() => context.storage("attachments").list()),
    },
  };
}
