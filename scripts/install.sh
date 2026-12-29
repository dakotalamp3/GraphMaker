#!/usr/bin/env bash
set -euo pipefail

# Install or update the GraphMaker Antigravity plugin on macOS / Linux.
# Usage:
#   ./scripts/install.sh          # standalone install (creates plugin's own .venv)
#   ./scripts/install.sh --dev    # dev install (uses this repo's .venv editable install)

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLUGIN_DIR="${HOME}/.gemini/config/plugins/graphmaker"
DEV_MODE=0

for arg in "$@"; do
  case "$arg" in
    --dev) DEV_MODE=1 ;;
    *) echo "Unknown argument: $arg" >&2; exit 1 ;;
  esac
done

echo "==> Installing GraphMaker plugin to ${PLUGIN_DIR}"
mkdir -p "${PLUGIN_DIR}/rules" "${PLUGIN_DIR}/assets"

cp "${REPO_ROOT}/plugin/plugin.json" "${PLUGIN_DIR}/plugin.json"
cp "${REPO_ROOT}/plugin/README.md" "${PLUGIN_DIR}/README.md"
cp "${REPO_ROOT}/plugin/rules/AGENTS.md" "${PLUGIN_DIR}/rules/AGENTS.md"
cp "${REPO_ROOT}/plugin/assets/logo.svg" "${PLUGIN_DIR}/assets/logo.svg"

if [[ "${DEV_MODE}" -eq 1 ]]; then
  PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
  if [[ ! -x "${PYTHON_BIN}" ]]; then
    echo "==> Creating dev virtualenv in ${REPO_ROOT}/.venv"
    python3 -m venv "${REPO_ROOT}/.venv"
    "${REPO_ROOT}/.venv/bin/pip" install -e "${REPO_ROOT}[dev]"
  fi
  cat > "${PLUGIN_DIR}/mcp_config.json" <<EOF
{
  "mcpServers": {
    "graphmaker": {
      "command": "${PYTHON_BIN}",
      "args": ["-m", "graphmaker.mcp_server", "--data-dir", "\${PLUGIN_DATA}"]
    }
  }
}
EOF
else
  if [[ ! -x "${PLUGIN_DIR}/.venv/bin/python" ]]; then
    echo "==> Creating isolated virtualenv in ${PLUGIN_DIR}/.venv"
    python3 -m venv "${PLUGIN_DIR}/.venv"
  fi
  echo "==> Installing graphmaker package into ${PLUGIN_DIR}/.venv"
  "${PLUGIN_DIR}/.venv/bin/pip" install --upgrade "${REPO_ROOT}"
  cat > "${PLUGIN_DIR}/mcp_config.json" <<'EOF'
{
  "mcpServers": {
    "graphmaker": {
      "command": "${PLUGIN_ROOT}/.venv/bin/python",
      "args": ["-m", "graphmaker.mcp_server", "--data-dir", "${PLUGIN_DATA}"]
    }
  }
}
EOF
fi

echo "==> Done! GraphMaker plugin installed at ${PLUGIN_DIR}"
echo "    Open Antigravity -> Plugins / Customizations -> GraphMaker to enable or toggle it."
