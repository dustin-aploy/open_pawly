#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "[pawly] 1/4 Validating examples/pawly.yaml..."
python3 -m pawly register --config "$ROOT/examples/pawly.yaml" --workspace "$TMP_DIR/ex_ws"

echo "[pawly] 2/4 Running agent integration example..."
(cd "$TMP_DIR" && python3 "$ROOT/examples/agent_integration.py")

echo "[pawly] 3/4 Testing fresh workspace init + register + doctor..."
python3 -m pawly init "$TMP_DIR/proj" --spec all
python3 -m pawly register --config "$TMP_DIR/proj/pawly.yaml"
python3 -m pawly doctor --workspace "$TMP_DIR/proj/.pawly"

echo "[pawly] 4/4 Running pytest suite..."
pytest -q "$ROOT/tests"
echo "[pawly] smoke test complete"
