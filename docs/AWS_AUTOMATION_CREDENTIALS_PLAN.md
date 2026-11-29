# AWS Automation Credentials — Dedicated IAM User (Option 1)

**Status:** implemented 2026-07-23. IAM user `civic-data-collective-automation`
created, scoped inline policy attached, access key stored as the
`civic-data-automation` profile in `~/.aws/credentials`, both plists
updated and reloaded. Tested end-to-end: S3 sync and Bedrock embedding
both confirmed working with the new credential, zero interactive login.
**Context:** written 2026-07-23 after `commbuys-daily`/`commbuys-fullsync`
failed 3 days in a row (2026-07-21 through 2026-07-23) because the AWS SSO
session backing them had expired and there's no way for a headless launchd
job to refresh it.

## The problem

The scheduled pipeline (`commbuys-daily`, `commbuys-fullsync` launchd
agents) authenticates to AWS via the `housing-prototype` SSO profile — the
same profile used for interactive work. AWS SSO sessions are short-lived
and refreshing one requires a browser-based login. A 7am unattended job has
no way to do that, so every time the session has expired by 7am, the
pipeline's AWS-dependent steps fail. `sync_to_s3.py` currently throws an
unhandled traceback on this (being fixed separately, see git log for
`fix(sync): don't let S3 sync failures crash the whole daily workflow`) —
but graceful failure just means "sync skipped," not "sync happens." The
underlying auth problem needs a real fix.

## Proposed fix

Create a dedicated IAM user used **only** by the automated pipeline, with
a long-lived access key (works headlessly) instead of SSO (interactive
only). This is additive, not a replacement — `housing-prototype` SSO stays
exactly as-is for your own interactive use (`aws sso login`, manual
`sync_site_to_s3.sh` runs, `aws/rag-stack/deploy.sh`, etc.). Only the
launchd-scheduled jobs switch credentials.

### Exact scope needed (verified by reading the scripts, not assumed)

The automated pipeline (`commbuys_daily.sh` → `sync_to_s3.py`,
`embed_corpus.py`, `upload_corpus.py`) touches exactly:

1. **S3 bucket `civic-data-rag-corpus-311330778203`** — read/write/list.
   Used by `sync_to_s3.py --data-only` and `upload_corpus.py`.
2. **Bedrock model `amazon.titan-embed-text-v2:0` in `us-east-1`** —
   `bedrock:InvokeModel` only. Used by `embed_corpus.py`.
3. **`sts:GetCallerIdentity`** — `sync_to_s3.py`'s `resolve_bucket()`
   derives the bucket name from the caller's account ID at runtime, so
   this is needed even though it looks unrelated to S3 access.

**Explicitly NOT needed:** the website bucket (`civicdatacollective-org-site`),
CloudFront, the Lambda deploy bucket (`civic-data-rag-deploy-311330778203-us-east-1`),
or any other AWS service. Those are only touched by scripts you run
manually (`sync_site_to_s3.sh`, `aws/rag-stack/deploy.sh`), which keep
using your interactive SSO login. Account: `311330778203`, region:
`us-east-1` throughout.

### Implementation steps

1. Create IAM user `civic-data-collective-automation` — no console access,
   access-key auth only.
2. Attach an inline policy scoped to exactly the 3 permissions above, on
   exact resource ARNs (not `*`, not account-wide).
3. Generate an access key pair for the user.
4. Store the credentials as a **new, separate** AWS CLI profile (e.g.
   `[civic-data-automation]` in `~/.aws/credentials`) — never in the repo,
   never inline in a plist file, never mixed into the `housing-prototype`
   profile.
5. Update the `org.civicdatacollective.commbuys-daily.plist` and
   `org.civicdatacollective.commbuys-fullsync.plist` launchd plists'
   `EnvironmentVariables` to set `AWS_PROFILE=civic-data-automation`.
   Only these two — `commbuys-poll-tier2` and `maleg-weekly` never touch
   AWS and don't need this.
6. Reload both plists (`launchctl bootout` + `bootstrap`) so the env
   change takes effect.
7. Test: `aws sts get-caller-identity --profile civic-data-automation`,
   then a `--dry-run` of `commbuys_daily.sh`, then a real
   `launchctl kickstart`, confirming S3 sync and embedding both succeed
   with zero interactive login.
8. Update CLAUDE.md/HANDOFF.md to document that scheduled jobs use the
   dedicated automation credential, distinct from the interactive SSO
   profile — so this doesn't get rediscovered as a mystery later.

### Trade-offs

- Long-lived access keys are a weaker security posture than SSO's
  short-lived tokens. Mitigated by scoping to exactly 2 resources (one S3
  bucket, one Bedrock model) and never committing the key anywhere.
- Long-lived keys don't auto-rotate. Worth a periodic manual rotation
  (e.g. every 90–180 days) — flagging this as a followup, not doing it as
  part of this change.
- The $5 Bedrock spend cap / CloudWatch alarm (CLAUDE.md guardrail) is
  account-level spend, not tied to a specific IAM principal, so it keeps
  applying regardless of which credential calls Bedrock — worth a quick
  sanity check during implementation that the alarm isn't scoped to a
  specific role ARN, since that would silently stop covering the new user.
- Doesn't touch your personal SSO setup — `aws sso login --profile
  housing-prototype` keeps working exactly as before for everything else.

---

## Prompt to execute this

Paste the following to Claude Code (this session or a fresh one — it's
self-contained) when ready to implement:

> Implement the AWS automation credentials plan in
> `docs/AWS_AUTOMATION_CREDENTIALS_PLAN.md` in this repo. Read that file
> first for full context — don't ask me to re-explain it.
>
> You are pre-authorized to: create the IAM user, attach the scoped inline
> policy, generate an access key, write it to a new named profile in
> `~/.aws/credentials`, and modify the two named launchd plists. Don't
> pause for confirmation on those specific actions — I've already decided
> on this approach by handing you this prompt.
>
> Steps:
> 1. Confirm the current AWS SSO session is valid
>    (`aws sts get-caller-identity --profile housing-prototype`). If it's
>    expired, stop and tell me to run
>    `aws sso login --profile housing-prototype` — you can't complete an
>    interactive browser login yourself, this is the one step that
>    genuinely needs me.
> 2. Create the IAM user, policy, and access key via the AWS CLI using
>    that session, following the exact scope in the plan doc (don't
>    broaden it "to be safe" — the doc's scope was verified against the
>    actual scripts).
> 3. Store the new credentials in `~/.aws/credentials` under a profile
>    named `civic-data-automation`. Do not print the secret access key
>    in your chat response or any log — write it straight to the file.
> 4. Update `EnvironmentVariables` in
>    `~/Library/LaunchAgents/org.civicdatacollective.commbuys-daily.plist`
>    and `org.civicdatacollective.commbuys-fullsync.plist` to set
>    `AWS_PROFILE=civic-data-automation`. Reload both agents.
> 5. Test end-to-end: verify the new profile authenticates, then manually
>    kick off `commbuys-daily` and confirm the S3 sync and RAG embedding
>    steps both succeed using the new credential with no interactive
>    login involved. Report the results — don't just assume success from
>    the plists updating cleanly.
> 6. Update CLAUDE.md and HANDOFF.md to document the new credential setup
>    per step 8 of the plan.
> 7. Report a summary of what was created (user name, policy scope, which
>    plists changed) — but never the secret key value itself.
>
> If anything about the exact bucket name, model ID, or account ID looks
> different from the plan doc when you check current state, stop and tell
> me rather than proceeding on a guess.
