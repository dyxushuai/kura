#!/usr/bin/env bash
set -euo pipefail

ROOT="${KURA_ROOT:-${WIKI_ROOT:-}}"
BIN="${HOME}/.local/bin/kura"
NAME=""
ON_CALENDAR="*-*-* 04:00:00"
DELAY="10m"
STALE_DAYS="90"
INBOX_WARN_DAYS="7"
UNINSTALL=0
UNIT_DST="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

usage() {
  cat <<EOF
Usage: $(basename "$0") --root DIR [options]

Options:
  --root DIR            Wiki root directory (or set KURA_ROOT / WIKI_ROOT)
  --name SLUG           Optional instance slug [a-z0-9-] (unit: kura-maintain-<slug>)
  --bin PATH            Path to kura binary (default: \$HOME/.local/bin/kura)
  --on-calendar SPEC    systemd OnCalendar expression (default: *-*-* 04:00:00)
  --delay SPEC          systemd RandomizedDelaySec (default: 10m)
  --stale-days N        Stale active entity threshold (default: 90)
  --inbox-warn-days N   Inbox backlog warning threshold (default: 7)
  --uninstall           Disable and remove matching timer/service units
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --root) ROOT="$2"; shift 2 ;;
    --name) NAME="$2"; shift 2 ;;
    --bin) BIN="$2"; shift 2 ;;
    --on-calendar) ON_CALENDAR="$2"; shift 2 ;;
    --delay) DELAY="$2"; shift 2 ;;
    --stale-days) STALE_DAYS="$2"; shift 2 ;;
    --inbox-warn-days) INBOX_WARN_DAYS="$2"; shift 2 ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

UNIT_BASE="kura-maintain"
if [[ -n "$NAME" ]]; then
  UNIT_BASE="kura-maintain-${NAME}"
fi

if [[ "$UNINSTALL" -eq 1 ]]; then
  systemctl --user disable --now "${UNIT_BASE}.timer" 2>/dev/null || true
  rm -f "${UNIT_DST}/${UNIT_BASE}.service" "${UNIT_DST}/${UNIT_BASE}.timer"
  systemctl --user daemon-reload
  echo "OK: removed ${UNIT_BASE}"
  exit 0
fi

if [[ -z "$ROOT" ]]; then
  echo "ERROR: --root DIR is required (or set KURA_ROOT / WIKI_ROOT)" >&2
  usage >&2
  exit 2
fi
if [[ ! -d "$ROOT" ]]; then
  echo "ERROR: wiki root directory does not exist: $ROOT" >&2
  exit 1
fi
if [[ ! -x "$BIN" ]]; then
  echo "ERROR: kura binary not executable: $BIN" >&2
  exit 1
fi

ABS_ROOT="$(cd "$ROOT" && pwd -P)"
mkdir -p "$UNIT_DST"

RENDER_ARGS=(
  timer render
  --root "$ABS_ROOT"
  --bin "$BIN"
  --on-calendar "$ON_CALENDAR"
  --delay "$DELAY"
  --stale-days "$STALE_DAYS"
  --inbox-warn-days "$INBOX_WARN_DAYS"
  --out-dir "$UNIT_DST"
)
if [[ -n "$NAME" ]]; then
  RENDER_ARGS+=(--name "$NAME")
fi

"$BIN" "${RENDER_ARGS[@]}"
systemd-analyze --user verify "${UNIT_DST}/${UNIT_BASE}.service" "${UNIT_DST}/${UNIT_BASE}.timer"
systemctl --user daemon-reload
systemctl --user enable --now "${UNIT_BASE}.timer"
echo "OK: installed and enabled ${UNIT_BASE}.timer in ${UNIT_DST}"
