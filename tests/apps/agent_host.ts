import {spawn, type ChildProcess} from 'node:child_process';
import {mkdtempSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {resolve, join, dirname} from 'node:path';
import {fileURLToPath} from 'node:url';
import {createServer} from 'node:net';
import {createInterface} from 'node:readline';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..');

/** The desk with its assistant on a fabricated model (tests/apps/agent_host.py), run by the
 * development environment, which has the Tether binding. */
export class AgentHost {
  private process: ChildProcess | null = null;
  constructor(readonly url: string, private readonly port: number, private readonly workspace: string) {}
  static async create(): Promise<AgentHost> {
    const listener = createServer();
    await new Promise<void>(done => listener.listen(0, '127.0.0.1', done));
    const address = listener.address();
    if (!address || typeof address === 'string') throw new Error('missing allocated port');
    await new Promise<void>(done => listener.close(() => done()));
    const host = new AgentHost(`http://127.0.0.1:${address.port}`, address.port, mkdtempSync(join(tmpdir(), 'batten-agent-')));
    await host.start();
    return host;
  }
  async start(): Promise<void> {
    const paths = ['packages/batten-storage/src', 'packages/batten/src', 'packages/batten-tether/src', 'packages/batten-local/src', 'examples/approval-desk/src', 'tests/agent'];
    const child = spawn(join(root, '.venv/bin/python'), [join(root, 'tests/apps/agent_host.py'), join(this.workspace, 'data'), String(this.port), join(root, '.cache/approval-ui')], {
      cwd: this.workspace, stdio: ['ignore', 'pipe', 'pipe'],
      env: {PYTHONPATH: paths.map(path => join(root, path)).join(':'), PYDANTIC_AI_NO_BANNER: '1'},
    });
    this.process = child;
    await new Promise<void>((done, reject) => {
      const logs: string[] = [];
      const lines = createInterface({input: child.stdout!});
      const timer = setTimeout(() => {child.kill('SIGKILL'); reject(new Error(`agent host readiness timeout: ${logs.join('\n')}`));}, 90_000);
      child.stderr!.on('data', chunk => logs.push(String(chunk)));
      child.once('exit', () => {clearTimeout(timer); reject(new Error(logs.join('\n')));});
      lines.on('line', line => {
        logs.push(line);
        if (line.startsWith('{') && JSON.parse(line).ready) {clearTimeout(timer); lines.close(); done();}
      });
    });
  }
  async stop(): Promise<void> {
    const child = this.process;
    if (!child || child.exitCode !== null || child.signalCode !== null) return;
    await new Promise<void>(done => {
      const timer = setTimeout(() => {child.kill('SIGKILL'); done();}, 45_000);
      child.once('exit', () => {clearTimeout(timer); done();});
      child.kill('SIGINT');
    });
    this.process = null;
  }
}
