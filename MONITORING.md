# SageMath MCP Monitoring Guide

This server now exposes aggregated evaluation metrics so you can track success/failure rates, latency, and security violations in your operational dashboards.

## Available Metrics

Metrics are served through the `resource://sagemath/monitoring/metrics` MCP resource. The payload includes:

| Field | Description |
| --- | --- |
| `attempts` | Total evaluation attempts since the process started. |
| `successes` | Successful evaluations. |
| `failures` | Failed evaluations (including security violations). |
| `security_failures` | Attempts refused by the security policy — the caller allowlist as well as the AST rules. |
| `avg_elapsed_ms` | Average execution time (milliseconds, success only). |
| `max_elapsed_ms` | Maximum execution time observed (milliseconds). |
| `last_run_at` | UNIX timestamp of the most recent evaluation. |

The counters cover the whole tool surface: `evaluate_sage`, its streaming
variant, and every specialized helper (`calculate_expression`,
`integrate_expression`, `verify_claim`, …), which evaluate through the same
recorded path. They reset when the MCP server restarts.

The resource carries **only** these process-wide aggregates. The message,
rejected code and captured stdout of the latest failure are deliberately **not**
exposed here: the metrics are a single process-global record shared by every
client, so a per-request error field would hand one client another client's
inputs and outputs. Those details are available to operators in the server logs
instead: blocked code is logged alongside the counters by default
(`SAGEMATH_MCP_SECURITY_LOG_VIOLATIONS`, default `true`).

## Manual Inspection

### StdIO transport

If you run the server locally via stdio (`uv run sagemath-mcp`), you can query the resource with FastMCP’s client helpers:

```bash
uv run python - <<'PY'
import asyncio, json
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

async def main():
    # The client must be entered as a context manager -- outside it there is
    # no connection -- and read_resource returns a list of contents.
    async with Client(StdioTransport(command="sagemath-mcp", args=[])) as client:
        payload = await client.read_resource("resource://sagemath/monitoring/metrics")
        print(json.dumps(json.loads(payload[0].text), indent=2))

asyncio.run(main())
PY
```

### HTTP transport

When the server runs over HTTP (`uv run sagemath-mcp --transport streamable-http --port 8314`), switch the client transport:

```bash
uv run python - <<'PY'
import asyncio, json
from fastmcp import Client

async def main():
    async with Client(transport="http://127.0.0.1:8314/mcp") as client:
        payload = await client.read_resource("resource://sagemath/monitoring/metrics")
        print(json.dumps(json.loads(payload[0].text), indent=2))

asyncio.run(main())
PY
```

## Exporting to Prometheus / Grafana

For Docker Compose deployments the MCP endpoint defaults to `http://127.0.0.1:8314/mcp`. Inside
Kubernetes, use `kubectl port-forward` (see `charts/sagemath-mcp/templates/NOTES.txt`) or expose an
ingress before scraping metrics. The chart enforces non-root execution, so ensure any sidecar or job
containers mounting shared volumes tolerate UID/GID 1001 ownership.

Create a small bridge that fetches metrics and exposes a Prometheus-compatible endpoint:

Save it as `metrics_exporter.py` wherever you keep your operational scripts —
it is an example, not something this repository ships:

```python
import json
from aiohttp import web
from fastmcp import Client

TEMPLATE = """# HELP sagemath_mcp_{name} {help}
# TYPE sagemath_mcp_{name} gauge
sagemath_mcp_{name}{labels} {value}
"""

FIELDS = {
    "attempts": "Total evaluation attempts",
    "successes": "Successful evaluations",
    "failures": "Failed evaluations",
    "security_failures": "Security policy violations",
    "avg_elapsed_ms": "Average execution latency (ms)",
    "max_elapsed_ms": "Maximum execution latency (ms)",
}

async def fetch_snapshot():
    # As above: the client has to be entered, the URL is the transport, and
    # read_resource returns a list of contents whose first entry is the JSON.
    async with Client("http://127.0.0.1:8314/mcp") as client:
        contents = await client.read_resource("resource://sagemath/monitoring/metrics")
    return json.loads(contents[0].text)

async def metrics_handler(request):
    try:
        snapshot = await fetch_snapshot()
    except Exception:
        return web.Response(status=503, text="sagemath_mcp_up 0\n")
    lines = []
    for field, help_text in FIELDS.items():
        value = snapshot.get(field) or 0   # the snapshot is a dict of aggregates
        lines.append(
            TEMPLATE.format(
                name=field,
                help=help_text,
                labels="{transport=\"sagemath-mcp\"}",
                value=value,
            )
        )
    return web.Response(text="".join(lines))

app = web.Application()
app.router.add_get("/metrics", metrics_handler)

if __name__ == "__main__":
    web.run_app(app, port=9108)
```

Run the exporter (inside Docker or on the host):

```bash
uv run --with aiohttp python metrics_exporter.py
# Prometheus scrape target: http://HOST:9108/metrics
```

Add the endpoint to Prometheus, then build dashboards for `sagemath_mcp_failures`, `sagemath_mcp_security_failures`, and the latency gauges.

## Integration Testing

`tests/test_integration.py` exercises this resource against a real Sage binary. With the development container running (`make sage-container`):

```bash
make integration-test   # installs the test dependencies into Sage, then runs the suite in the container
```

All integration tests should pass, confirming that metrics update correctly under live Sage workloads.

## Suggested Alerts

* **Security violation spike**: alert on a sudden rise in `security_failures`.
  Read the messages before assuming an attack. Caller code is deny-by-default, so
  this counter also rises when ordinary mathematics is refused — most often
  `'<name>' is not a name this server offers` after a SageMath upgrade left the
  committed allowlist behind, which the integration test and the weekly drift job
  are there to catch first. A refusal naming `os`, `eval`, `attrgetter` or a CAS
  interface is the other kind.
* **Failure rate**: track `(failures - security_failures)` to catch Sage worker issues.
* **Latency**: alert if `max_elapsed_ms` exceeds expected thresholds.

With metrics surfaced, you can correlate spikes with MCP client requests, review blocked code, and maintain a healthy Sage deployment.

Progress notifications are best-effort. If a receiver stops accepting them,
the server bounds the delivery wait and returns the completed result; captured
stdout remains subject to the configured output limit and a 2 MiB
JSON-encoded worker capture limit. Streaming delivers at most 1,000 stdout
events per evaluation. A worker response exceeding 6 MiB returns an error and
is counted as a failure.
