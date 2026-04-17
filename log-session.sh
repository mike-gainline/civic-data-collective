#!/bin/bash
# =============================================================================
# log-session.sh
# Generates a structured markdown session log from Claude Code and saves it
# to docs/sessions/ with a timestamped filename.
#
# Usage:
#   ./log-session.sh "brief-slug-describing-work"
#   ./log-session.sh "shi-dashboard-gap-analysis"
#
# If no slug is provided, it defaults to "session"
# =============================================================================

SLUG=${1:-"session"}

# Sanitize slug: lowercase, spaces to hyphens, strip special chars
SLUG=$(echo "$SLUG" | tr '[:upper:]' '[:lower:]' | tr ' ' '-' | tr -cd '[:alnum:]-')

TIMESTAMP=$(date +%Y-%m-%d-%H-%M)
FILENAME="${TIMESTAMP}-${SLUG}.md"
OUTPUT_DIR="docs/sessions"
OUTPUT_PATH="${OUTPUT_DIR}/${FILENAME}"

# Create output directory if it doesn't exist
mkdir -p "$OUTPUT_DIR"

echo ""
echo "📝 Generating session log: $FILENAME"
echo ""

# Ask Claude Code to produce a structured session summary
# The --print flag runs non-interactively and exits
claude --print "
Please write a structured markdown session log for what we just accomplished.
Format it exactly as follows (use these exact headings):

# Session Log: $TIMESTAMP

## What We Accomplished
(Bullet list of completed work, be specific — include file names, features built, decisions made)

## Key Decisions & Rationale
(Any architectural, design, or strategic choices made and why)

## Files Created or Modified
(List each file with a one-line description of what changed)

## Blockers & Open Questions
(Anything unresolved, deferred, or needing follow-up)

## Next Steps
(Concrete next actions in priority order)

---
*Session logged automatically via log-session.sh*
" > "$OUTPUT_PATH"

# Check if the file was actually written
if [ -s "$OUTPUT_PATH" ]; then
    echo "✅ Session log saved to: $OUTPUT_PATH"
    echo ""
    # Print a preview of the first 10 lines
    head -n 10 "$OUTPUT_PATH"
    echo "..."
    echo ""
    echo "To view the full log: cat \"$OUTPUT_PATH\""
else
    echo "⚠️  Something went wrong — log file is empty or was not created."
    echo "    Check that 'claude' CLI is available in your PATH."
    exit 1
fi
