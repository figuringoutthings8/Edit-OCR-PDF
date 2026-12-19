import { DurableObject } from 'cloudflare:workers';

interface Env {
  ASSETS: Fetcher;
  PAPERFLOW_CONTAINER: DurableObjectNamespace<PaperflowContainer>;
  PAPERFLOW_API_KEY?: string;
}

const PORT = 8000;
const INSTANCE_NAME = 'paperflow-converter-singleton';
const INACTIVITY_TIMEOUT_MS = 5 * 60 * 1000;

function sameSecret(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let mismatch = 0;
  for (let i = 0; i < a.length; i++) mismatch |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return mismatch === 0;
}

export class PaperflowContainer extends DurableObject<Env> {
  private starting?: Promise<void>;
  private monitoring?: Promise<void>;

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    if (ctx.container?.running) {
      void ctx.blockConcurrencyWhile(() => ctx.container!.setInactivityTimeout(INACTIVITY_TIMEOUT_MS));
      this.observeExit();
    }
  }

  async fetch(request: Request): Promise<Response> {
    this.starting ??= this.startAndWait().finally(() => { this.starting = undefined; });
    await this.starting;
    const url = new URL(request.url);
    url.protocol = 'http:';
    url.host = 'container';
    const forwarded = new Request(url, request);
    forwarded.headers.delete('host');
    return this.ctx.container!.getTcpPort(PORT).fetch(forwarded);
  }

  private async startAndWait(): Promise<void> {
    const container = this.ctx.container;
    if (!container) throw new Error('Container binding is not configured.');
    if (!container.running) {
      container.start({
        image: container.images.base,
        instance: 'standard-2',
        enableInternet: false,
        env: { MAX_UPLOAD_MB: '80', MAX_CONCURRENT_JOBS: '1', JOB_TIMEOUT_SECONDS: '180', OCR_LANGUAGES: 'eng+spa+fra+deu' },
      });
    }
    this.observeExit();
    await container.setInactivityTimeout(INACTIVITY_TIMEOUT_MS);
    const port = container.getTcpPort(PORT);
    for (let attempt = 0; attempt < 120; attempt++) {
      try {
        const response = await port.fetch('http://container/api/health', { signal: AbortSignal.timeout(1000) });
        await response.body?.cancel();
        if (response.ok) return;
      } catch {
        // Container image boot and native engine startup can take several seconds.
      }
      await new Promise(resolve => setTimeout(resolve, 500));
    }
    throw new Error('Paperflow conversion container did not become ready on port 8000.');
  }

  private observeExit(): void {
    if (this.monitoring || !this.ctx.container) return;
    this.monitoring = this.ctx.container.monitor()
      .then(() => console.log('Paperflow conversion container exited.'))
      .catch(error => console.error('Paperflow conversion container failed:', error))
      .finally(() => { this.monitoring = undefined; });
    this.ctx.waitUntil(this.monitoring);
  }
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    if (!url.pathname.startsWith('/api/')) return env.ASSETS.fetch(request);

    const publicReadOnly = request.method === 'GET' && ['/api/health', '/api/capabilities'].includes(url.pathname);
    if (!publicReadOnly) {
      const expected = env.PAPERFLOW_API_KEY;
      if (!expected) return Response.json({ detail: 'Cloudflare secret PAPERFLOW_API_KEY is not configured.' }, { status: 503 });
      const supplied = request.headers.get('X-API-Key') || '';
      if (!sameSecret(supplied, expected)) return Response.json({ detail: 'A valid self-hosted API key is required.' }, { status: 401 });
    }

    const id = env.PAPERFLOW_CONTAINER.idFromName(INSTANCE_NAME);
    return env.PAPERFLOW_CONTAINER.get(id).fetch(request);
  },
};
