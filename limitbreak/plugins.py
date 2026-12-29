"""Extension points.

A plugin is a module with a register(registry) function. List modules in
LIMITBREAK_PLUGINS, or publish them under the "limitbreak.plugins" entry point.

    fetchers    another way to load a page, chosen with force_solver
    adapters    turn a content type into a document
    captcha     another paid solving provider
    listeners   called with every finished request (metadata only)
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from importlib.metadata import entry_points

from .config import settings, split_list

log = logging.getLogger("limitbreak.plugins")


@dataclass
class Page:
    """What a fetcher returns."""

    status: int
    headers: dict[str, str]
    body: bytes
    url: str
    cookies: list[dict] = field(default_factory=list)
    extras: dict = field(default_factory=dict)
    name: str = ""


@dataclass
class Fetcher:
    name: str
    fetch: Callable[..., Awaitable[Page]]
    available: Callable[[], bool]
    # Proxy URL schemes it can route through. It is skipped when it cannot honour a proxy.
    proxy_schemes: tuple[str, ...] = ()
    methods: tuple[str, ...] = ("GET",)
    unavailable_reason: str = "not configured"
    fallback: bool = True  # may be tried when a plain request meets a challenge page
    needs_person: bool = False  # interrupts someone, so it is tried last


class Registry:
    def __init__(self) -> None:
        self.fetchers: dict[str, Fetcher] = {}
        self.adapters: list[tuple[Callable, Callable]] = []
        self.captcha: dict[str, tuple[tuple[str, ...], Callable]] = {}
        self.listeners: list[Callable[[dict], None]] = []
        self.loaded: list[str] = []
        self._loaded = False

    def add_fetcher(self, fetcher: Fetcher) -> None:
        self.fetchers[fetcher.name] = fetcher

    def add_adapter(self, matches: Callable[[str, str, bytes], bool], build: Callable) -> None:
        """matches(content_type, url, body) picks build(body, content_type, url) -> dict."""
        self.adapters.insert(0, (matches, build))

    def add_captcha_provider(self, name: str, kinds: tuple[str, ...], solve: Callable) -> None:
        self.captcha[name] = (kinds, solve)

    def add_listener(self, listener: Callable[[dict], None]) -> None:
        self.listeners.append(listener)

    def notify(self, summary: dict) -> None:
        for listener in self.listeners:
            try:
                listener(summary)
            except Exception as error:
                log.warning("plugin listener failed: %s", error)

    def load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        found = [(name, lambda n=name: importlib.import_module(n))
                 for name in split_list(settings.plugins)]
        found += [(point.name, point.load) for point in entry_points(group="limitbreak.plugins")]
        for name, loader in found:
            try:
                module = loader()
                getattr(module, "register", module)(self)
                self.loaded.append(name)
            except Exception as error:
                log.error("plugin %s failed to load: %s", name, error)


registry = Registry()
