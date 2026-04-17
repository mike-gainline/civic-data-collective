#!/bin/bash
# =============================================================================
# teardown.sh — Remove the CSV download Lambda stack
# =============================================================================
#
# What this removes:
#   - Lambda Function URL
#   - Lambda function (civic-data-download-{env})
#   - IAM role (civic-data-download-fn-{env})
#   - CloudWatch alarm
#
# What this does NOT remove:
#   - The corpus S3 bucket or its contents (managed by the RAG stack)
#   - CloudWatch log group (retained by default; delete manually if desired)
#
# Usage:
#   ./teardown.sh                    # remove dev stack
#   ./teardown.sh --stack-name foo   # remove a differently-named stack
#   ./teardown.sh --profile my-profile
# =============================================================================

set -euo pipefail

AWS_PROFILE="${AWS_PROFILE:-housing-prototype}"
STACK_NAME="civic-data-download"
REGION="us-east-1"

while [[ $# -gt 0 ]]; do
  case $1 in
    --stack-name)  STACK_NAME="$2";   shift 2 ;;
    --profile)     AWS_PROFILE="$2";  shift 2 ;;
    --region)      REGION="$2";       shift 2 ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
done

echo ""
echo "============================================================"
echo "  Teardown: $STACK_NAME"
echo "============================================================"
echo "  Profile: $AWS_PROFILE"
echo "  Region:  $REGION"
echo ""

# ── Confirm stack exists ──────────────────────────────────────────────────────
if ! AWS_PROFILE="$AWS_PROFILE" aws cloudformation describe-stacks \
    --stack-name "$STACK_NAME" --region "$REGION" &>/dev/null; then
  echo "Stack '$STACK_NAME' not found. Nothing to remove."
  exit 0
fi

read -r -p "Delete stack '$STACK_NAME'? This removes the Lambda and IAM role. [y/N] " CONFIRM
if [[ "${CONFIRM,,}" != "y" ]]; then
  echo "Aborted."
  exit 0
fi

# ── Delete ────────────────────────────────────────────────────────────────────
echo ""
echo "Deleting stack..."
AWS_PROFILE="$AWS_PROFILE" aws cloudformation delete-stack \
  --stack-name "$STACK_NAME" \
  --region "$REGION"

echo "Waiting for deletion to complete..."
AWS_PROFILE="$AWS_PROFILE" aws cloudformation wait stack-delete-complete \
  --stack-name "$STACK_NAME" \
  --region "$REGION"

echo ""
echo "Stack '$STACK_NAME' deleted."
echo ""
echo "Note: The CloudWatch log group /aws/lambda/civic-data-download-* may still"
echo "      exist. Delete it manually if you want to remove all traces:"
echo "      aws logs delete-log-group --log-group-name /aws/lambda/civic-data-download-dev"
echo ""
