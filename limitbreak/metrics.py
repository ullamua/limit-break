"""Process counters in the Prometheus text format."""

from __future__ import annotations

import threading

BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60)


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.outcomes: dict[str, int] = {}
        self.cache_hits = 0
        self.bytes = 0
        self.in_flight = 0
        self.buckets = [0] * len(BUCKETS)
        self.seconds_sum = 0.0
        self.seconds_count = 0

    def observe(self, outcome: str, seconds: float, size: int, cached: bool) -> None:
        with self._lock:
            self.outcomes[outcome] = self.outcomes.get(outcome, 0) + 1
            self.bytes += size
            if cached:
                self.cache_hits += 1
                return
            self.seconds_sum += seconds
            self.seconds_count += 1
            for index, edge in enumerate(BUCKETS):
                if seconds <= edge:
                    self.buckets[index] += 1

    def render(self, proxies: dict, jobs: dict[str, int]) -> str:
        lines = ["# TYPE limitbreak_requests_total counter"]
        lines += [f'limitbreak_requests_total{{outcome="{name}"}} {count}'
                  for name, count in sorted(self.outcomes.items())]
        lines += [
            "# TYPE limitbreak_cache_hits_total counter",
            f"limitbreak_cache_hits_total {self.cache_hits}",
            "# TYPE limitbreak_response_bytes_total counter",
            f"limitbreak_response_bytes_total {self.bytes}",
            "# TYPE limitbreak_requests_in_flight gauge",
            f"limitbreak_requests_in_flight {self.in_flight}",
            "# TYPE limitbreak_request_seconds histogram",
        ]
        lines += [f'limitbreak_request_seconds_bucket{{le="{edge}"}} {count}'
                  for edge, count in zip(BUCKETS, self.buckets, strict=True)]
        lines += [
            f'limitbreak_request_seconds_bucket{{le="+Inf"}} {self.seconds_count}',
            f"limitbreak_request_seconds_sum {self.seconds_sum:.6f}",
            f"limitbreak_request_seconds_count {self.seconds_count}",
            "# TYPE limitbreak_proxies gauge",
        ]
        lines += [f'limitbreak_proxies{{state="{name}"}} {proxies[name]}'
                  for name in ("total", "healthy", "cooldown", "quarantined")]
        lines.append("# TYPE limitbreak_jobs gauge")
        lines += [f'limitbreak_jobs{{status="{name}"}} {count}'
                  for name, count in sorted(jobs.items())]
        return "\n".join(lines) + "\n"


metrics = Metrics()
