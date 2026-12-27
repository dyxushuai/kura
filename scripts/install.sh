#!/bin/sh
set -eu

REPO="dyxushuai/kura"
VERSION=""
PREFIX="${HOME}/.local/bin"
DRY_RUN=0
TMP=""

usage() {
    cat <<'EOF'
Install prebuilt kura binary for Linux x86_64.
Usage: install.sh [--version vX.Y.Z] [--prefix DIR] [--dry-run] [--help]
  --version vX.Y.Z  Release tag to install (default: latest GitHub release)
  --prefix DIR      Destination directory (default: ~/.local/bin)
  --dry-run         Print resolved URLs and target path without changing disk
  --help, -h        Show this help message
EOF
}

cleanup() {
    [ -n "${TMP}" ] && [ -d "${TMP}" ] && rm -rf "${TMP}" || true
}

print_source_guidance() {
    cat >&2 <<EOF
Prebuilt binaries are published only for Linux x86_64.
To build from source with Blood 0.0.25:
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

[ -n "${VERSION}" ] || VERSION="$(fetch_latest_version)"
validate_version "${VERSION}"

TARBALL="kura-${VERSION}-linux-x86_64.tar.gz"
BASE_URL="https://github.com/${REPO}/releases/download/${VERSION}"
TARBALL_URL="${BASE_URL}/${TARBALL}"
SUMS_URL="${BASE_URL}/SHA256SUMS.txt"

if [ "${DRY_RUN}" -eq 1 ]; then
    printf 'version: %s\nplatform: %s %s\narchive: %s\nchecksums: %s\ndestination: %s/kura\n' \
        "${VERSION}" "${OS}" "${ARCH}" "${TARBALL_URL}" "${SUMS_URL}" "${PREFIX}"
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
install -m 0755 "${TMP}/kura" "${PREFIX}/kura"
"${PREFIX}/kura" --version
