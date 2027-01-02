import { Container, getContainer } from "@cloudflare/containers";

interface Env {
  HOST: DurableObjectNamespace<HostContainer>;
  ENABLE_INTERNET?: string;
  SLEEP_AFTER?: string;
  BATTEN_APP_ORIGIN: string;
  BATTEN_DATABASE_URL: string;
  BATTEN_HOST_MATERIAL: string;
  PROOF_INVITES: string;
}

export class HostContainer extends Container<Env> {
  defaultPort = 8080;
  sleepAfter = "5m";
  enableInternet = true;
  envVars: Record<string, string> = {};

  constructor(ctx: DurableObjectState<{}>, env: Env) {
    super(ctx, env);
    this.sleepAfter = env.SLEEP_AFTER || "5m";
    this.enableInternet = (env.ENABLE_INTERNET ?? "true") !== "false";
    this.envVars = {
      BATTEN_DATABASE_URL: env.BATTEN_DATABASE_URL,
      BATTEN_APP_ORIGIN: env.BATTEN_APP_ORIGIN,
      BATTEN_HOST_MATERIAL: env.BATTEN_HOST_MATERIAL,
      PROOF_INVITES: env.PROOF_INVITES,
    };
  }

  override async fetch(request: Request): Promise<Response> {
    await this.startAndWaitForPorts({
      ports: 8080,
      cancellationOptions: { portReadyTimeoutMS: 120_000 },
    });
    return this.containerFetch(request, 8080);
  }
}

export default {
  fetch(request: Request, env: Env): Promise<Response> {
    return getContainer(env.HOST, "host").fetch(request);
  },
};
