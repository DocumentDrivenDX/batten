// Sends one message larger than the host's bound.
export default async function hook(call, context) {
  await context.storage("attachments").write("big.bin", "y".repeat(200000));
  return { status: "succeeded", result: {} };
}
