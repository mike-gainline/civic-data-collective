# Site Maintenance — civicdatacollective.org

Ongoing reference for deploying updates, managing infrastructure, and keeping
the site healthy after the initial setup in `SITE_SETUP.md`.

---

## Deploying Site Updates

### Quick deploy (all changed files)

```bash
cd /Volumes/Gainline-EXT/Code/Github/civic-data-collective

# Sync changed site files to S3
aws s3 sync site/ s3://civicdatacollective-org-site/ \
  --exclude ".DS_Store" \
  --exclude "*.md" \
  --delete

# Invalidate CloudFront cache so changes go live immediately
aws cloudfront create-invalidation \
  --distribution-id YOUR_ORG_DISTRIBUTION_ID \
  --paths "/*"
```

> The `--delete` flag removes files from S3 that no longer exist locally.
> Omit it if you want to keep old files (e.g., archived data downloads).

### Deploy a single file

```bash
aws s3 cp site/index.html s3://civicdatacollective-org-site/index.html

aws cloudfront create-invalidation \
  --distribution-id YOUR_ORG_DISTRIBUTION_ID \
  --paths "/index.html"
```

### Check invalidation status

```bash
aws cloudfront list-invalidations \
  --distribution-id YOUR_ORG_DISTRIBUTION_ID \
  --query 'InvalidationList.Items[0].[Id,Status,CreateTime]' \
  --output table
```

Invalidations typically complete in 30–60 seconds.

---

## Finding Your Distribution IDs

If you don't have your distribution IDs handy:

```bash
aws cloudfront list-distributions \
  --query 'DistributionList.Items[*].[Id,Aliases.Items[0],Status]' \
  --output table
```

Or store them in your shell profile:
```bash
# Add to ~/.zshrc or ~/.bashrc
export CDC_CLOUDFRONT_ORG="DISTRIBUTION_ID_FOR_ORG"
export CDC_CLOUDFRONT_COM="DISTRIBUTION_ID_FOR_COM"
```

Then deploy with:
```bash
aws s3 sync site/ s3://civicdatacollective-org-site/ --exclude ".DS_Store"
aws cloudfront create-invalidation --distribution-id $CDC_CLOUDFRONT_ORG --paths "/*"
```

---

## Adding Data Downloads to the Site

When data files are ready for public download, upload them to a `data/` prefix
in the S3 bucket:

```bash
# Upload a data file
aws s3 cp commbuys_results.csv s3://civicdatacollective-org-site/data/commbuys_results.csv

# Upload quotes file
aws s3 cp commbuys_quotes.csv s3://civicdatacollective-org-site/data/commbuys_quotes.csv
```

Then update the download links in `site/data.html` from `href="#"` to
`href="/data/commbuys_results.csv"`.

For automatic daily data publishing, add an S3 upload step to the cron job
in `TODO.md`:

```bash
# After daily scrape, upload fresh data files
aws s3 cp commbuys_results.csv s3://civicdatacollective-org-site/data/commbuys_results.csv
aws s3 cp commbuys_quotes.csv  s3://civicdatacollective-org-site/data/commbuys_quotes.csv
aws cloudfront create-invalidation \
  --distribution-id $CDC_CLOUDFRONT_ORG \
  --paths "/data/*"
```

---

## SSL Certificate Renewal

ACM certificates renew automatically — no action required.

AWS manages renewals for ACM certs as long as the DNS validation CNAME records
remain in your Route 53 hosted zones. These were added during setup and should
not be deleted.

To confirm auto-renewal is working:
- AWS Console → ACM (in us-east-1) → your certificates
- Status should be **"Issued"** and show a renewal date ~13 months out
- AWS will attempt renewal 60 days before expiry

If a cert shows "Renewal failed":
1. Check that the DNS CNAME validation records are still in Route 53
2. If deleted, re-add them: ACM → certificate → "Create records in Route 53"

---

## Monitoring & Alerts

### CloudFront access logs (optional)

To enable access logging for traffic visibility:

1. CloudFront → your .org distribution → Settings → Edit
2. Standard logging → On
3. S3 bucket → Create a new bucket for logs (e.g., `civicdatacollective-logs`)
4. Prefix: `cloudfront/`
5. Save → wait for next deploy to propagate

Log files are delivered to S3 within a few hours. Athena can be used to query
them if volume grows.

### Simple uptime check (no-cost)

Use a free service like UptimeRobot (uptimerobot.com) to monitor
`https://civicdatacollective.org` every 5 minutes. Email alerts on downtime.

---

## Updating CloudFront Functions

The two CloudFront Functions (redirect logic) rarely need changes, but here's
how to update them if needed:

```bash
# 1. Get the current ETag (required for updates)
aws cloudfront describe-function --name redirect-www-to-apex

# 2. Update the function code (save new code to a .js file first)
aws cloudfront update-function \
  --name redirect-www-to-apex \
  --function-config Comment="",Runtime=cloudfront-js-1.0 \
  --function-code fileb://redirect-www-to-apex.js \
  --if-match ETAG_FROM_STEP_1

# 3. Publish the updated function
aws cloudfront publish-function \
  --name redirect-www-to-apex \
  --if-match ETAG_FROM_UPDATE
```

Or do it in the console: CloudFront → Functions → select function → Edit → Publish.

---

## Route 53 DNS Records

DNS records shouldn't need changes after initial setup. Reference:

| Record | Type | Value |
|--------|------|-------|
| `civicdatacollective.org` | A (alias) | .org CloudFront distribution |
| `civicdatacollective.org` | AAAA (alias) | .org CloudFront distribution |
| `www.civicdatacollective.org` | A (alias) | .org CloudFront distribution |
| `civicdatacollective.com` | A (alias) | .com CloudFront distribution |
| `civicdatacollective.com` | AAAA (alias) | .com CloudFront distribution |
| `www.civicdatacollective.com` | A (alias) | .com CloudFront distribution |
| `_acme-challenge.*` CNAMEs | CNAME | ACM cert validation (auto-added) |

---

## Namecheap Domain Renewals

Both domains are registered at Namecheap. Renew annually to keep them active.

- **civicdatacollective.org** — check expiry in Namecheap dashboard
- **civicdatacollective.com** — check expiry in Namecheap dashboard

> Enable **auto-renew** in Namecheap to avoid accidental expiry.
> Keep payment method current in Namecheap.

After NS records are set to Route 53 (from SITE_SETUP.md Step 2), all DNS
management happens in AWS Route 53 — Namecheap is only for domain registration
and renewal.

---

## Troubleshooting

### Site shows old content after deploy

CloudFront cache hasn't invalidated yet. Run:
```bash
aws cloudfront create-invalidation \
  --distribution-id $CDC_CLOUDFRONT_ORG \
  --paths "/*"
```

### .com doesn't redirect to .org

Check:
1. Namecheap NS records for .com point to Route 53
2. Route 53 .com A records alias to the .com CloudFront distribution
3. .com CloudFront distribution has the `redirect-com-to-org` Function attached

### Certificate shows "Pending validation"

1. Confirm NS records in Namecheap are set to Route 53
2. Confirm the ACM DNS validation CNAME is in the Route 53 hosted zone
3. Wait up to 30 minutes after NS propagation for ACM to validate

Check NS propagation: `dig NS civicdatacollective.org +short`
Should return AWS name servers (ns-*.awsdns-*).

### 403 Forbidden on S3 objects

The S3 bucket policy may not match the CloudFront distribution ID.
Regenerate from CloudFront console → distribution → Origins tab →
click the S3 origin → "Update" to re-trigger the policy prompt.

### S3 sync uploads but files aren't visible

Check the S3 bucket prefix. Files should be at the root of the bucket,
not nested under a subfolder. Verify with:
```bash
aws s3 ls s3://civicdatacollective-org-site/
```

---

## Site File Inventory

| File | Purpose |
|------|---------|
| `site/index.html` | Landing page |
| `site/about.html` | About / mission / roadmap / contact |
| `site/data.html` | Dataset descriptions, data dictionary, download links |
| `site/style.css` | Shared stylesheet (all pages) |

To add a new page: create `site/newpage.html`, add a link in the nav of
all existing pages, then deploy.

---

## AWS CLI Setup (if not already configured)

```bash
# Install AWS CLI
brew install awscli  # macOS

# Configure credentials
aws configure
# Enter: AWS Access Key ID, Secret Access Key, region (us-east-1), output (json)

# Verify
aws sts get-caller-identity
```

IAM user should have permissions for: `s3:*`, `cloudfront:CreateInvalidation`,
`cloudfront:ListDistributions`, `cloudfront:DescribeFunction`,
`cloudfront:UpdateFunction`, `cloudfront:PublishFunction`.
