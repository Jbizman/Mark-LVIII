#!/usr/bin/env bash
# Mic arbitration & 1-command voice listener switcher for Linux Mint X11 (P1.6).
# Ensures only ONE voice listener holds the microphone at any time:
#   mark-lviii : Stop EricTechPro/jarvis (tauri) cleanly, start Mark-LVIII with DISPLAY=:0 & MARK_LVIII_NODE_CONFIG
#   jarvis     : Stop Mark-LVIII cleanly, start EricTechPro/jarvis if installed
#   status     : Report active voice listener(s), node config, and :8797 desk-mcp status
# Never stops or modifies catalyst-desk-mcp / nova-desk-mcp (:8797).

set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "Usage: $0 {mark-lviii|jarvis|status}" >&2
    exit 2
fi

TARGET="$1"
case "$TARGET" in
    mark-lviii|jarvis|status) ;;
    *)
        echo "Usage: $0 {mark-lviii|jarvis|status}" >&2
        exit 2
        ;;
esac

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FLEET_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
VENV_PY="${FLEET_ROOT}/.venv/bin/python"
MAIN_PY="${FLEET_ROOT}/main.py"

resolve_node_config() {
    if [[ -n "${MARK_LVIII_NODE_CONFIG:-}" ]]; then
        printf '%s\n' "$MARK_LVIII_NODE_CONFIG"
        return
    fi
    local host_lc user_lc
    host_lc="$(hostname 2>/dev/null | tr '[:upper:]' '[:lower:]' || true)"
    user_lc="$(id -un 2>/dev/null | tr '[:upper:]' '[:lower:]' || printf '%s' "${USER:-}" | tr '[:upper:]' '[:lower:]')"
    if [[ "$host_lc" == *nova* || "$host_lc" == *angela* || "$user_lc" == *nova* || "$user_lc" == *angela* ]]; then
        printf '%s\n' "${FLEET_ROOT}/config/angela-nova.json"
    else
        printf '%s\n' "${FLEET_ROOT}/config/mint-catalyst.json"
    fi
}

export DISPLAY="${DISPLAY:-:0}"
export MARK_LVIII_NODE_CONFIG="$(resolve_node_config)"

get_jarvis_pids() {
    ps -eo pid=,comm=,args= | awk -v self="$$" '
        {
            pid = $1
            comm = tolower($2)
            $1 = ""
            $2 = ""
            line = tolower($0)
            if (pid == self) next
            if (line ~ /switch-voice\.sh|mark-lviii|desk-mcp|8797|awk|grep/) next
            if (comm ~ /^(jarvis|jarvis-app|erictechpro)$/ ||
                line ~ /(^|[\/ ])(jarvis|jarvis-app)([ \/]|$)/ ||
                (line ~ /erictechpro/ && line ~ /jarvis/) ||
                (line ~ /tauri/ && line ~ /jarvis/)) {
                print pid
            }
        }
    '
}

get_mark_lviii_pids() {
    ps -eo pid=,args= | awk -v root="$FLEET_ROOT" '
        {
            pid = $1
            $1 = ""
            line = $0
            if (index(line, root) > 0 && line ~ /main\.py/ && line !~ /awk|grep|switch-voice\.sh/) {
                print pid
            }
        }
    '
}

stop_pids_cleanly() {
    local label="$1"
    shift
    local pids=("$@")
    if [[ ${#pids[@]} -eq 0 ]]; then
        return 0
    fi
    for p in "${pids[@]}"; do
        kill -TERM "$p" 2>/dev/null || true
    done
    local i alive
    for ((i = 0; i < 24; i++)); do
        alive=()
        for p in "${pids[@]}"; do
            if kill -0 "$p" 2>/dev/null; then
                alive+=("$p")
            fi
        done
        if [[ ${#alive[@]} -eq 0 ]]; then
            echo "[switch-voice] Stopped ${label} cleanly."
            return 0
        fi
        sleep 0.25
    done
    for p in "${pids[@]}"; do
        kill -KILL "$p" 2>/dev/null || true
    done
    sleep 0.3
    echo "[switch-voice] Force-stopped remaining ${label} process(es)."
}

find_jarvis_bin() {
    local cand
    for cand in \
        "$(command -v jarvis 2>/dev/null || true)" \
        "$HOME/.local/bin/jarvis" \
        "/usr/local/bin/jarvis" \
        "/usr/bin/jarvis" \
        "/opt/Jarvis/jarvis" \
        "/opt/jarvis/jarvis"
    do
        if [[ -n "$cand" && -x "$cand" ]]; then
            printf '%s\n' "$cand"
            return 0
        fi
    done
    return 1
}

show_status() {
    local j_pids=() m_pids=()
    mapfile -t j_pids < <(get_jarvis_pids)
    mapfile -t m_pids < <(get_mark_lviii_pids)

    local active="none"
    if [[ ${#j_pids[@]} -gt 0 && ${#m_pids[@]} -gt 0 ]]; then
        active="CONFLICT (both running)"
    elif [[ ${#m_pids[@]} -gt 0 ]]; then
        active="mark-lviii"
    elif [[ ${#j_pids[@]} -gt 0 ]]; then
        active="jarvis"
    fi

    local mcp_pids=""
    mcp_pids="$(ps -eo pid=,args= | awk '/(catalyst|nova)-desk-mcp|8797/ && !/awk|grep|switch-voice\.sh/ {printf "%s%s", (n++?",":""), $1}')"

    echo "active_listener : ${active}"
    echo "mark_lviii_pids : $(IFS=,; echo "${m_pids[*]}")"
    echo "jarvis_pids     : $(IFS=,; echo "${j_pids[*]}")"
    echo "node_config     : ${MARK_LVIII_NODE_CONFIG}"
    echo "display         : ${DISPLAY}"
    echo "desk_mcp_pids   : ${mcp_pids}"
    echo "fleet_ready     : $([[ -x "$VENV_PY" && -f "$MAIN_PY" ]] && echo true || echo false)"
}

if [[ "$TARGET" == "status" ]]; then
    show_status
    exit 0
fi

if [[ "$TARGET" == "mark-lviii" ]]; then
    if [[ ! -x "$VENV_PY" || ! -f "$MAIN_PY" ]]; then
        echo "[switch-voice] ERROR: Mark-LVIII entrypoint or .venv not found under ${FLEET_ROOT}" >&2
        exit 1
    fi
    mapfile -t j_pids < <(get_jarvis_pids)
    if [[ ${#j_pids[@]} -gt 0 ]]; then
        stop_pids_cleanly "EricTechPro/jarvis" "${j_pids[@]}"
    fi
    mapfile -t m_pids < <(get_mark_lviii_pids)
    if [[ ${#m_pids[@]} -eq 0 ]]; then
        mkdir -p "${FLEET_ROOT}/logs"
        (
            cd "$FLEET_ROOT"
            nohup "$VENV_PY" "$MAIN_PY" >>"${FLEET_ROOT}/logs/mark-lviii-voice.log" 2>&1 </dev/null &
        )
        sleep 0.5
    fi
    echo "[switch-voice] Active target: mark-lviii"
    show_status
    exit 0
fi

if [[ "$TARGET" == "jarvis" ]]; then
    mapfile -t m_pids < <(get_mark_lviii_pids)
    if [[ ${#m_pids[@]} -gt 0 ]]; then
        stop_pids_cleanly "Mark-LVIII" "${m_pids[@]}"
    fi
    if ! j_bin="$(find_jarvis_bin)"; then
        echo "[switch-voice] ERROR: EricTechPro/jarvis binary not found on PATH or standard locations" >&2
        exit 1
    fi
    mapfile -t j_pids < <(get_jarvis_pids)
    if [[ ${#j_pids[@]} -eq 0 ]]; then
        nohup "$j_bin" >/dev/null 2>&1 </dev/null &
        sleep 0.5
    fi
    echo "[switch-voice] Active target: jarvis"
    show_status
    exit 0
fi
