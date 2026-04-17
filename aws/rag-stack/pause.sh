#!/bin/bash
# =============================================================================
# pause.sh — Review costs and understand what can/cannot be paused
# =============================================================================
#
# This script explains the cost structure of the RAG stack and shows current
# spend. There is no meaningful "pause" action for this architecture:
#
#   - Lambda + API Gateway: Pay-per-invocation. Zero queries = zero cost.
#     No always-on compute. Nothing to pause.
#   - Bedrock (InvokeModel): Pay-per-call. Zero queries = zero cost.
#   - S3 (corpus + index): ~$0.001/month. Not worth pausing.
#   - CloudWatch alarms: ~$0.10/alarm/month. Safety net — leave running.
#
# This is a KEY ADVANTAGE of the Lambda architecture over alternatives:
#   - OpenSearch Serverless: ~$350/month MINIMUM even with zero queries
#   - EC2-hosted API:        ~$8–30/month even with zero queries
#   - This stack:            ~$0.001/month at zero queries
#
# If costs are a concern, use teardown.sh (removes everything, preserves
# local files). Redeploy takes ~5 minutes with deploy.sh.
#
# Usage: ./pause.sh [--profile PROFILE] [--stack-name NAME] [--region REGION]
#
# =============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="$SCRIPT_DIR/.env"
AWS_PROFILE="${AWS_PROFILE:-}"
STACK_NAME="civic-data-rag"
REGION="us-east-1"

if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE" 2>/dev/null || true
fi

while [[ $# -gt 0 ]]; do
  case $1 in
    --profile)    AWS_PROFILE="$2"; shift 2 ;;
    --stack-name) STACK_NAME="$2";  shift 2 ;;
    --region)     REGION="$2";      shift 2 ;;
    *) shift ;;
  esac
done

aws_cmd() {
  if [[ -n "$AWS_PROFILE" ]]; then
    AWS_PROFILE="$AWS_PROFILE" aws "$@"
  else
    aws "$@"
  fi
}

echo ""
echo "============================================================"
echo "  CIVIC DATA RAG STACK — COST STATUS"
echo "============================================================"
echo ""
echo "  Architecture: Lambda + API Gateway + S3 + Bedrock API"
echo ""
echo "  SERVICE                        COST MODEL           STATUS"
echo "  ────────────────────────────────────────────────────────────"
echo "  Lambda (query function)        \$0/invocation*        Pay-per-call"
echo "  API Gateway HTTP API           \$1.00/million req     Pay-per-call"
echo "  Bedrock generation (Llama 8B)  ~\$0.002/query         Pay-per-call"
echo "  Bedrock embeddings (Titan V2)  ~\$0.000004/query      Pay-per-call"
echo "  S3 corpus + index (~5 MB)      ~\$0.001/month         Running"
echo "  CloudWatch billing alarms      ~\$0.20/month          Running"
echo "  SNS email alerts               Free tier              Running"
echo "  ────────────────────────────────────────────────────────────"
echo "  IDLE MONTHLY TOTAL:            ~\$0.20/month"
echo "  PER QUERY:                     ~\$0.002–0.025"
echo ""
echo "  * Lambda: First 1M requests/month free (AWS free tier)"
echo ""
echo "  Compare to alternatives:"
echo "  ─────────────────────────────────────────────────────────────"
echo "  OpenSearch Serverless (Bedrock KB): ~\$350/month minimum"
echo "  EC2 t3.micro always-on:             ~\$8/month"
echo "  This Lambda stack at zero queries:  ~\$0.20/month"
echo ""

# ── Show current Bedrock estimated charges ────────────────────────────────────
echo "------------------------------------------------------------"
echo "  CURRENT BEDROCK SPEND ESTIMATE"
echo "  (billing metrics lag up to 24 hours)"
echo "------------------------------------------------------------"
echo ""

BEDROCK_CHARGE=$(aws_cmd cloudwatch get-metric-statistics \
  --namespace "AWS/Billing" \
  --metric-name "EstimatedCharges" \
  --dimensions "Name=ServiceName,Value=AmazonBedrock" \
  --start-time "$(date -u -v-7d '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || date -u -d '7 days ago' '+%Y-%m-%dT%H:%M:%SZ')" \
  --end-time "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" \
  --period 86400 \
  --statistics Maximum \
  --region "$REGION" \
  --query 'sort_by(Datapoints, &Timestamp)[-1].Maximum' \
  --output text 2>/dev/null || echo "None")

if [[ "$BEDROCK_CHARGE" == "None" || -z "$BEDROCK_CHARGE" ]]; then
  echo "  Bedrock spend this billing period: \$0.00"
  echo "  (No usage recorded yet, or metric not yet published)"
else
  echo "  Bedrock estimated charges: \$$BEDROCK_CHARGE"
  echo "  Warning threshold:         \$3.00"
  echo "  Hard-stop threshold:       \$5.00"
fi
echo ""

# ── Show API Gateway invocation count ────────────────────────────────────────
if [[ -n "${API_URL:-}" ]]; then
  echo "  API endpoint:  ${API_URL}"
fi
echo ""

# ── Show S3 bucket size ───────────────────────────────────────────────────────
if [[ -n "${CORPUS_BUCKET:-}" ]]; then
  echo "------------------------------------------------------------"
  echo "  S3 CORPUS BUCKET"
  echo "------------------------------------------------------------"
  echo ""
  aws_cmd s3 ls "s3://$CORPUS_BUCKET/" --recursive --human-readable \
    --region "$REGION" 2>/dev/null | \
    awk '{total+=$3; count++} END{printf "  %d objects, total size: %.2f MB\n", count, total/1024/1024}' \
    || echo "  (bucket not accessible)"
  echo ""
fi

# ── Options ───────────────────────────────────────────────────────────────────
echo "------------------------------------------------------------"
echo "  THERE IS NOTHING TO PAUSE"
echo "------------------------------------------------------------"
echo ""
echo "  Lambda and API Gateway are pay-per-invocation with no"
echo "  always-on compute. Idle cost is ~\$0.20/month (alarms only)."
echo ""
echo "  To stop ALL AWS costs (preserves local files):"
echo "    ./teardown.sh"
echo ""
echo "  To check live Bedrock usage:"
echo "    https://console.aws.amazon.com/bedrock/home#/usage"
echo ""
