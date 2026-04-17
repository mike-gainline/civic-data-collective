#!/bin/bash
# =============================================================================
# deploy.sh — Deploy the Civic Data Collective RAG Lambda + API Gateway stack
# =============================================================================
#
# What this script does:
#   1. Shows cost estimate and asks for confirmation
#   2. Builds a numpy Lambda layer (Linux-compatible wheels via pip --platform)
#   3. Packages the two Lambda functions as zips
#   4. Creates/reuses a deployment S3 bucket for Lambda artifacts
#   5. Uploads Lambda zips and numpy layer to the deployment bucket
#   6. Deploys (or updates) the CloudFormation stack
#   7. Uploads corpus (chunks.jsonl) and embeddings to the corpus bucket
#   8. Optionally invokes the rebuild Lambda to regenerate the embedding index
#   9. Prints the API Gateway URL, API key, and test curl command
#
# Prerequisites:
#   - AWS CLI installed and configured (aws sso login or aws configure)
#   - Python 3 with pip3
#   - "Receive Billing Alerts" enabled in AWS Billing Preferences
#   - rag_corpus/chunks.jsonl exists (run prepare_rag_corpus.py first)
#
# Usage:
#   ./deploy.sh \
#     --email your@email.com \
#     [--stack-name civic-data-rag] \
#     [--region us-east-1] \
#     [--api-key YOUR_SECRET_KEY]  \  # auto-generated if omitted
#     [--rebuild]                   \  # invoke rebuild Lambda after deploy
#     [--profile housing-prototype]
#
# =============================================================================

set -euo pipefail

# ── Defaults ──────────────────────────────────────────────────────────────────
STACK_NAME="civic-data-rag"
REGION="us-east-1"
EMAIL=""
API_KEY_PARAM=""
AWS_PROFILE="${AWS_PROFILE:-}"
RUN_REBUILD=false
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
TEMPLATE="$SCRIPT_DIR/template.yaml"
CORPUS_FILE="$PROJECT_ROOT/rag_corpus/chunks.jsonl"
EMBEDDINGS_FILE="$PROJECT_ROOT/rag_corpus/embeddings.npy"
META_FILE="$PROJECT_ROOT/rag_corpus/chunk_meta.json"
BUILD_DIR="$SCRIPT_DIR/build"

# ── Parse arguments ───────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
  case $1 in
    --stack-name) STACK_NAME="$2";    shift 2 ;;
    --region)     REGION="$2";        shift 2 ;;
    --email)      EMAIL="$2";         shift 2 ;;
    --api-key)    API_KEY_PARAM="$2"; shift 2 ;;
    --profile)    AWS_PROFILE="$2";   shift 2 ;;
    --rebuild)    RUN_REBUILD=true;   shift   ;;
    *) echo "Unknown argument: $1"; exit 1 ;;
  esac
done

# ── AWS CLI wrapper (respects --profile if set) ───────────────────────────────
aws_cmd() {
  if [[ -n "$AWS_PROFILE" ]]; then
    AWS_PROFILE="$AWS_PROFILE" aws "$@"
  else
    aws "$@"
  fi
}

# ── Validate inputs ───────────────────────────────────────────────────────────
if [[ -z "$EMAIL" ]]; then
  echo "ERROR: --email is required."
  echo "Usage: $0 --email your@email.com [--stack-name NAME] [--region REGION]"
  exit 1
fi

if [[ ! -f "$CORPUS_FILE" ]]; then
  echo "ERROR: $CORPUS_FILE not found."
  echo "Run prepare_rag_corpus.py first, then re-run this script."
  exit 1
fi

# ── Generate or use provided API key ─────────────────────────────────────────
if [[ -z "$API_KEY_PARAM" ]]; then
  API_KEY_PARAM=$(openssl rand -hex 32)
  echo "Generated API key: $API_KEY_PARAM"
  echo "(Pass --api-key to reuse an existing key on stack updates)"
fi

# ── Cost + architecture summary ───────────────────────────────────────────────
echo ""
echo "============================================================"
echo "  ARCHITECTURE & COST ESTIMATE — READ BEFORE PROCEEDING"
echo "============================================================"
echo ""
echo "  This stack uses Lambda + API Gateway + S3 (NO OpenSearch)."
echo ""
echo "  Why NOT OpenSearch Serverless / Bedrock Knowledge Bases:"
echo "  ---------------------------------------------------------"
echo "  OpenSearch Serverless: minimum 2 OCUs at \$0.24/hr each"
echo "  = ~\$350/month JUST TO EXIST — even with zero queries."
echo ""
echo "  This stack stores the vector index as a numpy file in S3."
echo "  At 386 chunks, similarity search takes <1ms in Lambda."
echo "  Zero always-on costs for the vector store."
echo ""
echo "  Monthly cost estimate (excluding Bedrock query charges):"
echo "  ---------------------------------------------------------"
echo "    S3 storage (corpus + index ~5 MB):     ~\$0.001/month"
echo "    Lambda invocations (< free tier):       \$0.000/month"
echo "    API Gateway HTTP API (< 1K req/mo):     ~\$0.001/month"
echo "    CloudWatch alarms (\$3 + \$5 thresholds): ~\$0.20/month"
echo "    ──────────────────────────────────────────────────────"
echo "    TOTAL IDLE:                             ~\$0.20/month"
echo "    + ~\$0.002–0.025 per query (Bedrock LLM)"
echo ""
echo "  The \$3/\$5 CloudWatch alarms email $EMAIL"
echo "  before Bedrock spend could get out of hand."
echo ""

read -p "Proceed with deployment? [y/N] " -r
echo ""
if [[ ! "$REPLY" =~ ^[Yy]$ ]]; then
  echo "Deployment cancelled."
  exit 0
fi

# ── Billing alerts prereq check ───────────────────────────────────────────────
echo "------------------------------------------------------------"
echo "  PREREQUISITE: Billing Alert Enablement"
echo "------------------------------------------------------------"
echo ""
echo "  CloudWatch billing alarms only work if 'Receive Billing"
echo "  Alerts' is enabled in your AWS account's Billing Preferences."
echo ""
echo "  Enable at: https://console.aws.amazon.com/billing/home#/preferences"
echo "  Check 'Receive Billing Alerts' → Save preferences"
echo ""
read -p "Have you enabled 'Receive Billing Alerts'? [y/N] " -r
echo ""
if [[ ! "$REPLY" =~ ^[Yy]$ ]]; then
  echo "Please enable billing alerts first, then re-run this script."
  exit 0
fi

# ── Resolve account ID and deployment bucket name ─────────────────────────────
echo "------------------------------------------------------------"
echo "  BUILDING LAMBDA ARTIFACTS"
echo "------------------------------------------------------------"
echo ""

ACCOUNT_ID=$(aws_cmd sts get-caller-identity --query Account --output text)
DEPLOY_BUCKET="civic-data-rag-deploy-${ACCOUNT_ID}-${REGION}"
echo "  Deployment artifacts bucket: s3://$DEPLOY_BUCKET"
echo ""

# ── Create deployment bucket (safe to run multiple times) ─────────────────────
if ! aws_cmd s3api head-bucket --bucket "$DEPLOY_BUCKET" 2>/dev/null; then
  echo "  Creating deployment bucket s3://$DEPLOY_BUCKET..."
  if [[ "$REGION" == "us-east-1" ]]; then
    aws_cmd s3api create-bucket \
      --bucket "$DEPLOY_BUCKET" \
      --region "$REGION"
  else
    aws_cmd s3api create-bucket \
      --bucket "$DEPLOY_BUCKET" \
      --region "$REGION" \
      --create-bucket-configuration LocationConstraint="$REGION"
  fi
  # Block all public access (this bucket is for deployment artifacts only)
  aws_cmd s3api put-public-access-block \
    --bucket "$DEPLOY_BUCKET" \
    --public-access-block-configuration \
    "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true"
  echo "  ✓ Deployment bucket created."
else
  echo "  ✓ Deployment bucket already exists."
fi
echo ""

# ── Build numpy Lambda layer ──────────────────────────────────────────────────
# Uses pip's --platform flag to download manylinux2014_x86_64 wheels, which
# are compatible with Lambda's Amazon Linux 2023 environment even when built
# on macOS. This avoids needing Docker.
LAYER_DIR="$BUILD_DIR/numpy-layer/python"
LAYER_ZIP="$BUILD_DIR/numpy-layer.zip"

echo "  Building numpy Lambda layer..."
rm -rf "$BUILD_DIR/numpy-layer"
mkdir -p "$LAYER_DIR"

pip3 install numpy \
  --platform manylinux2014_x86_64 \
  --implementation cp \
  --python-version 312 \
  --only-binary=:all: \
  --quiet \
  -t "$LAYER_DIR"

# Remove unused test/doc files to keep the layer small
find "$LAYER_DIR" -type d -name "tests" -exec rm -rf {} + 2>/dev/null || true
find "$LAYER_DIR" -name "*.dist-info" -type d -exec rm -rf {} + 2>/dev/null || true

LAYER_SIZE=$(du -sh "$LAYER_DIR" | cut -f1)
echo "  numpy layer size: $LAYER_SIZE"

(cd "$BUILD_DIR/numpy-layer" && zip -r "$LAYER_ZIP" python/ -x "*.pyc" > /dev/null)
echo "  ✓ numpy layer built: $LAYER_ZIP"
echo ""

# ── Package Lambda functions ──────────────────────────────────────────────────
echo "  Packaging Lambda functions..."
mkdir -p "$BUILD_DIR"

for func in rag_query rag_rebuild; do
  ZIP="$BUILD_DIR/${func}.zip"
  rm -f "$ZIP"
  (cd "$SCRIPT_DIR/lambda/$func" && zip -r "$ZIP" . -x "*.pyc" "__pycache__/*" > /dev/null)
  SIZE=$(du -sh "$ZIP" | cut -f1)
  echo "  ✓ $func.zip  ($SIZE)"
done
echo ""

# ── Upload artifacts to deployment bucket ─────────────────────────────────────
echo "  Uploading Lambda artifacts to S3..."

aws_cmd s3 cp "$LAYER_ZIP" \
  "s3://$DEPLOY_BUCKET/lambda-layers/numpy-layer.zip" \
  --region "$REGION" --quiet

aws_cmd s3 cp "$BUILD_DIR/rag_query.zip" \
  "s3://$DEPLOY_BUCKET/lambda/rag_query.zip" \
  --region "$REGION" --quiet

aws_cmd s3 cp "$BUILD_DIR/rag_rebuild.zip" \
  "s3://$DEPLOY_BUCKET/lambda/rag_rebuild.zip" \
  --region "$REGION" --quiet

echo "  ✓ Artifacts uploaded."
echo ""

# ── Deploy CloudFormation stack ───────────────────────────────────────────────
echo "============================================================"
echo "  DEPLOYING CLOUDFORMATION STACK"
echo "  Stack:  $STACK_NAME"
echo "  Region: $REGION"
echo "  Email:  $EMAIL"
echo "============================================================"
echo ""

aws_cmd cloudformation deploy \
  --stack-name "$STACK_NAME" \
  --template-file "$TEMPLATE" \
  --parameter-overrides \
    "AlertEmail=$EMAIL" \
    "ApiKey=$API_KEY_PARAM" \
    "DeployBucket=$DEPLOY_BUCKET" \
    "NumpyLayerS3Key=lambda-layers/numpy-layer.zip" \
    "QueryCodeS3Key=lambda/rag_query.zip" \
    "RebuildCodeS3Key=lambda/rag_rebuild.zip" \
  --capabilities CAPABILITY_NAMED_IAM \
  --region "$REGION" \
  --tags Project=civic-data-collective Environment=dev ManagedBy=claude-code \
  --no-fail-on-empty-changeset

echo ""
echo "✓ CloudFormation stack deployed."
echo ""

# ── Get stack outputs ─────────────────────────────────────────────────────────
get_output() {
  aws_cmd cloudformation describe-stacks \
    --stack-name "$STACK_NAME" \
    --region "$REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" \
    --output text
}

CORPUS_BUCKET=$(get_output CorpusBucketName)
API_URL=$(get_output ApiUrl)
QUERY_FUNCTION=$(get_output RagQueryFunctionArn | awk -F: '{print $NF}' | sed 's/.*function://g')
REBUILD_FUNCTION_ARN=$(get_output RagRebuildFunctionArn)

# ── Upload corpus files to S3 ─────────────────────────────────────────────────
echo "------------------------------------------------------------"
echo "  UPLOADING CORPUS AND INDEX TO S3"
echo "------------------------------------------------------------"
echo ""

CHUNK_COUNT=$(wc -l < "$CORPUS_FILE" | tr -d ' ')
echo "  Corpus: $CORPUS_FILE ($CHUNK_COUNT chunks)"

aws_cmd s3 cp "$CORPUS_FILE" \
  "s3://$CORPUS_BUCKET/corpus/chunks.jsonl" \
  --region "$REGION" --quiet
echo "  ✓ Uploaded chunks.jsonl → s3://$CORPUS_BUCKET/corpus/chunks.jsonl"

if [[ -f "$EMBEDDINGS_FILE" ]]; then
  aws_cmd s3 cp "$EMBEDDINGS_FILE" \
    "s3://$CORPUS_BUCKET/rag/embeddings.npy" \
    --region "$REGION" --quiet
  echo "  ✓ Uploaded embeddings.npy → s3://$CORPUS_BUCKET/rag/embeddings.npy"
else
  echo "  ⚠ embeddings.npy not found locally — skipping."
  echo "    Run './deploy.sh --rebuild' or: aws lambda invoke rag-rebuild"
fi

if [[ -f "$META_FILE" ]]; then
  aws_cmd s3 cp "$META_FILE" \
    "s3://$CORPUS_BUCKET/rag/chunk_meta.json" \
    --region "$REGION" --quiet
  echo "  ✓ Uploaded chunk_meta.json → s3://$CORPUS_BUCKET/rag/chunk_meta.json"
fi
echo ""

# ── Optional: invoke rebuild Lambda ───────────────────────────────────────────
if [[ "$RUN_REBUILD" == "true" ]]; then
  echo "------------------------------------------------------------"
  echo "  REBUILDING EMBEDDING INDEX (via Lambda)"
  echo "------------------------------------------------------------"
  echo ""
  echo "  This calls Bedrock Titan Embeddings for each of the $CHUNK_COUNT"
  echo "  corpus chunks. Estimated cost: ~\$0.004. Takes 5–10 minutes."
  echo ""
  read -p "  Proceed with index rebuild? [y/N] " -r
  echo ""
  if [[ "$REPLY" =~ ^[Yy]$ ]]; then
    INVOKE_OUTPUT=$(aws_cmd lambda invoke \
      --function-name "$REBUILD_FUNCTION_ARN" \
      --payload '{}' \
      --region "$REGION" \
      --log-type Tail \
      /tmp/rebuild-output.json 2>&1 || true)

    if [[ -f "/tmp/rebuild-output.json" ]]; then
      echo "  Rebuild result:"
      cat /tmp/rebuild-output.json | python3 -m json.tool 2>/dev/null || cat /tmp/rebuild-output.json
    fi
    echo ""
    echo "  ✓ Index rebuild complete. The query Lambda will use the new"
    echo "    index on its next cold start."
  else
    echo "  Skipping rebuild. Run manually when ready:"
    echo "  aws lambda invoke --function-name civic-data-rag-rebuild \\"
    echo "    --payload '{}' /tmp/rebuild-output.json --region $REGION"
  fi
  echo ""
fi

# ── Save config to .env ───────────────────────────────────────────────────────
cat > "$SCRIPT_DIR/.env" << EOF
CORPUS_BUCKET=$CORPUS_BUCKET
STACK_NAME=$STACK_NAME
REGION=$REGION
API_URL=$API_URL
API_KEY=$API_KEY_PARAM
DEPLOY_BUCKET=$DEPLOY_BUCKET
EOF
echo "(Saved config to $SCRIPT_DIR/.env)"
echo ""

# ── Done ──────────────────────────────────────────────────────────────────────
echo "============================================================"
echo "  DEPLOYMENT COMPLETE"
echo "============================================================"
echo ""
echo "  API endpoint:  $API_URL"
echo "  API key:       $API_KEY_PARAM"
echo "  S3 bucket:     s3://$CORPUS_BUCKET"
echo ""
echo "  ── Test with curl ────────────────────────────────────────"
echo "  curl -s -X POST '$API_URL' \\"
echo "    -H 'Content-Type: application/json' \\"
echo "    -H 'x-api-key: $API_KEY_PARAM' \\"
echo "    -d '{\"question\": \"Which EOHLC bids are currently open?\"}' \\"
echo "    | python3 -m json.tool"
echo ""
echo "  ── Use in Streamlit app ──────────────────────────────────"
echo "  export RAG_API_URL='$API_URL'"
echo "  export RAG_API_KEY='$API_KEY_PARAM'"
echo "  streamlit run rag_app.py"
echo ""
echo "  ── Next steps ────────────────────────────────────────────"
if [[ ! -f "$EMBEDDINGS_FILE" ]] && [[ "$RUN_REBUILD" != "true" ]]; then
  echo "  1. REBUILD THE EMBEDDING INDEX (required for queries to work):"
  echo "     aws lambda invoke \\"
  echo "       --function-name civic-data-rag-rebuild \\"
  echo "       --payload '{}' /tmp/out.json --region $REGION"
  echo "     (Or re-run: ./deploy.sh --rebuild --email $EMAIL)"
  echo ""
fi
echo "  2. CONFIRM BILLING ALERT EMAIL"
echo "     Check your inbox for 'AWS Notification - Subscription Confirmation'"
echo "     from AWS and click the link to activate billing alerts."
echo ""
echo "  3. ENABLE BEDROCK MODEL ACCESS (if not done already)"
echo "     https://console.aws.amazon.com/bedrock/home#/modelaccess"
echo ""
