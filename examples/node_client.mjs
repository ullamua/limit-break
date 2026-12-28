// Start the gateway, then: node examples/node_client.mjs  (Node 18+)

const GATEWAY = process.env.LIMITBREAK_URL || "http://127.0.0.1:8080";
const API_KEY = process.env.LIMITBREAK_API_KEY || "";
const auth = API_KEY ? { "X-API-Key": API_KEY } : {};

async function post(path, payload) {
  const response = await fetch(GATEWAY + path, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...auth },
    body: JSON.stringify(payload),
  });
  return response.json();
}

const page = await post("/v1/fetch", { url: "https://example.com", use_proxy: false });
console.log("status:", page.status);

const data = await post("/v1/extract", {
  url: "https://example.com",
  use_proxy: false,
  rules: { title: "css:title", text: "css:p" },
});
console.log("extracted:", data.data);

const raw = await fetch(`${GATEWAY}/proxy/https://example.com?lb_use_proxy=0`, { headers: auth });
console.log("pass-through status:", raw.status);
