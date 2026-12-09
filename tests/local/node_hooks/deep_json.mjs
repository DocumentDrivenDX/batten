// Runs proceed, then writes a line of deeply nested JSON, well under the message bound.
export default async function hook(call, context, proceed) {
  await proceed();
  const depth = 100000;
  process.stdout.write(
    `{"protocol":"batten.hook.node/1","type":"done","outcome":${"[".repeat(depth)}${"]".repeat(depth)}}\n`,
  );
  await new Promise(() => {});
}
