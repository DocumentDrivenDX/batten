// Asks for a capability that is not in table version 1 (secrets are deliberately absent).
export default async function hook() {
  const message = {
    protocol: "batten.hook.node/1",
    type: "capability",
    id: 1000,
    capability: "secrets",
    method: "resolve",
    args: { purpose: "crm-api" },
  };
  process.stdout.write(`${JSON.stringify(message)}\n`);
  return new Promise(() => {});
}
