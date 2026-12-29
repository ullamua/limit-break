export type Options = Record<string, unknown>;

export interface Outcome {
  trace_id: string;
  status: number;
  outcome: string;
  url: string;
  cached: boolean;
  attempts: number;
  proxy: string | null;
  solver: string | null;
  blocked_by: string | null;
  ms: number;
  error: string | null;
}

export interface FetchResult extends Outcome {
  headers: Record<string, string>;
  body: string;
  body_b64: boolean;
}

export interface Job {
  id: string;
  action: string;
  status: "queued" | "running" | "cancelling" | "completed" | "failed" | "cancelled";
  total: number;
  done: number;
  failed: number;
  items?: Record<string, unknown>[];
}

export class LimitBreakError extends Error {
  status: number;
  detail: unknown;
}

export class LimitBreak {
  constructor(options?: { url?: string; apiKey?: string; timeout?: number });
  request(method: string, path: string, body?: unknown): Promise<any>;
  health(): Promise<Record<string, unknown>>;
  fetch(url: string, options?: Options): Promise<FetchResult>;
  extract(url: string, rules?: Record<string, string>, options?: Options):
    Promise<Outcome & { data: Record<string, unknown>; missing: string[] }>;
  inspect(url: string, options?: Options): Promise<Outcome & { document: Record<string, unknown> }>;
  render(url: string, options?: Options): Promise<FetchResult & { screenshot: string | null }>;
  batch(requests: Options[], options?: { action?: string; concurrency?: number }):
    Promise<{ total: number; succeeded: number; failed: number; items: unknown[] }>;
  submit(requests: Options[], options?: { action?: string; webhook?: string | null }): Promise<Job>;
  job(id: string, options?: { offset?: number; limit?: number }): Promise<Job>;
  cancel(id: string): Promise<Job>;
  wait(id: string, options?: { every?: number; timeout?: number }): Promise<Job>;
}
