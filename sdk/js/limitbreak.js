// Client for a limit-break gateway. No dependencies; Node 18+ or a browser.

const FINISHED = ["completed", "failed", "cancelled"];

export class LimitBreakError extends Error {
  constructor(status, detail) {
    super(`${status}: ${typeof detail === "string" ? detail : JSON.stringify(detail)}`);
    this.name = "LimitBreakError";
    this.status = status;
    this.detail = detail;
  }
}

export class LimitBreak {
  constructor({ url = "http://127.0.0.1:8080", apiKey, timeout = 120000 } = {}) {
    this.url = url.replace(/\/+$/, "");
    this.apiKey = apiKey;
    this.timeout = timeout;
  }

  async request(method, path, body) {
    const headers = { "Content-Type": "application/json" };
    if (this.apiKey) headers["X-API-Key"] = this.apiKey;
    const response = await fetch(this.url + path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(this.timeout),
    });
    const text = await response.text();
    let data = text;
    try {
      data = JSON.parse(text);
    } catch {
      // not JSON, keep the text
    }
    if (!response.ok) throw new LimitBreakError(response.status, data?.detail ?? data);
    return data;
  }

  health() {
    return this.request("GET", "/health");
  }

  fetch(url, options = {}) {
    return this.request("POST", "/v1/fetch", { url, ...options });
  }

  extract(url, rules = {}, options = {}) {
    return this.request("POST", "/v1/extract", { url, rules, ...options });
  }

  inspect(url, options = {}) {
    return this.request("POST", "/v1/inspect", { url, ...options });
  }

  render(url, options = {}) {
    return this.request("POST", "/v1/render", { url, ...options });
  }

  batch(requests, { action = "fetch", concurrency = 8 } = {}) {
    return this.request("POST", "/v1/batch", { action, requests, concurrency });
  }

  submit(requests, { action = "fetch", webhook = null } = {}) {
    return this.request("POST", "/v1/jobs", { action, requests, webhook });
  }

  job(id, { offset = 0, limit = 50 } = {}) {
    return this.request("GET", `/v1/jobs/${encodeURIComponent(id)}?offset=${offset}&limit=${limit}`);
  }

  cancel(id) {
    return this.request("POST", `/v1/jobs/${encodeURIComponent(id)}/cancel`);
  }

  async wait(id, { every = 1000, timeout = 600000 } = {}) {
    const deadline = Date.now() + timeout;
    for (;;) {
      const job = await this.job(id);
      if (FINISHED.includes(job.status)) return job;
      if (Date.now() > deadline) throw new Error(`job ${id} is still ${job.status}`);
      await new Promise((resolve) => setTimeout(resolve, every));
    }
  }
}
