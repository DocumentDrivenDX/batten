// Never finishes; the host's timeout must end it.
export default async function hook() {
  return new Promise(() => {});
}
