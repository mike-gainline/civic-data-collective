#!/bin/bash
# =============================================================================
# sync_site_to_s3.sh — Sync the public website to S3
# =============================================================================
#
# Uploads the site/ directory to the S3 website bucket and optionally
# invalidates the CloudFront cache so changes appear immediately.
#
# Prerequisites:
#   - AWS SSO session active: aws sso login --profile housing-prototype
#   - S3 bucket configured for static website hosting
#
# Usage:
#   ./sync_site_to_s3.sh                        # sync site, invalidate cache
#   ./sync_site_to_s3.sh --dry-run              # show what would change
#   ./sync_site_to_s3.sh --profile PROFILE      # AWS profile override
#   ./sync_site_to_s3.sh --no-invalidate        # skip CloudFront invalidation
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AWS_PROFILE="${AWS_PROFILE:-housing-prototype}"
DRY_RUN=false
INVALIDATE=true

while [[ $# -gt 0 ]]; do
  case $1 in
    --dry-run)        DRY_RUN=true;        shift ;;
    --no-invalidate)  INVALIDATE=false;    shift ;;
    --profile)        AWS_PROFILE="$2";    shift 2 ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
done

# ── Detect site bucket ────────────────────────────────────────────────────────
# The site bucket follows a standard naming convention. If it doesn't exist yet,
# create it and configure it for static website hosting first.
ACCOUNT_ID=$(AWS_PROFILE="$AWS_PROFILE" aws sts get-caller-identity --query Account --output text 2>/dev/null || echo "")
if [[ -z "$ACCOUNT_ID" ]]; then
  echo "ERROR: Could not get AWS account ID. Run: aws sso login --profile $AWS_PROFILE"
  exit 1
fi

SITE_BUCKET="civicdatacollective-org-site"

echo ""
echo "============================================================"
echo "  Civic Data Collective — Site Sync"
echo "============================================================"
echo ""
echo "  Profile:  $AWS_PROFILE"
echo "  Bucket:   s3://$SITE_BUCKET"
echo "  Source:   $SCRIPT_DIR/site/"
echo "  Dry run:  $DRY_RUN"
echo ""

# ── Check bucket exists ───────────────────────────────────────────────────────
if ! AWS_PROFILE="$AWS_PROFILE" aws s3 ls "s3://$SITE_BUCKET" > /dev/null 2>&1; then
  echo "ERROR: Bucket s3://$SITE_BUCKET does not exist or is not accessible."
  echo ""
  echo "To create it:"
  echo "  aws s3 mb s3://$SITE_BUCKET --profile $AWS_PROFILE"
  echo "  aws s3 website s3://$SITE_BUCKET --index-document index.html --error-document index.html --profile $AWS_PROFILE"
  echo ""
  echo "Then set a bucket policy for public read access and re-run this script."
  exit 1
fi

# ── Sync site files ───────────────────────────────────────────────────────────
DRY_RUN_FLAG=""
if [[ "$DRY_RUN" == "true" ]]; then
  DRY_RUN_FLAG="--dryrun"
fi

echo "Syncing site/ → s3://$SITE_BUCKET/ ..."
# Pass 1: HTML files — explicit content-type (--exclude "*" makes --include restrictive)
AWS_PROFILE="$AWS_PROFILE" aws s3 sync \
  "$SCRIPT_DIR/site/" \
  "s3://$SITE_BUCKET/" \
  $DRY_RUN_FLAG \
  --delete \
  --exclude "*" \
  --include "*.html" \
  --cache-control "max-age=3600" \
  --content-type "text/html"

# Pass 2: CSS — explicit content-type to ensure correct MIME
AWS_PROFILE="$AWS_PROFILE" aws s3 sync \
  "$SCRIPT_DIR/site/" \
  "s3://$SITE_BUCKET/" \
  $DRY_RUN_FLAG \
  --exclude "*" \
  --include "*.css" \
  --cache-control "max-age=3600" \
  --content-type "text/css"

# Pass 3: everything else — let AWS auto-detect MIME type
AWS_PROFILE="$AWS_PROFILE" aws s3 sync \
  "$SCRIPT_DIR/site/" \
  "s3://$SITE_BUCKET/" \
  $DRY_RUN_FLAG \
  --delete \
  --exclude "*.DS_Store" \
  --exclude ".gitignore" \
  --exclude "*.html" \
  --exclude "*.css"

echo "Site sync complete."

# ── CloudFront invalidation ───────────────────────────────────────────────────
if [[ "$INVALIDATE" == "true" ]] && [[ "$DRY_RUN" == "false" ]]; then
  # Look up all CloudFront distributions for this bucket (origin name includes region variant)
  CF_DIST_IDS=$(AWS_PROFILE="$AWS_PROFILE" aws cloudfront list-distributions \
    --query "DistributionList.Items[?contains(Origins.Items[0].DomainName, '${SITE_BUCKET}')].Id" \
    --output text 2>/dev/null || echo "")

  if [[ -n "$CF_DIST_IDS" ]] && [[ "$CF_DIST_IDS" != "None" ]]; then
    for CF_DIST_ID in $CF_DIST_IDS; do
      echo "Invalidating CloudFront distribution $CF_DIST_ID ..."
      AWS_PROFILE="$AWS_PROFILE" aws cloudfront create-invalidation \
        --distribution-id "$CF_DIST_ID" \
        --paths "/*" \
        --query "Invalidation.Id" \
        --output text
    done
    echo "CloudFront invalidation(s) submitted (changes visible within ~1 minute)."
  else
    echo "No CloudFront distribution found for this bucket. Skipping invalidation."
    echo "(If you have a distribution, pass its ID via CF_DIST_ID env var or update this script.)"
  fi
fi

echo ""
echo "Done."
