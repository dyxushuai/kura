#!/bin/sh
set -eu

REPO="dyxushuai/kura"
VERSION=""
PREFIX="${HOME}/.local/bin"
DRY_RUN=0
DO_SETUP=0
NO_SERVICE=0
ROOT="${HOME}/wiki"
PORT="7331"
TMP=""

usage() {
    cat <<'EOF'
Install prebuilt kura binary for Linux x86_64.
Usage: install.sh [--version vX.Y.Z] [--prefix DIR] [--setup] [--root DIR] [--port PORT] [--no-service] [--dry-run] [--help]
  --version vX.Y.Z  Release tag to install (default: latest GitHub release)
  --prefix DIR      Destination directory (default: ~/.local/bin)
  --setup           Initialize workspace, start systemd --user service, and print MCP snippets
  --root DIR        Workspace directory for --setup (default: ~/wiki)
  --port PORT       Loopback port for --setup (default: 7331)
  --no-service      With --setup, skip systemd --user service creation
  --dry-run         Print resolved URLs and actions without changing disk
  --help, -h        Show this help message
EOF
}

cleanup() {
    [ -n "${TMP}" ] && [ -d "${TMP}" ] && rm -rf "${TMP}" || true
}

print_source_guidance() {
    cat >&2 <<EOF
Prebuilt binaries are published only for Linux x86_64.
To build from source with Blood 0.0.28:
  git clone https://github.com/${REPO}.git && cd kura
  export PATH="\$HOME/.blood/bin:\$PATH"
  blood pkg fetch
  blood build kura_cli.main --release --opt 3 --lto thin -o ./kura
  install -m 0755 ./kura "${PREFIX}/kura"
EOF
}

validate_version() {
    case "$1" in
        v[0-9]*) ;;
        *) echo "error: version must match v<version> (got '$1')" >&2; exit 1 ;;
    esac
    case "$1" in
        *[!0-9A-Za-z._-]*) echo "error: invalid characters in version '$1'" >&2; exit 1 ;;
    esac
}

expand_home() {
    case "$1" in
        "~") printf '%s\n' "${HOME}" ;;
        "~/"*) printf '%s/%s\n' "${HOME}" "${1#~/}" ;;
        *) printf '%s\n' "$1" ;;
    esac
}

validate_setup_args() {
    case "${PORT}" in
        ""|*[!0-9]*) echo "error: --port must be a number in 1..65535 (got '${PORT}')" >&2; exit 1 ;;
    esac
    if [ "${PORT}" -lt 1 ] || [ "${PORT}" -gt 65535 ]; then
        echo "error: --port must be in 1..65535 (got '${PORT}')" >&2
        exit 1
    fi
    ROOT="$(expand_home "${ROOT}")"
    PREFIX="$(expand_home "${PREFIX}")"
    case "${ROOT}" in
        /*) ;;
        *) echo "error: --root must be an absolute path or start with ~/ (got '${ROOT}')" >&2; exit 1 ;;
    esac
    case "${ROOT}" in
        *%*|*\$*|*'"'*|*'\\'*|*[[:space:]]*|*'
'*) echo "error: --root contains unsafe systemd or whitespace characters" >&2; exit 1 ;;
    esac
    case "${PREFIX}" in
        *%*|*\$*|*'"'*|*'\\'*|*[[:space:]]*|*'
'*) echo "error: --prefix contains unsafe systemd or whitespace characters" >&2; exit 1 ;;
    esac
}

fetch_latest_version() {
    api_url="https://api.github.com/repos/${REPO}/releases/latest"
    json="$(curl -fsSL -H "Accept: application/vnd.github+json" "${api_url}")"
    ver="$(printf '%s\n' "${json}" | sed -n 's/.*"tag_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)"
    if [ -z "${ver}" ]; then
        echo "error: failed to resolve latest release from ${api_url}; pass --version vX.Y.Z" >&2
        exit 1
    fi
    printf '%s\n' "${ver}"
}

print_agent_snippets() {
    mcp_url="http://127.0.0.1:${PORT}/mcp"
    printf '\nMCP endpoint: %s\n' "${mcp_url}"
    command -v claude >/dev/null 2>&1 && printf 'Claude Code:  claude mcp add --transport http --scope user wiki %s\n' "${mcp_url}"
    command -v codex >/dev/null 2>&1 && printf 'Codex CLI:    add [mcp_servers.wiki] url = "%s" to ~/.codex/config.toml\n' "${mcp_url}"
    [ -d "${HOME}/.cursor" ] && printf 'Cursor:       add {"mcpServers":{"wiki":{"url":"%s"}}} to ~/.cursor/mcp.json\n' "${mcp_url}"
    command -v agy >/dev/null 2>&1 && printf 'Antigravity:  configure Streamable HTTP MCP server wiki at %s\n' "${mcp_url}"
    command -v pi >/dev/null 2>&1 && printf 'Pi:           configure Streamable HTTP MCP server wiki at %s\n' "${mcp_url}"
    command -v opencode >/dev/null 2>&1 && printf 'OpenCode:     configure Streamable HTTP MCP server wiki at %s\n' "${mcp_url}"
    command -v droid >/dev/null 2>&1 && printf 'Droid:        configure Streamable HTTP MCP server wiki at %s\n' "${mcp_url}"
    command -v goose >/dev/null 2>&1 && printf 'Goose:        configure Streamable HTTP MCP server wiki at %s\n' "${mcp_url}"
    printf 'Full guide:   https://dyxushuai.github.io/kura/install.md\n'
}

run_setup() {
    kura_bin="${PREFIX}/kura"
    "${kura_bin}" init --root "${ROOT}" --title "Knowledge Base"
    unit_dir="${HOME}/.config/systemd/user"
    unit_file="${unit_dir}/kura-serve.service"
    if [ "${NO_SERVICE}" -eq 1 ] || ! command -v systemctl >/dev/null 2>&1; then
        printf 'Start daemon manually:\n  %s serve --root %s --host 127.0.0.1 --port %s --soul-sync\n' \
            "${kura_bin}" "${ROOT}" "${PORT}"
        print_agent_snippets
        return 0
    fi
    if [ -f "${unit_file}" ]; then
        printf 'Keeping existing %s\n' "${unit_file}"
        if grep -qE -- '--maintain-interval|--maintain-stale-days|--maintain-inbox-days|--no-maintain-optimize|--run-on-start' "${unit_file}"; then
            printf 'Migrating legacy scheduler flags in %s\n' "${unit_file}"
            tmp_unit="${unit_file}.new.$$"
            sed -E \
                -e '/^ExecStart=/s/[[:space:]]+--maintain-interval[[:space:]]+[^[:space:]]+//g' \
                -e '/^ExecStart=/s/[[:space:]]+--maintain-stale-days[[:space:]]+[^[:space:]]+//g' \
                -e '/^ExecStart=/s/[[:space:]]+--maintain-inbox-days[[:space:]]+[^[:space:]]+//g' \
                -e '/^ExecStart=/s/[[:space:]]+--no-maintain-optimize//g' \
                -e '/^ExecStart=/s/[[:space:]]+--run-on-start//g' \
                "${unit_file}" > "${tmp_unit}"
            mv -f "${tmp_unit}" "${unit_file}"
            systemctl --user daemon-reload
        fi
        systemctl --user is-active --quiet kura-serve.service && systemctl --user restart kura-serve.service || systemctl --user start kura-serve.service
    else
        mkdir -p "${unit_dir}"
        cat > "${unit_file}" <<EOF
[Unit]
Description=Kura local HTTP/MCP server
After=network.target

[Service]
Type=simple
WorkingDirectory=${ROOT}
ExecStart=${kura_bin} serve --root ${ROOT} --host 127.0.0.1 --port ${PORT} --soul-sync
Restart=on-failure
RestartSec=2

[Install]
WantedBy=default.target
EOF
        systemctl --user daemon-reload
        systemctl --user enable --now kura-serve.service
    fi
    if command -v curl >/dev/null 2>&1; then
        healthy=0
        i=0
        while [ "${i}" -lt 20 ]; do
            if curl -fsS "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
                healthy=1
                break
            fi
            sleep 0.25
            i=$((i + 1))
        done
        if [ "${healthy}" -eq 1 ]; then
            printf 'Health OK: http://127.0.0.1:%s/health\n' "${PORT}"
        else
            printf 'error: /health did not become ready at http://127.0.0.1:%s/health\n' "${PORT}" >&2
            exit 1
        fi
    fi
    print_agent_snippets
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --version)
            [ "$#" -ge 2 ] || { echo "error: --version requires a value" >&2; exit 1; }
            VERSION="$2"; shift 2 ;;
        --version=*) VERSION="${1#--version=}"; shift ;;
        --prefix)
            [ "$#" -ge 2 ] || { echo "error: --prefix requires a value" >&2; exit 1; }
            PREFIX="$2"; shift 2 ;;
        --prefix=*) PREFIX="${1#--prefix=}"; shift ;;
        --root)
            [ "$#" -ge 2 ] || { echo "error: --root requires a value" >&2; exit 1; }
            ROOT="$2"; shift 2 ;;
        --root=*) ROOT="${1#--root=}"; shift ;;
        --port)
            [ "$#" -ge 2 ] || { echo "error: --port requires a value" >&2; exit 1; }
            PORT="$2"; shift 2 ;;
        --port=*) PORT="${1#--port=}"; shift ;;
        --setup) DO_SETUP=1; shift ;;
        --no-service) NO_SERVICE=1; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        --help|-h) usage; exit 0 ;;
        *) echo "error: unknown option '$1'" >&2; usage >&2; exit 1 ;;
    esac
done

OS="$(uname -s)"
ARCH="$(uname -m)"
if [ "${OS}" != "Linux" ] || [ "${ARCH}" != "x86_64" ]; then
    echo "error: unsupported platform: ${OS} ${ARCH}" >&2
    print_source_guidance
    exit 1
fi

if [ "${DO_SETUP}" -eq 1 ]; then
    validate_setup_args
fi

[ -n "${VERSION}" ] || VERSION="$(fetch_latest_version)"
validate_version "${VERSION}"

TARBALL="kura-${VERSION}-linux-x86_64.tar.gz"
BASE_URL="https://github.com/${REPO}/releases/download/${VERSION}"
TARBALL_URL="${BASE_URL}/${TARBALL}"
SUMS_URL="${BASE_URL}/SHA256SUMS.txt"

if [ "${DRY_RUN}" -eq 1 ]; then
    printf 'version: %s\nplatform: %s %s\narchive: %s\nchecksums: %s\ndestination: %s/kura\n' \
        "${VERSION}" "${OS}" "${ARCH}" "${TARBALL_URL}" "${SUMS_URL}" "${PREFIX}"
    if [ "${DO_SETUP}" -eq 1 ]; then
        printf 'setup: yes\nroot: %s\nport: %s\nservice: %s\n' \
            "${ROOT}" "${PORT}" "$(if [ "${NO_SERVICE}" -eq 1 ]; then echo skipped; else echo "${HOME}/.config/systemd/user/kura-serve.service"; fi)"
    fi
    exit 0
fi

TMP="$(mktemp -d)"
trap cleanup EXIT HUP INT TERM

curl -fsSL "${TARBALL_URL}" -o "${TMP}/${TARBALL}"
curl -fsSL "${SUMS_URL}" -o "${TMP}/SHA256SUMS.txt"

SUM_LINE="$(awk -v f="${TARBALL}" '$2 == f || $2 == "*"f { print; exit }' "${TMP}/SHA256SUMS.txt")"
if [ -z "${SUM_LINE}" ]; then
    echo "error: checksum entry for ${TARBALL} missing from SHA256SUMS.txt" >&2
    exit 1
fi
(cd "${TMP}" && printf '%s\n' "${SUM_LINE}" | sha256sum -c -)

tar -xzf "${TMP}/${TARBALL}" -C "${TMP}"
[ -f "${TMP}/kura" ] || { echo "error: archive missing expected binary 'kura'" >&2; exit 1; }

mkdir -p "${PREFIX}"
install -m 0755 "${TMP}/kura" "${PREFIX}/kura.new"
mv -f "${PREFIX}/kura.new" "${PREFIX}/kura"
"${PREFIX}/kura" --version

if [ "${DO_SETUP}" -eq 1 ]; then
    run_setup
fi
