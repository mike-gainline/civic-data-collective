#!/usr/bin/env bash
# log-session.sh — canonical session logger for claude-profiles
#
# Writes a complete markdown session log to docs/sessions/ and posts a summary
# row to the shared Notion Session Logs database. The summary content is
# provided by the caller — no placeholder comments in the output file.
#
# Usage:
#   ./log-session.sh "<slug>" \
#       --summary "Bullet list of what was done, newlines escaped as \\n" \
#       --next-steps "What comes next"
#
# OR pipe a structured summary via stdin:
#   cat <<EOF | ./log-session.sh "<slug>" --stdin
#   ## What was done
#   - Thing one
#   - Thing two
#
#   ## Next steps
#   - Thing three
#
#   ## Notes
#   - Optional extra context
#   EOF
#
# Requirements:
#   - ~/.config/claude-profiles/secrets.env with NOTION_TOKEN and
#     NOTION_SESSION_LOGS_DATABASE_ID
#   - .log-session.config in project root (or nearest ancestor) with
#     PROJECT_NAME and PROJECT_CATEGORY
#   - git, curl, jq
#
# Environment overrides:
#   LOG_SESSION_SKIP_NOTION=1  — skip Notion posting, write markdown only
#   LOG_SESSION_STATUS=<val>   — set the Status field (default: "Complete")

set -euo pipefail

# --- Argument parsing ---

SLUG=""
SUMMARY=""
NEXT_STEPS=""
NOTES=""
USE_STDIN=0

usage() {
    cat >&2 <<EOF
Usage:
  $0 "<slug>" --summary "<what was done>" [--next-steps "<...>"] [--notes "<...>"]
  $0 "<slug>" --stdin   (reads structured markdown from stdin)

See script header for stdin format.
EOF
    exit 1
}

# First positional arg is the slug
if [[ $# -lt 1 ]]; then
    usage
fi
SLUG="$1"
shift

# Parse remaining flags
while [[ $# -gt 0 ]]; do
    case "$1" in
        --summary)
            SUMMARY="$2"
            shift 2
            ;;
        --next-steps)
            NEXT_STEPS="$2"
            shift 2
            ;;
        --notes)
            NOTES="$2"
            shift 2
            ;;
        --stdin)
            USE_STDIN=1
            shift
            ;;
        *)
            echo "Unknown argument: $1" >&2
            usage
            ;;
    esac
done

# --- Read stdin if requested ---

if [[ "$USE_STDIN" == "1" ]]; then
    STDIN_CONTENT=$(cat)

    # Extract sections from stdin content
    extract_section() {
        local section="$1"
        local content="$2"
        echo "$content" | awk -v section="$section" '
            BEGIN { in_section = 0; out = ""; seen_content = 0 }
            /^##[[:space:]]/ {
                if (in_section) { in_section = 0 }
                if (tolower($0) ~ tolower("^## *" section "[[:space:]]*$")) {
                    in_section = 1
                    seen_content = 0
                    next
                }
            }
            in_section {
                # Skip leading blank lines
                if (!seen_content && $0 ~ /^[[:space:]]*$/) { next }
                seen_content = 1
                out = out $0 "\n"
            }
            END { sub(/\n+$/, "", out); print out }
        '
    }

    SUMMARY=$(extract_section "What was done" "$STDIN_CONTENT")
    NEXT_STEPS=$(extract_section "Next steps" "$STDIN_CONTENT")
    NOTES=$(extract_section "Notes" "$STDIN_CONTENT")
fi

# Summary is required
if [[ -z "$SUMMARY" ]]; then
    echo "Error: --summary is required (or provide '## What was done' section via --stdin)" >&2
    usage
fi

# Normalize slug: lowercase, hyphens for spaces/underscores, strip junk
SLUG_NORMALIZED=$(echo "$SLUG" | tr '[:upper:]' '[:lower:]' | tr ' _' '-' | tr -cd 'a-z0-9-')

if [[ -z "$SLUG_NORMALIZED" ]]; then
    echo "Error: slug is empty after normalization" >&2
    exit 1
fi

# --- Dependency check ---

for cmd in git curl jq python3; do
    if ! command -v "$cmd" &>/dev/null; then
        echo "Error: required command '$cmd' not found in PATH" >&2
        exit 1
    fi
done

# --- Locate project root ---
# Walk up from cwd looking for .log-session.config or .git

find_project_root() {
    local dir="$PWD"
    while [[ "$dir" != "/" ]]; do
        if [[ -f "$dir/.log-session.config" ]] || [[ -d "$dir/.git" ]]; then
            echo "$dir"
            return 0
        fi
        dir=$(dirname "$dir")
    done
    return 1
}

PROJECT_ROOT=$(find_project_root) || {
    echo "Error: could not find project root (no .log-session.config or .git in any ancestor)" >&2
    exit 1
}

cd "$PROJECT_ROOT"

# --- Load configuration ---

if [[ -f ".log-session.config" ]]; then
    # shellcheck source=/dev/null
    source .log-session.config
else
    echo "Warning: no .log-session.config found in $PROJECT_ROOT" >&2
    PROJECT_NAME="${PROJECT_NAME:-$(basename "$PROJECT_ROOT")}"
    PROJECT_CATEGORY="${PROJECT_CATEGORY:-unknown}"
    echo "  Using PROJECT_NAME=$PROJECT_NAME, PROJECT_CATEGORY=$PROJECT_CATEGORY" >&2
    echo "  Copy ~/claude-profiles/scripts/.log-session.config.example to .log-session.config to customize." >&2
fi

# --- Load secrets ---

SECRETS_FILE="$HOME/.config/claude-profiles/secrets.env"
SKIP_NOTION="${LOG_SESSION_SKIP_NOTION:-0}"

if [[ "$SKIP_NOTION" != "1" ]]; then
    if [[ ! -f "$SECRETS_FILE" ]]; then
        echo "Warning: $SECRETS_FILE not found — skipping Notion post" >&2
        SKIP_NOTION=1
    else
        # shellcheck source=/dev/null
        source "$SECRETS_FILE"
        if [[ -z "${NOTION_TOKEN:-}" ]] || [[ -z "${NOTION_SESSION_LOGS_DATABASE_ID:-}" ]]; then
            echo "Warning: NOTION_TOKEN or NOTION_SESSION_LOGS_DATABASE_ID not set — skipping Notion post" >&2
            SKIP_NOTION=1
        fi
    fi
fi

# --- Collect git context ---

GIT_BRANCH=""
GIT_COMMITS=""
GIT_FILES_CHANGED=""

if [[ -d ".git" ]]; then
    GIT_BRANCH=$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "unknown")
    # Commits in the last 8 hours (reasonable session window)
    GIT_COMMITS=$(git log --oneline --since="8 hours ago" 2>/dev/null || echo "")
    # Files changed in those commits + any unstaged changes
    GIT_FILES_CHANGED=$(git diff --name-only HEAD@{8.hours.ago} HEAD 2>/dev/null || true)
    if [[ -n "$(git status --porcelain 2>/dev/null)" ]]; then
        UNSTAGED=$(git status --porcelain | awk '{print $2}')
        GIT_FILES_CHANGED=$(printf "%s\n%s" "$GIT_FILES_CHANGED" "$UNSTAGED" | sort -u | grep -v '^$' || true)
    fi
fi

# --- Compose paths ---

TIMESTAMP=$(date '+%Y-%m-%d-%H-%M')
TIMESTAMP_ISO=$(date -u '+%Y-%m-%dT%H:%M:%S.000Z')
LOG_DIR="docs/sessions"
LOG_FILE="$LOG_DIR/${TIMESTAMP}-${SLUG_NORMALIZED}.md"

mkdir -p "$LOG_DIR"

# Compute absolute path and file:// URL for the Notion "Markdown Log" field.
# The Notion row will carry both: a clickable file:// URL on the first line
# and the repo-relative path on the second line. This lets you click-to-open
# on the Mac where the file lives, while leaving a portable reference visible.
LOG_FILE_ABS="$(cd "$(dirname "$LOG_FILE")" && pwd)/$(basename "$LOG_FILE")"
LOG_FILE_URL="file://${LOG_FILE_ABS}"
LOG_FIELD_CONTENT="${LOG_FILE_URL}
${LOG_FILE}"

# --- Write complete markdown log (no placeholders) ---

{
    echo "# Session: ${SLUG_NORMALIZED}"
    echo ""
    echo "**Date:** $(date '+%Y-%m-%d %H:%M')"
    echo "**Project:** ${PROJECT_NAME}"
    echo "**Category:** ${PROJECT_CATEGORY}"
    echo "**Branch:** ${GIT_BRANCH:-n/a}"
    echo ""
    echo "## What was done"
    echo ""
    echo "$SUMMARY"
    echo ""
    echo "## Files changed"
    echo ""
    echo '```'
    echo "${GIT_FILES_CHANGED:-(no git changes detected)}"
    echo '```'
    echo ""
    echo "## Commits"
    echo ""
    echo '```'
    echo "${GIT_COMMITS:-(no commits in the last 8 hours)}"
    echo '```'
    if [[ -n "$NEXT_STEPS" ]]; then
        echo ""
        echo "## Next steps"
        echo ""
        echo "$NEXT_STEPS"
    fi
    if [[ -n "$NOTES" ]]; then
        echo ""
        echo "## Notes"
        echo ""
        echo "$NOTES"
    fi
} > "$LOG_FILE"

echo "Wrote markdown log: $LOG_FILE"
echo "  Open: $LOG_FILE_URL"

# --- Post to Notion ---

if [[ "$SKIP_NOTION" == "1" ]]; then
    echo "Skipped Notion post (LOG_SESSION_SKIP_NOTION=1 or secrets not available)"
    exit 0
fi

STATUS="${LOG_SESSION_STATUS:-Complete}"

# Truncate git/summary fields to Notion's rich_text limit (2000 chars)
truncate_for_notion() {
    local text="$1"
    local limit=1900
    if [[ ${#text} -gt $limit ]]; then
        echo "${text:0:$limit}... (truncated)"
    else
        echo "$text"
    fi
}

FILES_CHANGED_TRUNCATED=$(truncate_for_notion "${GIT_FILES_CHANGED:-}")
COMMITS_TRUNCATED=$(truncate_for_notion "${GIT_COMMITS:-}")
NEXT_STEPS_TRUNCATED=$(truncate_for_notion "$NEXT_STEPS")
SUMMARY_TRUNCATED=$(truncate_for_notion "$SUMMARY")

# Build JSON payload with jq, then round-trip through Python to ensure strict
# JSON compliance. jq emits literal newline characters inside string values,
# which the Notion API (strict JSON parser) rejects. Python's json module
# re-encodes them as \n escape sequences.
PAYLOAD=$(jq -n \
    --arg db_id "$NOTION_SESSION_LOGS_DATABASE_ID" \
    --arg title "$SLUG_NORMALIZED" \
    --arg date "$TIMESTAMP_ISO" \
    --arg project "$PROJECT_NAME" \
    --arg category "$PROJECT_CATEGORY" \
    --arg summary "$SUMMARY_TRUNCATED" \
    --arg files "$FILES_CHANGED_TRUNCATED" \
    --arg commits "$COMMITS_TRUNCATED" \
    --arg next_steps "$NEXT_STEPS_TRUNCATED" \
    --arg status "$STATUS" \
    --arg log_path "$LOG_FIELD_CONTENT" \
    '{
        parent: { database_id: $db_id },
        properties: {
            "Session Title": { title: [{ text: { content: $title } }] },
            "Date": { date: { start: $date } },
            "Project": { select: { name: $project } },
            "Category": { select: { name: $category } },
            "Summary": { rich_text: [{ text: { content: $summary } }] },
            "Files Changed": { rich_text: [{ text: { content: $files } }] },
            "Commits": { rich_text: [{ text: { content: $commits } }] },
            "Next Steps": { rich_text: [{ text: { content: $next_steps } }] },
            "Status": { select: { name: $status } },
            "Markdown Log": { rich_text: [{ text: { content: $log_path } }] }
        }
    }' | python3 -c 'import sys, json; print(json.dumps(json.loads(sys.stdin.read())))')

RESPONSE=$(curl -s -w "\n%{http_code}" \
    -X POST "https://api.notion.com/v1/pages" \
    -H "Authorization: Bearer $NOTION_TOKEN" \
    -H "Notion-Version: 2022-06-28" \
    -H "Content-Type: application/json" \
    -d "$PAYLOAD")

HTTP_CODE=$(echo "$RESPONSE" | tail -n1)
BODY=$(echo "$RESPONSE" | sed '$d')

if [[ "$HTTP_CODE" == "200" ]]; then
    PAGE_URL=$(echo "$BODY" | jq -r '.url')
    echo "Posted to Notion: $PAGE_URL"
else
    echo "Warning: Notion post failed (HTTP $HTTP_CODE)" >&2
    echo "$BODY" | jq -r '.message // .' >&2
    echo "Markdown log was still written to: $LOG_FILE" >&2
    # Exit 0 — local log succeeded, Notion is best-effort
fi
