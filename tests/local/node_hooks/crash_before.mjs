// Fails before proceed.
export default async function hook() {
  throw new Error("failed before proceed");
}
