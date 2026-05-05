# Production Subscription Incident - 2026-05-05

## Scope

Investigate production subscription failures reported from the Pryv app:

- a Stripe-subscribed account saw `Generation failed. Please retry.`
- an Apple subscription did not appear on the account

All identifiers below are intentionally redacted.

## Findings

### Stripe subscribed account

Production Stripe has one active subscription. Pinata has the matching stored
subscription record:

- provider: `stripe`
- status: `active`
- tier: `basic`
- customer: `cus_UJ3hsY...UDIo`
- subscription: `sub_1TKRa80w...sOj5nv`
- user: `28f2407cd47f...8c9c7c`

The same user has recent completed prompt jobs. The observed failed prompt jobs
are not entitlement failures; they are upstream generation failures:

- `UPSTREAM_GENERATION_FAILED`: `Connection error.`
- `UPSTREAM_GENERATION_FAILED`: `peer closed connection without sending complete message body (incomplete chunked read)`

The Pryv app intentionally converts those upstream details to the user-facing
copy `Generation failed. Please retry.` while retaining the raw error, job ID,
and request ID for recovery/diagnostics.

There was also a real code risk in `/prompt`: after
`check_user_has_active_subscription()` synced subscription state, the route still
used the already-loaded `user["tier"]` to choose the spend cap. A stale user
record with `tier: "free"` could incorrectly apply the free cap to an active
subscriber on that request.

### Apple subscription account

Before remediation, production `/apple-iap/verify` returned:

```json
{"error":"Apple IAP not enabled"}
```

with HTTP `503`. After deploying the backend/config changes, the same malformed
request now returns:

```json
{"error":"signedTransaction is required"}
```

with HTTP `400`, which confirms Apple IAP verification is enabled and the route
is enforcing the normal purchase-verification contract.

Pinata has one Apple subscription record:

- provider: `apple`
- status: `expired`
- tier before refresh: `basic`
- user: `efadd3321f1b...9e28fd`
- app account token: `8daa5798...1908`
- user record tier: `free`
- Apple IAP event files: `0`

The stored Apple `current_period_end` value was
`1774939335000000`, which is out of millisecond range. Dividing by `1000`
gives `2026-03-31T06:42:15Z`, matching the stored expiration date shape. This
means Apple entitlement timestamp units were not normalized consistently before
persistence.

After production Apple IAP was enabled, the existing Apple record was refreshed
against Apple using its stored transaction identifiers. Apple returned an
expired entitlement:

- status after refresh: `expired`
- tier after refresh: `pro`
- user record tier remains: `free`
- `has_subscription`: `false`

After the persistence timestamp fix was deployed, the Apple subscription record
was repaired in Pinata:

- `current_period_start`: `1774984845000`
- `current_period_end`: `1775071245000`
- `expires_at`: `1775071245000`
- user record tier remains: `free`
- `has_subscription`: `false`

So the backend is no longer blocked by disabled Apple IAP, but this stored Apple
entitlement is not currently active.

## Code Remediation

- `app.py`: `/prompt` now uses the tier returned by the verified subscription
  status when choosing the spend cap, then updates the in-memory user tier for
  the rest of the request.
- `apple_iap.py`: Apple entitlement date fields now normalize seconds,
  milliseconds, microseconds, and nanoseconds to epoch milliseconds. Apple root
  certificate loading also falls back to the bundled public Apple root certs
  when the configured runtime secret directory is absent.
- `pinata.py`: subscription persistence now normalizes provider epoch fields at
  the storage boundary, preserving Stripe seconds conversion while accepting
  Apple millisecond/microsecond inputs. It also updates `user.tier` only for
  statuses that carry entitlement and resets inactive subscriptions to `free`.
- `deploy.sh`: the local dotenv path used by deployment helpers is now
  overrideable for tests, and the deploy propagation tests explicitly cover
  Apple IAP runtime flags.
- `tests/test_prompt_job_recovery_contract.py`: regression test for an active
  paid subscription with a stale free user tier.
- `tests/test_apple_iap_verify.py`: regression tests for Apple timestamp unit
  normalization and bundled root certificate fallback.
- `tests/test_deploy_env_propagation.py`: regression test proving Apple IAP
  production settings are propagated into the encrypted runtime secret bundle.
- `tests/test_pinata_subscription_persistence.py`: regression tests for Apple
  millisecond persistence, Stripe second-to-millisecond conversion, and expired
  Apple entitlement tier reset.
- `scripts/nitro/preflight_subscription_remediation.py`: non-secret operator
  preflight for Apple IAP readiness and Nitro deploy prerequisites.
- `tests/test_subscription_remediation_preflight.py`: regression tests for the
  preflight pass/fail behavior and secret redaction.
- `../pryv-app/__tests__/promptFailure.test.ts`: regression test proving the
  app preserves raw upstream prompt failure details while showing generic user
  copy.

Validation:

```bash
PYTHONPATH=. .venv/bin/pytest tests/test_pinata_subscription_persistence.py tests/test_subscription_remediation_preflight.py tests/test_deploy_env_propagation.py tests/test_apple_iap_verify.py tests/test_prompt_job_recovery_contract.py
npx jest --watchAll=false __tests__/promptFailure.test.ts __tests__/pendingPromptRequests.test.ts __tests__/useChat.stop.test.tsx
```

Results:

- Pryv TEE: `45 passed`.
- Pryv app: `16 passed`.

## Deploy Configuration Evidence

The Nitro deploy path fetches the runtime secret bundle, overlays values from
local `.env`, validates the bundle, encrypts it for in-enclave decrypt, and
uploads the bundle plus a remote `local-dotenv.env`.

The initial local production deploy inputs were not ready for Apple restore:

- `APPLE_IAP_ENABLED=false`
- `APPLE_ENV_DEFAULT=Sandbox`
- Apple issuer/key/bundle/app/private-key values are present
- Apple notifications are enabled

Because `.env` is overlaid into the runtime bundle, deploying with those two
Apple flags would keep `/apple-iap/verify` disabled or sandbox-bound.

The local ignored `.env` has now been prepared for the next production deploy:

- `APPLE_IAP_ENABLED=true`
- `APPLE_ENV_DEFAULT=Production`
- `APPLE_ROOT_CERT_DIR=apple-secrets/root_certs`
- `validate_apple_iap_configuration()` returns no errors
- `load_root_certificates()` loads three Apple root certificates
- `scripts/nitro/preflight_subscription_remediation.py --check-aws` reports the
  Apple IAP section as ready without printing secret values

## Required Production Actions

1. Deploy the backend code changes. Done on 2026-05-05.
2. Enable Apple IAP in production configuration:
   - `APPLE_IAP_ENABLED=true`
   - `APPLE_ENV_DEFAULT=Production`
   - `APPLE_ROOT_CERT_DIR=apple-secrets/root_certs` or a materialized secret
     directory containing Apple root certificates
   - valid `APPLE_ISSUER_ID`, `APPLE_KEY_ID`, `APPLE_BUNDLE_ID`, `APPLE_APP_ID`
   - valid private key file path/content for the App Store Server API
   Done on 2026-05-05.
3. Configure App Store Server Notifications for the production app and ensure
   `/apple-iap/notifications` receives and persists events.
4. Re-restore or reverify the Apple purchase from the intended Pryv account
   after Apple IAP is enabled. Do not manually attach it to a different account
   unless the App Store transaction and `appAccountToken` prove that binding.
5. Monitor prompt jobs for additional `UPSTREAM_GENERATION_FAILED` events after
   deployment. If they continue, the next remediation is provider transport
   observability/retry tuning, not subscription entitlement repair.

## Deployment Evidence

The Nitro deploy completed successfully on 2026-05-05. A follow-up tier-fix
release was deployed as `20260505205002-481da9d-tierfix`:

- EIF built and measured successfully.
- Live health check passed for `https://api.pryv.ai/health/presidio`.
- `POST https://api.pryv.ai/apple-iap/verify` with `{}` now returns HTTP `400`
  and `signedTransaction is required`, not HTTP `503`.
- `POST https://api.pryv.ai/apple-iap/notifications` with `{}` now returns HTTP
  `400` and `signedPayload is required`, confirming the notification route is
  enabled.
- `GET https://api.pryv.ai/stripe/prices` still returns configured `basic` and
  `pro` tiers.
- Production Pinata Apple record timestamp repair completed:
  `current_period_end` changed from `1775071245000000` to `1775071245000` while
  the user tier remained `free`.

Temporary EC2 Instance Connect SSH material used for deployment was removed from
`/tmp` after the deploy.

## Remaining Apple Account Step

The production backend can now verify Apple purchases, and the existing Pinata
Apple subscription record has been refreshed from Apple as expired and repaired
to millisecond timestamps. There were zero stored Apple notification events at
the time of investigation. If the user still has an active Apple subscription
under a different App Store/Pryv account binding, the intended Pryv account must
restore/reverify the purchase from the app so the backend receives a fresh
signed transaction and binds it to that account's `appAccountToken`.
