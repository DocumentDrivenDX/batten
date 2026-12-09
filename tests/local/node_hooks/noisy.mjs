// Writes more to stderr than the host keeps, then succeeds.
export default async function hook() {
  process.stderr.write("x".repeat(100000));
  return { status: "succeeded", result: { ok: true } };
}
