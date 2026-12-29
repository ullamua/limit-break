# Benchmarks

```bash
limitbreak benchmark --levels 1,10,25,50,100 --requests 1000
```

It starts a gateway and a test page on this machine, so no other site is touched. The test page
waits 50 ms before answering, to stand in for a network.

One run on a 16 core Linux container, Python 3.13, SQLite, 1000 requests per level:

| Concurrency | Errors | Requests/s | p50 ms | p95 ms | Memory MB |
|---:|---:|---:|---:|---:|---:|
| 1 | 0 | 17.7 | 56 | 60 | 111 |
| 10 | 0 | 163 | 60 | 72 | 146 |
| 25 | 0 | 309 | 78 | 101 | 179 |
| 50 | 0 | 346 | 136 | 187 | 212 |
| 100 | 0 | 371 | 262 | 294 | 227 |

These measure the gateway's own overhead. They say nothing about how often a real site will
answer. Add `--duration 3600` to look for leaks.
