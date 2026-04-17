# Site Setup — civicdatacollective.org (and .com)

This document covers the full infrastructure setup for hosting the Civic Data Collective
website on AWS, including DNS, SSL, S3, and CloudFront.

---

## Overview

```
civicdatacollective.com  →  CloudFront (301 redirect to .org)
civicdatacollective.org  →  CloudFront  →  S3 (private bucket)
www.civicdatacollective.org  →  CloudFront (301 redirect to apex)
```

**Tech stack:**
- **DNS:** AWS Route 53 (2 hosted zones)
- **CDN/HTTPS:** AWS CloudFront (2 distributions)
- **Origin:** AWS S3 (private bucket, accessed via CloudFront OAC)
- **SSL:** AWS ACM wildcard certs (both domains, us-east-1 only)
- **Redirects:** CloudFront Functions (serverless JS, ~1ms latency)

---

## Step 1 — Create Route 53 Hosted Zones

In the AWS Console → Route 53 → Hosted Zones → Create hosted zone:

1. **Domain:** `civicdatacollective.org` → Type: Public → Create
2. **Domain:** `civicdatacollective.com` → Type: Public → Create

After creating each zone, Route 53 will assign 4 name server (NS) records.
**Copy these NS values** — you'll need them for Step 2.

Example NS values (yours will differ):
```
ns-123.awsdns-45.com
ns-678.awsdns-01.net
ns-234.awsdns-56.org
ns-890.awsdns-78.co.uk
```

---

## Step 2 — Update Namecheap NS Records

Log in to Namecheap → Domain List → Manage each domain.

For **both** domains (repeat for .com and .org):

1. Click **Domain** tab → **Nameservers**
2. Change dropdown from "Namecheap BasicDNS" → **"Custom DNS"**
3. Enter the 4 NS values from Route 53 for that domain
4. Save changes

> **Propagation time:** NS changes typically take 1–48 hours to propagate globally.
> You can verify with: `dig NS civicdatacollective.org`

---

## Step 3 — Request ACM Wildcard SSL Certificates

> **Critical:** ACM certs for CloudFront MUST be requested in **us-east-1** (N. Virginia),
> regardless of where your other resources are. CloudFront only reads ACM certs from us-east-1.

In the AWS Console → switch region to **us-east-1** → Certificate Manager → Request:

### Certificate 1 (for .org)

1. Request a public certificate
2. Domain names:
   - `civicdatacollective.org`
   - `*.civicdatacollective.org`
3. Validation method: **DNS validation** (recommended)
4. Click Request

AWS will show two CNAME records to add to Route 53. Click
**"Create records in Route 53"** — this adds them automatically.

### Certificate 2 (for .com)

Repeat the same process with:
- `civicdatacollective.com`
- `*.civicdatacollective.com`

> Certificates will show "Pending validation" until the CNAME records propagate.
> Once DNS validates (usually 5–30 minutes after NS propagation), status changes to "Issued".

---

## Step 4 — Create S3 Bucket (for .org site files)

In the AWS Console → S3 → Create bucket:

- **Bucket name:** `civicdatacollective-org-site` (or similar)
- **Region:** us-east-1 (or your preferred region)
- **Block all public access:** ✅ ON (leave blocked — CloudFront OAC handles access)
- Create bucket

Upload site files after completing CloudFront setup (Step 5).

---

## Step 5 — Create CloudFront Distribution for .org

### 5a — Create the distribution

CloudFront → Create distribution:

| Setting | Value |
|---------|-------|
| Origin domain | Select your S3 bucket (`civicdatacollective-org-site`) |
| Origin access | **Origin access control settings (recommended)** |
| Create new OAC | Name: `civicdatacollective-org-oac`, Sign requests: Yes |
| Viewer protocol policy | Redirect HTTP to HTTPS |
| Allowed HTTP methods | GET, HEAD |
| Cache policy | CachingOptimized |
| Compress objects | Yes |
| Price class | Use all edge locations (or North America/Europe to save cost) |
| Alternate domain names (CNAMEs) | `civicdatacollective.org`, `www.civicdatacollective.org` |
| Custom SSL certificate | Select the *.civicdatacollective.org cert from ACM |
| Default root object | `index.html` |

### 5b — Update S3 bucket policy

After creating the distribution, CloudFront will display a banner:
**"You must update the S3 bucket policy."**

Click the link to copy the generated policy, then go to:
S3 → your bucket → Permissions → Bucket policy → paste and save.

The policy will look like:
```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "AllowCloudFrontServicePrincipal",
      "Effect": "Allow",
      "Principal": {
        "Service": "cloudfront.amazonaws.com"
      },
      "Action": "s3:GetObject",
      "Resource": "arn:aws:s3:::civicdatacollective-org-site/*",
      "Condition": {
        "StringEquals": {
          "AWS:SourceArn": "arn:aws:cloudfront::ACCOUNT_ID:distribution/DISTRIBUTION_ID"
        }
      }
    }
  ]
}
```

### 5c — Add www → apex redirect (CloudFront Function)

To redirect `www.civicdatacollective.org` → `civicdatacollective.org`:

CloudFront → Functions → Create function:

**Name:** `redirect-www-to-apex`

**Code:**
```javascript
function handler(event) {
  var request = event.request;
  var host = request.headers.host ? request.headers.host.value : '';
  if (host.startsWith('www.')) {
    return {
      statusCode: 301,
      statusDescription: 'Moved Permanently',
      headers: {
        'location': { value: 'https://' + host.slice(4) + request.uri }
      }
    };
  }
  return request;
}
```

1. Save → Publish
2. In the .org CloudFront distribution → Behaviors → Default → Edit
3. Function associations → Viewer request → select `redirect-www-to-apex`
4. Save

---

## Step 6 — Create CloudFront Distribution for .com (redirect)

This distribution serves no content — it only redirects to .org.

### 6a — Create the distribution

CloudFront → Create distribution:

| Setting | Value |
|---------|-------|
| Origin domain | Use any valid origin (e.g., same S3 bucket — it won't serve content) |
| Viewer protocol policy | Redirect HTTP to HTTPS |
| Alternate domain names | `civicdatacollective.com`, `www.civicdatacollective.com` |
| Custom SSL certificate | Select the *.civicdatacollective.com cert from ACM |
| Default root object | `index.html` |

### 6b — Add .com → .org redirect (CloudFront Function)

CloudFront → Functions → Create function:

**Name:** `redirect-com-to-org`

**Code:**
```javascript
function handler(event) {
  var request = event.request;
  var host = request.headers.host ? request.headers.host.value : '';
  var newHost = host.replace('civicdatacollective.com', 'civicdatacollective.org')
                    .replace(/^www\./, '');
  return {
    statusCode: 301,
    statusDescription: 'Moved Permanently',
    headers: {
      'location': { value: 'https://' + newHost + request.uri }
    }
  };
}
```

1. Save → Publish
2. In the .com CloudFront distribution → Behaviors → Default → Edit
3. Function associations → Viewer request → select `redirect-com-to-org`
4. Save

---

## Step 7 — Create Route 53 DNS Records

### For .org

Route 53 → Hosted zone: `civicdatacollective.org` → Create records:

**Apex A record (IPv4):**
- Record name: _(leave blank for apex)_
- Record type: **A**
- Alias: Yes
- Route traffic to: **Alias to CloudFront distribution**
- Select .org CloudFront distribution
- Create

**Apex AAAA record (IPv6):**
- Same as above but type: **AAAA**

**www CNAME (or alias):**
- Record name: `www`
- Record type: **A** (alias)
- Alias to CloudFront distribution → same .org distribution
- Create

### For .com

Route 53 → Hosted zone: `civicdatacollective.com` → Create records:

Same pattern as .org but point to the .com CloudFront distribution:
- Apex **A** alias → .com CloudFront distribution
- Apex **AAAA** alias → .com CloudFront distribution
- `www` **A** alias → .com CloudFront distribution

---

## Step 8 — Upload Site Files

Once the distribution is deployed (status: Enabled), upload the site:

```bash
# From the project root
aws s3 sync site/ s3://civicdatacollective-org-site/ \
  --exclude ".DS_Store" \
  --exclude "*.md"
```

Then invalidate the CloudFront cache:

```bash
aws cloudfront create-invalidation \
  --distribution-id YOUR_DISTRIBUTION_ID \
  --paths "/*"
```

> Find your distribution ID in the CloudFront console or:
> `aws cloudfront list-distributions --query 'DistributionList.Items[*].[Id,DomainName]' --output table`

---

## Step 9 — Verify

Once DNS propagates (~15 minutes to a few hours):

```bash
# Check apex resolves
curl -I https://civicdatacollective.org

# Check www redirects to apex
curl -I https://www.civicdatacollective.org

# Check .com redirects to .org
curl -I https://civicdatacollective.com
curl -I https://www.civicdatacollective.com
```

All .com and www URLs should return `301 Moved Permanently` with a
`Location: https://civicdatacollective.org` header.

---

## AWS Resources Created (summary)

| Resource | Name/ID | Notes |
|----------|---------|-------|
| Route 53 hosted zone | civicdatacollective.org | 4 NS records to add to Namecheap |
| Route 53 hosted zone | civicdatacollective.com | 4 NS records to add to Namecheap |
| ACM certificate | *.civicdatacollective.org | Must be in us-east-1 |
| ACM certificate | *.civicdatacollective.com | Must be in us-east-1 |
| S3 bucket | civicdatacollective-org-site | Private, OAC access only |
| CloudFront distribution | (ID assigned) | .org — serves site from S3 |
| CloudFront distribution | (ID assigned) | .com — redirects to .org |
| CloudFront Function | redirect-www-to-apex | www → apex for .org |
| CloudFront Function | redirect-com-to-org | .com → .org redirect |
| OAC | civicdatacollective-org-oac | CloudFront → S3 private access |

---

## Estimated AWS costs (at low traffic)

| Service | Estimated monthly cost |
|---------|----------------------|
| Route 53 (2 hosted zones) | ~$1.00 ($0.50/zone) |
| CloudFront (2 distributions, low traffic) | < $1.00 |
| S3 (static files, <100 MB) | < $0.01 |
| ACM certificates | Free |
| **Total** | **~$1–2/month** |

Route 53 query charges are $0.40/million queries — negligible at this traffic level.
