// Reports what the process can see and do: its environment, a write, a read outside its
// directory and a child process.
import fs from "node:fs";

function attempt(action) {
  try {
    action();
    return "allowed";
  } catch (error) {
    return error.code ?? error.message;
  }
}

export default async function hook() {
  console.log("console output must not reach the protocol");
  return {
    status: "succeeded",
    result: {
      env: Object.keys(process.env),
      cwd: process.cwd(),
      write: attempt(() => fs.writeFileSync("written.txt", "x")),
      readOutside: attempt(() => fs.readFileSync("/etc/hosts")),
      child: attempt(() => process.getBuiltinModule("node:child_process").execSync("true")),
    },
  };
}
