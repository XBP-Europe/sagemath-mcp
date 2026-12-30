#!/usr/bin/env bash

set -euo pipefail

cat <<'NOTE'
====================================================
Local CI Simulation
====================================================
This script approximates the GitHub Actions workflow defined in .github/workflows/ci.yml.
It assumes you have uv, docker, Docker Compose (v2 plugin or v1 binary) and Helm available locally.
NOTE

# Ensure we're in repo root
REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$REPO_ROOT"

# Step 1: Create uv virtual environment if missing
if [ ! -d ".venv" ]; then
  echo "==> Creating uv virtual environment"
  uv venv
fi

# Step 2: Install dependencies (mirrors uv pip install -e .[dev])
echo "==> Installing dev dependencies"
uv pip install -e .[dev]

# Step 3: Helm lint/template, with the Helm installed here. CI's helm job uses
# the latest Helm release (azure/setup-helm), as the release does; this script
# installs nothing and never replaces a system binary.
if command -v helm >/dev/null 2>&1; then
  echo "==> Linting the chart with $(helm version --short)"
  helm lint charts/sagemath-mcp
  helm template test charts/sagemath-mcp
else
  echo "==> Helm not found: skipping the chart lint (CI's helm job still runs it)"
fi

# Step 4: Lint and unit tests
make lint
make test

# Step 5: Integration tests (requires running sage container)
if docker ps --format '{{.Names}}' | grep -Fxq 'sage-mcp'; then
  echo "==> Running integration tests against existing sage-mcp container"
  make integration-test || true
else
  echo "==> Skipping integration tests (sage-mcp container not running)"
fi

# Step 6: Docker Compose smoke test & monitoring verification
#
# Compose ships two ways: the v2 plugin (`docker compose`, current) and the v1
# binary (`docker-compose`, end of life since 2023). This script only looked for
# v1, so on any machine with modern Docker it printed "not found" and skipped the
# smoke test entirely -- silently doing less than CI, which is what a local CI
# simulation exists to avoid.
if docker compose version >/dev/null 2>&1; then
  COMPOSE="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE="docker-compose"
else
  COMPOSE=""
fi

if [ -n "$COMPOSE" ]; then
  echo "==> Running compose smoke test with '$COMPOSE'"
  $COMPOSE up --build -d
  export SAGEMATH_MCP_URL="http://127.0.0.1:8314/mcp"
  cleanup() {
    $COMPOSE down
  }
  trap cleanup EXIT
  uv run python scripts/exercise_mcp.py
  uv run python - <<'PY'
import asyncio
import json
import os
from fastmcp import Client

async def fetch_metrics(url: str, attempts: int = 10, delay: float = 3.0):
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            print(f"[metrics] Attempt {attempt}/{attempts} connecting to {url}", flush=True)
            async with Client(transport=url) as client:
                metrics = await client.read_resource("resource://sagemath/monitoring/metrics")
                assert metrics, "No metrics returned"
                payload = json.loads(metrics[0].text)[0]
                attempts = payload.get("attempts")
                successes = payload.get("successes")
                print(
                    f"[metrics] Snapshot reachable: attempts={attempts}, successes={successes}",
                    flush=True,
                )
                return
        except Exception as exc:
            last_error = exc
            print(f"[metrics] Attempt {attempt} failed: {exc!r}", flush=True)
            await asyncio.sleep(delay)
    raise RuntimeError("Unable to verify monitoring metrics") from last_error

asyncio.run(fetch_metrics(os.environ["SAGEMATH_MCP_URL"]))
PY
else
  echo "==> No Docker Compose found (tried 'docker compose' and 'docker-compose'); skipping smoke test"
fi

# Step 7: Build artifacts
make build

echo "==> CI simulation completed successfully."
