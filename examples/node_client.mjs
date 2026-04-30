// Minimal Node.js (>= 18) example. No deps — uses the built-in fetch.
//   node examples/node_client.mjs

const GATEWAY = process.env.LIMITBREAK_URL || "http://127.0.0.1:8080";
const API_KEY = process.env.LIMITBREAK_API_KEY || "";

async function gw(path, payload) {
  const headers = { "Content-Type": "application/json" };
  if (API_KEY) headers["X-API-Key"] = API_KEY;
  const r = await fetch(GATEWAY + path, {
    method: "POST",
    headers,
    body: JSON.stringify(payload),
  });
  return await r.json();
}

const fetchUrl = (url, opts = {}) => gw("/v1/fetch", { url, ...opts });
const extract  = (url, rules, opts = {}) => gw("/v1/extract", { url, rules, ...opts });

// Plain GET
console.log(await fetchUrl("https://httpbin.org/headers", { use_proxy: false }));

// Cached repeat
const a = await fetchUrl("https://httpbin.org/uuid", { use_proxy: false, cache_ttl: 60 });
const b = await fetchUrl("https://httpbin.org/uuid", { use_proxy: false, cache_ttl: 60 });
console.log("cached?", b.cached, "same?", a.body === b.body);

// Extraction
const ex = await extract("https://example.com", {
  title: "css:h1",
  paragraph: "css:p",
}, { use_proxy: false });
console.log("extracted:", ex.data);

// Transparent proxy mode (no JSON wrapping)
const r = await fetch(
  `${GATEWAY}/proxy/https://httpbin.org/anything?foo=bar`,
  { headers: API_KEY ? { "X-API-Key": API_KEY } : {} },
);
console.log("transparent status:", r.status);
