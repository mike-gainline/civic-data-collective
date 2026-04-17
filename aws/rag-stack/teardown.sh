#!/bin/bash
# =============================================================================
# teardown.sh — Remove all Civic Data RAG AWS resources
# =============================================================================
#
# What this destroys:
#   - Everything in the CloudFormation stack (Lambda functions, API Gateway,
#     IAM roles, S3 corpus bucket and ALL its contents, SNS topic, alarms)
#   - The deployment artifacts bucket (Lambda zips, numpy layer)
#
# What this preserves:
#   - Local files: rag_corpus/, downloads/, extracted_text/
#   - Local CSV files, the Streamlit app, query scripts
#
# You can redeploy any time with ./deploy.sh.
#
# Usage:
#   ./teardown.sh [--stack-name NAME] [--region REGION] [--profile PROFILE]
#   ./teardown.sh --yes    # skip confirmation prompt
#
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="$SCRIPT_DIR/.env"

STACK_NAME="civic-data-rag"
REGION="us-east-1"
CORPUS_BUCKET=""
DEPLOY_BUCKET=""
AWS_PROFILE="${AWS_PROFILE:-}"
SKIP_CONFIRM=false

if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

# ── Parse arguments ───────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
  case $1 in
    --stack-name) STACK_NAME="$2"; shift 2 ;;
    --region)     REGION="$2";     shift 2 ;;
    --profile)    AWS_PROFILE="$2"; shift 2 ;;
    --yes)        SKIP_CONFIRM=true; shift ;;
    *) echo "Unknown argument: $1"; exit 1 ;;
  esac
done

aws_cmd() {
  if [[ -n "$AWS_PROFILE" ]]; then
    AWS_PROFILE="$AWS_PROFILE" aws "$@"
  else
    aws "$@"
  fi
}

ACCOUNT_ID=$(aws_cmd sts get-caller-identity --query Account --output text)
DEPLOY_BUCKET="${DEPLOY_BUCKET:-civic-data-rag-deploy-${ACCOUNT_ID}-${REGION}}"

# Get corpus bucket from stack if not in .env
if [[ -z "$CORPUS_BUCKET" ]]; then
  CORPUS_BUCKET=$(aws_cmd cloudformation describe-stacks \
    --stack-name "$STACK_NAME" \
    --region "$REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='CorpusBucketName'].OutputValue" \
    --output text 2>/dev/null || echo "")
fi

# ── Confirm ───────────────────────────────────────────────────────────────────
echo ""
echo "============================================================"
echo "  TEARDOWN — RESOURCES TO BE DELETED"
echo "============================================================"
echo ""
echo "  This will PERMANENTLY DELETE:"
echo "    • CloudFormation stack: $STACK_NAME"
echo "    • Lambda: civic-data-rag-query, civic-data-rag-rebuild"
echo "    • API Gateway: civic-data-rag-api"
echo "    • IAM roles: civic-data-rag-query-*, civic-data-rag-rebuild-*"
echo "    • S3 corpus bucket + ALL contents: s3://$CORPUS_BUCKET"
echo "    • S3 deployment bucket + ALL contents: s3://$DEPLOY_BUCKET"
echo "    • CloudWatch alarms, SNS topic, billing subscriptions"
echo ""
echo "  Your LOCAL files are NOT affected:"
echo "    • rag_corpus/, downloads/, extracted_text/ — preserved"
echo "    • All Python scripts and CSV files — preserved"
echo ""

if [[ "$SKIP_CONFIRM" != "true" ]]; then
  read -p "Type 'delete' to confirm teardown: " -r
  echo ""
  if [[ "$REPLY" != "delete" ]]; then
    echo "Teardown cancelled."
    exit 0
  fi
fi

# ── Empty corpus bucket ───────────────────────────────────────────────────────
if [[ -n "$CORPUS_BUCKET" ]]; then
  echo "  Emptying corpus bucket: s3://$CORPUS_BUCKET"
  python3 - "$CORPUS_BUCKET" << 'PYEOF'
import sys, boto3
bucket = sys.argv[1]
s3 = boto3.client("s3")
paginator = s3.get_paginator("list_object_versions")
for page in paginator.paginate(Bucket=bucket):
    objects = []
    for v in page.get("Versions", []):
        objects.append({"Key": v["Key"], "VersionId": v["VersionId"]})
    for m in page.get("DeleteMarkers", []):
        objects.append({"Key": m["Key"], "VersionId": m["VersionId"]})
    if objects:
        s3.delete_objects(Bucket=bucket, Delete={"Objects": objects})
        print(f"  Deleted {len(objects)} objects/markers")
print("  Corpus bucket emptied.")
PYEOF
fi

# ── Empty and delete deployment bucket ────────────────────────────────────────
if aws_cmd s3api head-bucket --bucket "$DEPLOY_BUCKET" 2>/dev/null; then
  echo "  Emptying deployment bucket: s3://$DEPLOY_BUCKET"
  aws_cmd s3 rm "s3://$DEPLOY_BUCKET" --recursive --region "$REGION" --quiet || true
  aws_cmd s3api delete-bucket --bucket "$DEPLOY_BUCKET" --region "$REGION" || true
  echo "  ✓ Deployment bucket deleted."
fi

# ── Delete CloudFormation stack ───────────────────────────────────────────────
if aws_cmd cloudformation describe-stacks \
     --stack-name "$STACK_NAME" --region "$REGION" &>/dev/null; then
  echo ""
  echo "  Deleting CloudFormation stack: $STACK_NAME"
  aws_cmd cloudformation delete-stack \
    --stack-name "$STACK_NAME" \
    --region "$REGION"
  echo "  Waiting for deletion (2–5 minutes)..."
  aws_cmd cloudformation wait stack-delete-complete \
    --stack-name "$STACK_NAME" \
    --region "$REGION"
  echo "  ✓ Stack deleted."
fi

# ── Cleanup local files ───────────────────────────────────────────────────────
rm -f "$ENV_FILE"
rm -rf "$SCRIPT_DIR/build"
echo "  ✓ Local build artifacts removed."

echo ""
echo "============================================================"
echo "  TEARDOWN COMPLETE"
echo "============================================================"
echo ""
echo "  All AWS resources removed. Monthly charge: \$0.00"
echo "  Local files (rag_corpus/, downloads/) are untouched."
echo "  Redeploy any time: ./deploy.sh --email your@email.com"
echo ""
