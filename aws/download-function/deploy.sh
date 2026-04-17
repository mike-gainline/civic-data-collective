#!/bin/bash
# =============================================================================
# deploy.sh — Deploy the CSV download Lambda Function URL stack
# =============================================================================
#
# What this creates:
#   - IAM role (civic-data-download-fn-{env}) scoped to data/* in the corpus bucket
#   - Lambda function (civic-data-download-{env}) — inline Python, no S3 deployment bucket needed
#   - Lambda Function URL — public HTTPS endpoint, no API Gateway required
#   - CloudWatch alarm — fires if invocations exceed 10,000/day (abuse canary)
#
# After deploy, the Function URL is printed. Paste it into site/data.html as
# the href for the download buttons, e.g.:
#   {FunctionUrl}?file=commbuys_results.csv
#
# Cost:
#   Lambda Function URLs are free. Lambda pricing: $0.20/million requests.
#   At 1,000 downloads/day this costs $0.006/month — effectively free.
#
# Usage:
#   ./deploy.sh                                    # deploy to dev with defaults
#   ./deploy.sh --env prod                         # production environment
#   ./deploy.sh --bucket my-bucket-name            # override bucket name
#   ./deploy.sh --profile my-aws-profile           # AWS SSO profile
#   ./deploy.sh --allowed-origin 'https://example.com'
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ── Defaults ─────────────────────────────────────────────────────────────────
AWS_PROFILE="${AWS_PROFILE:-housing-prototype}"
ENVIRONMENT="dev"
STACK_NAME="civic-data-download"
REGION="us-east-1"
CORPUS_BUCKET=""          # required — detected from existing stacks if not provided
ALLOWED_ORIGIN="https://civicdatacollective.org"

while [[ $# -gt 0 ]]; do
  case $1 in
    --env)             ENVIRONMENT="$2";       shift 2 ;;
    --stack-name)      STACK_NAME="$2";        shift 2 ;;
    --bucket)          CORPUS_BUCKET="$2";     shift 2 ;;
    --profile)         AWS_PROFILE="$2";       shift 2 ;;
    --allowed-origin)  ALLOWED_ORIGIN="$2";    shift 2 ;;
    --region)          REGION="$2";            shift 2 ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
done

# ── Detect corpus bucket if not provided ─────────────────────────────────────
if [[ -z "$CORPUS_BUCKET" ]]; then
  echo "Looking up corpus bucket from existing stacks..."
  CORPUS_BUCKET=$(
    AWS_PROFILE="$AWS_PROFILE" aws cloudformation describe-stacks \
      --region "$REGION" \
      --query "Stacks[?contains(StackName, 'rag') || contains(StackName, 'corpus') || contains(StackName, 'civic')].Outputs[?OutputKey=='CorpusBucketName'].OutputValue" \
      --output text 2>/dev/null | head -1
  )

  # Fallback: look for bucket by name pattern
  if [[ -z "$CORPUS_BUCKET" ]]; then
    ACCOUNT_ID=$(AWS_PROFILE="$AWS_PROFILE" aws sts get-caller-identity --query Account --output text)
    CORPUS_BUCKET="civic-data-rag-corpus-${ACCOUNT_ID}"
    echo "Falling back to inferred bucket name: $CORPUS_BUCKET"
  fi
fi

echo ""
echo "============================================================"
echo "  Deploy: $STACK_NAME"
echo "============================================================"
echo "  Profile:    $AWS_PROFILE"
echo "  Region:     $REGION"
echo "  Env:        $ENVIRONMENT"
echo "  Bucket:     $CORPUS_BUCKET"
echo "  Origin:     $ALLOWED_ORIGIN"
echo ""

# ── Verify the bucket exists before deploying ─────────────────────────────────
echo "Verifying corpus bucket exists..."
if ! AWS_PROFILE="$AWS_PROFILE" aws s3api head-bucket --bucket "$CORPUS_BUCKET" 2>/dev/null; then
  echo "ERROR: Bucket '$CORPUS_BUCKET' not found or not accessible with profile '$AWS_PROFILE'."
  echo "       Make sure the RAG stack is deployed first, or pass --bucket explicitly."
  exit 1
fi
echo "  Bucket exists: s3://$CORPUS_BUCKET"

# ── Deploy ────────────────────────────────────────────────────────────────────
echo ""
echo "Deploying CloudFormation stack..."
AWS_PROFILE="$AWS_PROFILE" aws cloudformation deploy \
  --template-file "${SCRIPT_DIR}/template.yaml" \
  --stack-name "$STACK_NAME" \
  --region "$REGION" \
  --parameter-overrides \
      CorpusBucket="$CORPUS_BUCKET" \
      AllowedOrigin="$ALLOWED_ORIGIN" \
      Environment="$ENVIRONMENT" \
  --capabilities CAPABILITY_NAMED_IAM \
  --tags \
      Project=civic-data-collective \
      Environment="$ENVIRONMENT" \
      ManagedBy=claude-code

# ── Add lambda:InvokeFunction permission (required since Oct 2025) ────────────
# AWS changed the Function URL auth model: public URLs now require both
# lambda:InvokeFunctionUrl (which CloudFormation manages) AND lambda:InvokeFunction
# scoped to function-URL invocations. CloudFormation's AWS::Lambda::Permission
# doesn't support the InvokedViaFunctionUrl condition, so we add it via CLI here.
echo ""
echo "Adding lambda:InvokeFunction permission for Function URL..."
FUNC_NAME="civic-data-download-${ENVIRONMENT}"
# Remove old version if present (idempotent)
AWS_PROFILE="$AWS_PROFILE" aws lambda remove-permission \
  --function-name "$FUNC_NAME" \
  --statement-id AllowPublicInvokeViaUrl \
  --region "$REGION" 2>/dev/null || true
AWS_PROFILE="$AWS_PROFILE" aws lambda add-permission \
  --function-name "$FUNC_NAME" \
  --statement-id AllowPublicInvokeViaUrl \
  --action lambda:InvokeFunction \
  --principal '*' \
  --invoked-via-function-url \
  --region "$REGION" > /dev/null
echo "  Permission added."

# ── Get outputs ───────────────────────────────────────────────────────────────
echo ""
echo "Stack deployed. Fetching outputs..."

FUNCTION_URL=$(
  AWS_PROFILE="$AWS_PROFILE" aws cloudformation describe-stacks \
    --stack-name "$STACK_NAME" \
    --region "$REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='FunctionUrl'].OutputValue" \
    --output text
)

FUNCTION_ARN=$(
  AWS_PROFILE="$AWS_PROFILE" aws cloudformation describe-stacks \
    --stack-name "$STACK_NAME" \
    --region "$REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='FunctionArn'].OutputValue" \
    --output text
)

echo ""
echo "============================================================"
echo "  Deploy complete"
echo "============================================================"
echo ""
echo "  Function URL:  $FUNCTION_URL"
echo "  Function ARN:  $FUNCTION_ARN"
echo ""
echo "  Test links:"
echo "    ${FUNCTION_URL}?file=commbuys_results.csv"
echo "    ${FUNCTION_URL}?file=commbuys_mbpo.csv"
echo "    ${FUNCTION_URL}?file=commbuys.db"
echo ""
echo "  Next step:"
echo "    Update site/data.html download buttons with the Function URL above,"
echo "    then run ./sync_site_to_s3.sh to push the changes live."
echo ""
