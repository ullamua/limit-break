# Plugins

A plugin is a module with a `register(registry)` function. List modules in
`LIMITBREAK_PLUGINS=my_plugin,other`, or publish them under the `limitbreak.plugins` entry point.

| Call | Adds |
|---|---|
| `registry.add_fetcher(Fetcher(...))` | another way to load a page, chosen with `force_solver` |
| `registry.add_adapter(matches, build)` | a reader for a content type |
| `registry.add_captcha_provider(name, kinds, solve)` | another paid solving service |
| `registry.add_listener(function)` | a call with metadata after every request |

```python
def matches(content_type, url, body):
    return content_type.startswith("application/x-ndjson")


def build(body, content_type, url):
    lines = body.decode().splitlines()
    return {"kind": "ndjson", "metadata": {}, "content": {"rows": lines}, "warnings": []}


def register(registry):
    registry.add_adapter(matches, build)
```

Plugins run inside the gateway with full access. Install only ones you have read.
