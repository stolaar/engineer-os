#!/usr/bin/bash

set -euo pipefail

EMAIL=""
TARGET="work-digest.discord"
TARGET_SET=0
POSITIONAL=()

usage() {
  echo "Usage: $0 <email> [discord-target]" >&2
  echo "       $0 --email <email> [--target <discord-target>]" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -e|--email)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        echo "Error: $1 requires an email address." >&2
        usage
        exit 1
      fi
      EMAIL="$2"
      shift 2
      ;;
    --email=*)
      EMAIL="${1#*=}"
      if [[ -z "$EMAIL" ]]; then
        echo "Error: --email requires an email address." >&2
        usage
        exit 1
      fi
      shift
      ;;
    -t|--target)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        echo "Error: $1 requires a Discord target." >&2
        usage
        exit 1
      fi
      TARGET="$2"
      TARGET_SET=1
      shift 2
      ;;
    --target=*)
      TARGET="${1#*=}"
      if [[ -z "$TARGET" ]]; then
        echo "Error: --target requires a Discord target." >&2
        usage
        exit 1
      fi
      TARGET_SET=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    -*)
      echo "Error: unknown option: $1" >&2
      usage
      exit 1
      ;;
    *)
      POSITIONAL+=("$1")
      shift
      ;;
  esac
done


pos_index=1
if [[ -z "$EMAIL" && $pos_index -le ${#POSITIONAL[@]} ]]; then
  EMAIL="${POSITIONAL[$pos_index]}"
  pos_index=$((pos_index + 1))
fi

if [[ $TARGET_SET -eq 0 && $pos_index -le ${#POSITIONAL[@]} ]]; then
  TARGET="${POSITIONAL[$pos_index]}"
  TARGET_SET=1
  pos_index=$((pos_index + 1))
fi

if [[ $pos_index -le ${#POSITIONAL[@]} ]]; then
  echo "Error: unexpected extra arguments: ${POSITIONAL[$pos_index,-1]}" >&2
  usage
  exit 1
fi

if [[ -z "$EMAIL" ]]; then
  echo "Error: email argument is required." >&2
  usage
  exit 1
fi

EMAIL_REGEX='^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$'

if [[ ! "$EMAIL" =~ $EMAIL_REGEX ]]; then
  echo "Error: invalid email address: ${EMAIL}" >&2
  usage
  exit 1
fi

if [[ -z "$TARGET" ]]; then
  echo "Error: Discord target must not be empty." >&2
  usage
  exit 1
fi

export PATH="$HOME/.pyenv/versions/3.13.12/bin:$HOME/.nvm/versions/node/v22.23.4/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

SKILLS="$HOME/.gemini/config/skills"
LOG_DIR="$HOME/.local/state/daily-briefing/logs"
mkdir -p "$LOG_DIR"
cd "$SKILLS/discord-notify"

TODAY="$(date +%Y-%m-%d)"
TZ_NAME="$(date +%Z)"
LOG_FILE="$LOG_DIR/${TODAY}.log"
PROMPT="Generate today's daily briefing for ${TODAY} (${TZ_NAME}) using Google account ${EMAIL} (prefix every gmail and gcalendar command with AGY_ACCOUNT=${EMAIL}) from all unread emails and today's calendar events, and post it to Discord using --target ${TARGET} with ${SKILLS}/discord-notify/scripts/discord_notify.py."

run_briefing() {
  echo "=== $(date -Iseconds) starting daily-briefing (email=${EMAIL}, target=${TARGET}) ==="
  agy \
    --agent daily-briefing \
    --mode auto \
    --dangerously-skip-permissions \
    --print-timeout 10m \
    --output-format text \
    --print="${PROMPT}"
  echo "=== $(date -Iseconds) finished daily-briefing ==="
}

if [[ -t 1 ]]; then
  run_briefing 2>&1 | tee -a "$LOG_FILE"
else
  run_briefing >> "$LOG_FILE" 2>&1
fi
