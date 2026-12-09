// Many concurrent capability calls, each with a large request and a large reply.
export default async function hook(call, context) {
  const data = Buffer.alloc(40000, 97);
  const sizes = await Promise.all(
    Array.from({ length: 24 }, async (_, index) => {
      const storage = context.storage("attachments");
      await storage.write(`big-${index}.bin`, data);
      return (await storage.read(`big-${index}.bin`)).data.length;
    }),
  );
  return { status: "succeeded", result: { sizes } };
}
