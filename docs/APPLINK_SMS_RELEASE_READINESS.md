---
cursor:
  subagentId: "bc-fc7ea7cb-c687-5b67-878a-e516d9d38b6b"
---

# AppLink SMS release readiness

Verdict: **API DEPLOYED. NO SMS SENT.**

Production is image `sha256:01e74fa6869971e5ef6bcf67f7cd75d0a74b7b470a3c2b11ed649867df16486e` and Alembic `0041_mobile_carrier_stop` only. `0037`, `0038`, and `0039` are not applied. No MT, MO, reply, or DLR was sent: production has no consented recipient, and the per-part SMS price is not confirmed. The latest run is the section "Carrier STOP after 6:28 PM Asia/Dhaka on 9 December 2026". Earlier sections record the checks that led there.

Checked again at about 2:26 AM Asia/Dhaka on 9 December 2026, from commit `f2a1c8d`. The behavior change in this note is commit `b35fbbb`. Subscription, OTP, billing, financial alerts, USSD, CaaS, RDS, and the financial engine were not expanded. Nothing was pushed.

## Milestone recheck at about 2:55 AM Asia/Dhaka on 9 December 2026

No code, migration, or deploy. The milestone is one real SMS on a handset. It was not sent.

Session Manager command `b44495f1-c9e8-4267-b477-a834d6da5f33` on `i-03d3a54237b893c02` printed `54.206.191.253` from `https://checkip.amazonaws.com`. The same command printed one Caddyfile line, line 7, `format json`. There is no `request>uri delete`. The access log was not opened and Caddy was not reloaded.

Production `alembic_version` is still `0035_merge_apparel`. Counts, with no address returned: `mobile.applink_subscription` 0, `mobile.applink_sms_log` 0, `mobile.applink_alert` 0, `mobile.applink_delivery_report` 0. There is no `REGISTERED` or `TRIAL` row and no stored consent. No recipient is named. No per-SMS charge is stored. The BDT 1.39 daily figure is the subscription plan in this branch, not an SMS unit price, and it is not on a production row.

Backup branch `br-green-hall-bisoamu1` (`orderfit-backup-20261208`) is still `ready`, parent `br-odd-mountain-bitcs98e`, `written_data_bytes` 0. Snapshot `snap-polished-rain-bimt2m1i` is still present. Neither was deleted.

The financial engine was not edited after the run that finished at 2:36 AM Asia/Dhaka: `492 passed` in 669.96 seconds for `tests/engine` and `tests/test_engine_compute.py`. That run still applies. It was not repeated.

The live MT is not possible on the current process. The database is `0035`, so `0036` is absent, and there is no consented subscriber. The prepared call, not executed, is `POST /api/v1/applink/alerts/sms` with a new `Idempotency-Key` and `X-Business-Id` only after both exist. A missing row stops at 409 `SUBSCRIBER_NOT_CONSENTED` and does not call the carrier. Do not call `api.applink.com.bd` directly.

This note reuses [docs/APPLINK_COMPLETE_RELEASE_READINESS.md](APPLINK_COMPLETE_RELEASE_READINESS.md). Subscription development, OTP, pricing, account linking, USSD, CaaS, and RDS stay paused.

## Contracts

Confirmed from `.agents/skills/applink/references/02-sms.md`, `07-callbacks.md`, and `node tools/applink.mjs show` for `sms-send`, `sms-mo`, and `sms-dlr`.

| Flow | Direction | Contract in this branch |
| --- | --- | --- |
| MT | App to handset | `POST https://api.applink.com.bd/sms/send`. Body is JSON `version` `1.0`, `applicationId`, `password`, `message`, and `destinationAddresses` as an array. Direct SMS sets `deliveryStatusRequest` to `1` and omits `sourceAddress`. `S1000` on the request and the single destination is acceptance only when the echoed address equals the consented subscriber. The same `S1000` with an address that cannot be confirmed is `UNKNOWN`, not a rejection, and it is not sent again. Both a safe `requestId` and a safe `messageId` are stored. The correlator remains `requestId`. |
| MO | Handset to app | AppLink `POST`s `version`, `applicationId`, `sourceAddress`, `message`, `requestId`, and `encoding`. OrderFit dedupes on `requestId`. `STOP`, `UNSUB`, and `OFF` record a local opt-out and an MO event. `STATUS` from a reply address records an MO event and can send the existing status reply. Any other text is acknowledged and not stored. |
| DLR | Platform to app | AppLink `POST`s `destinationAddress`, `timeStamp`, `requestId`, and `deliveryStatus`. There is no `applicationId` in the published payload. OrderFit accepts `DELIVERED`, `EXPIRED`, `DELETED`, `UNDELIVERABLE`, `ACCEPTED`, `UNKNOWN`, `REJECTED`, and the short forms `DELIVRD`, `UNDELIV`, `ACCEPTD`, `REJECTD`. |

The acknowledgement for an accepted or ignored MO or DLR is HTTP 200 and `{"statusCode":"S1000","statusDetail":"Success"}`. A storage failure is HTTP 503 and `E1603`. The callback notes say a 4xx or 5xx makes the platform retry, and they also say not to assume a 5xx is retried for that callback type. Retry count, interval, and whether MO and DLR retry independently are unspecified.

`destinationAddresses` is normalised by `to_tel_address` to `tel:` plus digits, with a leading `+` removed. The published SMS sample uses `tel:+880...`. The skill says to send the form without `+`, and to try the `+` form only when the send returns `E1325`.

## E1951

`node tools/applink.mjs code E1951` returns: unknown, not in the published list, retry no, escalate to AppLink support with the `requestId`. It is absent from the SMS send status list and from the delivery-status enum. The `+` retry instruction is written for `E1325`. It does not define `E1951`.

The request IDs named for this evidence are `1120616450566402` and `1120616570597670`. They are not in this checkout, the project store, GitHub code, or GitHub issues. A read of production `mobile.applink_delivery_report`, `mobile.applink_sms_log`, and `mobile.applink_alert` returned no row for either id. The earlier note said both a `tel:880` form and a `tel:+880` form failed. It did not record which request ID used which form, or a `statusDetail`. Those details are not restored. No meaning is assigned.

The handler returns before storage, so `E1951` is not written as `DELIVERED`. The disposable test posted `E1951` after a real `DELIVRD` and the stored status stayed `DELIVERED`. A second report whose only status was `E1951` created no delivered row.

## Callback authentication

Unchanged from the branch, and covered again by `test_callback_auth.py` and `test_empty_allowlist_accepts_fcrdns_and_secret`:

- The peer is `request.client.host` after Uvicorn `--proxy-headers --forwarded-allow-ips 172.28.0.10`. Caddy is that proxy. `X-Forwarded-For`, `Host`, and `Origin` are not authentication.
- Reverse DNS must be `applink.com.bd` or a real subdomain, and the forward lookup must include the peer. Timeout is 2 seconds.
- SMS MO and the delivery report use separate 256-bit secrets, `APPLINK_CALLBACK_SMS_MO_TOKEN` and `APPLINK_CALLBACK_DELIVERY_REPORT_TOKEN`. Comparison is SHA-256 then `compare_digest`.
- An empty static allow-list does not reject a request that already passed forward-confirmed DNS and the matching secret. A non-empty list still requires membership.
- Legacy tokenless MO and DLR paths acknowledge and discard. USSD and CaaS stay disabled.
- The log filter is on `uvicorn`, `uvicorn.access`, `uvicorn.error`, `httpx`, and `httpcore`. The tests did not print a token.

The subscription notification route is unchanged. It still requires its own secret, the subscription password, and the same DNS check. This work does not add a confirmation SMS or another carrier call.

## Revision dependencies

`python` reading the Alembic script directory, without upgrading a database, printed two heads: `0039_mobile_unregistered_local` and `0040_mobile_sms_delivery_keep`.

The SMS chain is:

```text
0035_merge_apparel
  down_revision: 0031_apparel and 0034_mobile_accepted_schedule
  -> 0036_mobile_sms_command
       -> 0040_mobile_sms_delivery_keep
```

`0037_mobile_subscription_check` also descends from `0035_merge_apparel`. `0038_mobile_unregistered_note` follows `0037`. `0039_mobile_unregistered_local` follows `0038`. None of those three is an ancestor of `0036` or `0040`.

Production is at `0035_merge_apparel`, so the SMS delta is `0036` and then `0040`. Direct SMS, MO, and DLR use these objects:

| Object | Revision already required |
| --- | --- |
| `mobile.applink_sms_log`, `record_applink_sms_event`, `record_applink_webhook` | `0021_mobile_applink`, already under `0035` |
| `mobile.applink_request_opt_out` for an MO `STOP` | `0028_mobile_pro_cancellation`, already under `0035` |
| `mobile.applink_delivery_report` and the delivery functions | `0029_mobile_pro_sms`, already under `0035`; `0040` replaces the two function bodies and adds `message_id` plus `applink_sms_delivery_target` |
| `mobile.applink_sms_command`, `mobile.applink_sms_attempt`, and their functions | `0036_mobile_sms_command` |

`0037`, `0038`, and `0039` are not required for SMS. The disposable database upgraded only to `0040` still sent one mocked SMS, stored a `DELIVRD` report, and left verify and the subscription notice closed.

## What 0036 and 0040 do

`0036_mobile_sms_command` is the sibling of `0037`. `0040_mobile_sms_delivery_keep` follows `0036` only. A named upgrade to `0040_mobile_sms_delivery_keep` applies `0036` and then `0040`. It leaves `0037`, `0038`, and `0039` unapplied.

`0036` records the command as `PENDING` before the carrier call. The same idempotency key replays the stored result. A different message for that key is `409 IDEMPOTENCY_CONFLICT`. A timeout or lost response becomes `UNKNOWN` and is not sent again. Consent requires a `REGISTERED` or `TRIAL` subscriber with `consented_at` already stored. The rate function allows 5 attempts per user per 10 minutes and 20 per business per hour, then returns `429 APPLINK_RATE_LIMIT`. The client timeout is the configured `timeout_seconds` (default 15, and startup rejects a value outside 0 to 60).

`0040` keeps a direct-SMS delivery report with the send. The alert cleanup used to delete a report older than one day unless an alert row had the same id. `0040` also keeps a report whose id is on `mobile.applink_sms_log` or `mobile.applink_sms_command`, and copies that status onto the MT log row. A later `ACCEPTED` or `UNKNOWN` does not replace a final status. `E1951` still never reaches that function.

The published send response has a top-level `requestId` and a per-recipient `messageId`. The sample uses the same digits for both. The published delivery report says `requestId` ties the report to the original send. It does not say that a provider puts `messageId` in that field. OrderFit stores both when each value is safe: length 1 to 200, no whitespace, and not a `tel:` address. The command correlator remains `requestId`. `messageId` is an additional stored token. It is not a second send.

`0040` adds `message_id` on `mobile.applink_sms_command` and `mobile.applink_sms_delivery_target(text, text)`. A delivery report attaches only when that function returns a request id. No matching command returns the report's own id, which keeps the alert path. More than one command, or a missing stored request id, attaches nothing. A destination that is missing or not equal to the stored subscriber attaches nothing, including a masked address. One match whose destination equals the stored subscriber returns that command's `requestId`, so a report that names the message id still updates the one log row. A second report for the same request id stays one row. A later final status can replace an earlier final status under the existing conflict rule. That replacement is not a second send. Whether a live provider puts `messageId` in the report's `requestId` field was not observed.

A response that is `S1000` on the request and on the single destination, with a storable `requestId`, but whose echoed address is not the consented subscriber, is stored as `UNKNOWN`. The HTTP result is 503 `APPLINK_UNKNOWN`: "The carrier accepted an address that could not be confirmed. This request will not be sent again." No `applink_sms_log` row is inserted. Replay of that key does not call the carrier. A destination that is not `S1000` stays `REJECTED` and 502 `APPLINK_REJECTED`. The disposable case used request id `request-id-kept` and message id `message-id-ignored` for a confirmed recipient. Both were stored. A `DELIVRD` posted with the message id and the same subscriber became one `DELIVERED` report on `request-id-kept`. A later `UNDELIV` for that message id with address `tel:88019XXXXX376` did not change it. The masked `S1000` case stored `request-id-masked` and `message-id-masked` as `UNKNOWN`, made one carrier call, and wrote no SMS log row.

Process start does not send financial SMS. `ApplinkSettings.sms_dispatch_enabled` defaults to false, from `APPLINK_SMS_DISPATCH_ENABLED`. The background loop calls `dispatch_alert` only when that flag is true and SMS send is a secure endpoint. A failure inside that call is logged by exception type and does not stop report settlement. Leave the variable unset during deployment. A later approved test can set it to true and then set it back to false. A status reply still leaves only after an MO `STATUS`. The unit test ran one pass with the flag false and recorded no send, one pass with the flag true and recorded one send, and one pass where the sender raised. Settlement still completed.

## MO persistence and STOP

`STOP`, `UNSUB`, and `OFF` match as a whole message, with an optional `orderfit` prefix, ignoring case and surrounding space. A matching MO claims the webhook, calls the existing `mobile.applink_request_opt_out`, and records an MO event. The stored webhook payload is `{}`. The message text is not stored. A duplicate `requestId` is not claimed twice. This does not add a carrier Unregister. The SMS skill says those words should be honoured by Unregister. The local opt-out is the honouring step in this SMS release. The existing cancellation worker is unchanged and was not expanded. Subscription cancellation stays paused.

`STATUS` from a reply address claims the webhook with `{"command":"STATUS"}`, records an MO event with the masked address and no message body, and can send the existing status reply when SMS send is a secure endpoint. A duplicate `requestId` is acknowledged and not claimed again. Any other text is acknowledged and not persisted. Accepted SMS MO and delivery-report callbacks are logged with the redacted path, the peer, and a kind. Rejected ones are logged with a reason. The message body, the token, and the raw subscriber address are not in those lines. A storage failure on `STOP`, `STATUS`, or a delivery report returns HTTP 503 and `E1603`.

The support instruction is that `STOP` arrives on the subscription notification callback. That handler already accepts status `UNREGISTERED` and calls `mobile.applink_note_unregistered`, which is installed by `0039`. It does not add a carrier unregister. Without `0039` the notice returns 503 and is not stored. An SMS MO `STOP` is a separate path and uses `applink_request_opt_out` from `0028`, which is already under `0035`. `0039` is not required to send an MT, store an MO, or store a DLR. Applying it would also apply `0037` and `0038`. Those three stay unapplied. The 503 is the fail-closed result for a subscription `STOP` until that revision is chosen separately.

## Consented test path

A carrier subscription without a local row is not a send. `POST /api/v1/applink/alerts/sms` reads `mobile.applink_subscription` for the caller's business. The row must exist, the state must be `REGISTERED` or `TRIAL`, and `subscriber_id` must be present. Otherwise the response is 409 `SUBSCRIBER_NOT_CONSENTED` and the carrier is not called. The caller must already be the business owner or risk officer. This check was not bypassed. No consent row was created. The diagnostic below was not run. It uses the API on the existing Sydney host, which already holds the AppLink client. It stops unless that local row is already present. Do not insert a subscription, do not call `api.applink.com.bd` directly, and do not set `APPLINK_SMS_DISPATCH_ENABLED`.

1. Read the local row for the approved test business. If there is no `REGISTERED` or `TRIAL` row with a `subscriber_id`, stop.
2. Sign in as that business's owner. Do not print the session token.
3. `POST` one message to `https://54.206.191.253.sslip.io/api/v1/applink/alerts/sms` with a new `Idempotency-Key` and header `X-Business-Id`. Expect one `requestId`, `accepted` true, and `delivery_confirmed` false only when the echoed address equals the stored subscriber. If the response is 409 `SUBSCRIBER_NOT_CONSENTED`, stop. If it is 503 `APPLINK_UNKNOWN` because the address could not be confirmed, do not retry.
4. Send one `STATUS` from that handset to the shortcode. Expect HTTP 200 and `S1000`, one stored MO event, and one status reply.
5. Wait for one DLR. Confirm one row in `mobile.applink_delivery_report` for the stored `requestId`, and the same status on the MT log. A report whose destination does not equal the stored subscriber must not change that row.

## 0037, 0038, and 0039 can stay unapplied

Yes, for an SMS-only release. The routes that need them stay closed:

| Route | Without the later revision | Evidence on the disposable database |
| --- | --- | --- |
| `POST /api/v1/applink/alerts/sms` and the command list | Available once `0036` is present | One mocked send, one replay, one `429`, no second carrier body |
| `POST /api/v1/applink/subscription/verify` | Needs `mobile.applink_subscription_check` from `0037` | HTTP 503 `DATABASE_UNAVAILABLE`. The mock gained no `subscription-charging-info` call |
| `POST /applink/callbacks/subscription/notification/{token}` | Needs `mobile.applink_note_unregistered(text, text)` from `0039` | HTTP 503. The local row stayed `REGISTERED`. The mock gained no `subscription-send`, `otp-request`, or `caas-debit` |
| OTP, USSD, CaaS | Paused | No new OTP, menu, or charge was added |

An authenticated `UNREGISTERED` notice therefore does not grant access and does not cancel at the carrier while `0039` is absent. It returns 503 because the function is missing. That handler was not expanded.

## Egress and the running image

Session Manager command `850df8fa-24c8-4732-9612-59c5a89f5625` on `i-03d3a54237b893c02` ran `curl -fsS --max-time 15 https://checkip.amazonaws.com` at about 2:26 AM Asia/Dhaka on 9 December 2026. The output was `54.206.191.253`. No AppLink host was called.

The same command read `orderfit-api-1`. It was `running`, started at 2:18 PM Asia/Dhaka on 6 December 2026, image `sha256:51332a8f1db4cd955b7c0834c2ff4bc022e0648ef169b6d894a935f41f3fa82e`, created at 5:04 AM Asia/Dhaka on 6 December 2026. That is the same digest recorded at 10:14 PM Asia/Dhaka on 8 December. This branch is not that image. The container was not restarted and its environment was not printed.

The branch redaction filter is on `uvicorn`, `uvicorn.access`, `uvicorn.error`, `httpx`, and `httpcore`. It replaces a hex path segment of 32 or more characters. The callback tests did not print a token. That filter is in this branch, not in the running image.

Command `18164fab-f0d0-48a6-a981-5dafff3ee6c2` read `/opt/orderfit/Caddyfile` and printed one matching line: `format json`. There is no `request>uri delete`. The access log was not opened. Secret URLs stay unregistered until that field is removed.

## Backup

At about 2:26 AM Asia/Dhaka on 9 December 2026, branch `br-green-hall-bisoamu1`, name `orderfit-backup-20261208`, was `ready`. Parent `br-odd-mountain-bitcs98e`, parent LSN `0/3488B68`, parent time 10:06 PM Asia/Dhaka on 8 December 2026, `init_source` `parent-data`, `written_data_bytes` 0. `SELECT version_num FROM alembic_version` returned `0035_merge_apparel` on that branch and on production `br-odd-mountain-bitcs98e`. Snapshot `snap-polished-rain-bimt2m1i` (`pre-0035-migration`) is still present. It was created at 6:12 AM Asia/Dhaka on 6 December 2026 and expires at 6:11 AM Asia/Dhaka on 20 December 2026. Nothing was deleted. No production row was written. No new branch was created.

## Tests

The SMS database tests used disposable Docker Postgres `postgres:17-alpine`. The engine tests did not. No Neon write. No live carrier call. Assertions were not weakened.

This turn, from `backend/`:

- `python -m pytest tests/test_sms_autostart.py tests/test_callback_auth.py tests/test_applink.py::test_empty_allowlist_accepts_fcrdns_and_secret tests/test_applink.py::test_callbacks_ack_redact_dedupe_and_handle_keywords -q --tb=short` — `13 passed` in 19.86 seconds. No Docker. Startup does not send. A raised SMS dispatch does not stop settlement. Empty allow-list plus forward-confirmed DNS and the secret is accepted. A bad DNS name, a bad token, and a non-empty allow-list miss stay closed. The keyword callback test did not log its password.
- `ORDERFIT_MOBILE_TEST_DOCKER=1 python -m pytest tests/test_sms_alert.py tests/test_sms_0036_only.py tests/test_pro_sms.py -q --tb=line` — `11 passed` in 174.33 seconds. That is 9 tests in `test_sms_alert.py`, 1 in `test_sms_0036_only.py`, and 1 in `test_pro_sms.py`, on disposable Postgres. The masked `S1000` case stays `UNKNOWN`. The message id with a matching subscriber stays one `DELIVERED` row. The named upgrade still stops at `0040`.
- `python -m pytest tests/engine tests/test_engine_compute.py -q --tb=line` — `492 passed` in 669.96 seconds. No financial formula, schema, or verdict file was edited.
- `python -m pytest tests/test_applink.py::test_engine_never_imports_applink_and_mobile_bundle_has_no_applink_secrets -q --tb=short` — `1 passed` in 12.05 seconds. The engine tree does not import Applink, and the mobile bundle has no Applink secret.

`python -m ruff check` passed on `tests/test_sms_autostart.py`, `orderfit_mobile/applink/callbacks.py`, and `orderfit_mobile/services/pro_reconciliation.py`. `orderfit_mobile/services/applink_service.py` still has three pre-existing lines over 100 characters, at lines 130, 222, and 263. Those lines were not part of this edit. The earlier 2-pass, 11-pass, 20-pass, and 27-pass runs were not the counts above. The engine directory does not import Applink. An SMS failure is not on the order-evaluation path.

## SMS-only release steps

Run these only in an approved window. They were not run here.

1. Confirm backup branch `br-green-hall-bisoamu1` (`orderfit-backup-20261208`) is still present and still reads `0035_merge_apparel`. Keep snapshot `snap-polished-rain-bimt2m1i`. Do not delete either. Do not create an RDS instance.

2. Tag the running image, then build the replacement without switching traffic:

```text
docker tag orderfit-mobile-api:sydney orderfit-mobile-api:before-sms
```

3. From `backend/`, with `ORDERFIT_MOBILE_MIGRATION_URL` set only in that shell and `sslmode=verify-full`:

```text
python -m alembic upgrade 0040_mobile_sms_delivery_keep
```

That applies `0036_mobile_sms_command` and `0040_mobile_sms_delivery_keep`. It leaves `0037`, `0038`, and `0039` unapplied. The production command is this named revision. Do not run `alembic upgrade head` or `alembic upgrade heads`. `head` is ambiguous while two heads exist, and `heads` would also apply `0037` through `0039`.

4. Generate two 256-bit secrets outside the repo and outside the logs. Set only `APPLINK_CALLBACK_SMS_MO_TOKEN` and `APPLINK_CALLBACK_DELIVERY_REPORT_TOKEN` on the API. Leave `ORDERFIT_MOBILE_MIGRATION_URL` unset on the API container.

5. Remove `request.uri` from the Caddy JSON log before any secret URL is registered. Validate, and reload only after validation succeeds:

```text
format filter {
    wrap json
    fields {
        request>uri delete
    }
}
```

```text
docker exec orderfit-caddy-1 caddy validate --config /opt/orderfit/Caddyfile
```

6. Register only these two shapes, substituting the secrets in the AppLink console:

```text
https://54.206.191.253.sslip.io/applink/callbacks/sms/mo/<secret>
https://54.206.191.253.sslip.io/applink/callbacks/sms/delivery-report/<secret>
```

Leave the subscription notification URL unregistered for this release. Leave USSD and CaaS unused.

7. Start the new API image only after the named migration has succeeded and Caddy no longer stores `request.uri`. Keep `--proxy-headers --forwarded-allow-ips 172.28.0.10`. Do not set `APPLINK_SMS_DISPATCH_ENABLED`. Confirm `/health` and `/ready` return 200. Starting the process does not send an SMS while that flag stays at its default, false. A status reply is sent only after an MO `STATUS`.

The callback registration is step 5 and then step 6, in that order. Validate the Caddy file before reload. Register only the two placeholder shapes after `request.uri` is removed. Leave the subscription notification URL unregistered. Do not put a real secret in a command transcript, a log, or this note.

A later approved test, separate from this deploy, may set `APPLINK_SMS_DISPATCH_ENABLED=true` on the API for one window and then set it back to false. That switch was not used here. The one MT, one MO, and one DLR check is the consented test path above. It was not executed.

Rollback before traffic switches: run the tagged previous image again.

```text
docker tag orderfit-mobile-api:before-sms orderfit-mobile-api:sydney
```

Database rollback, only while the new SMS rows can be discarded and the backup branch is still present:

```text
python -m alembic downgrade 0035_merge_apparel
```

That removes `0040` and `0036`. It does not move `0037`. To keep `0036` and restore the previous delivery functions only:

```text
python -m alembic downgrade 0036_mobile_sms_command
```

## Live test plan

Not executed. The one controlled MT, MO, and DLR check is the consented test path above. Use it only when the local `REGISTERED` or `TRIAL` row already exists. A missing local row stops the test at 409 `SUBSCRIBER_NOT_CONSENTED`. An unconfirmed `S1000` address stays `UNKNOWN` and is not retried. A report whose status is `E1951`, including request IDs `1120616450566402` and `1120616570597670` if they appear, stays unresolved and is not `DELIVERED`. Do not print the callback secrets or the full handset number. Do not run OTP, a new subscription, a cancel, a charge, or an eligibility bypass.

## Blockers

1. Production `alembic_version` was read at about 2:26 AM Asia/Dhaka on 9 December 2026 and is still `0035_merge_apparel`. `0036` and `0040` are not applied. The SMS upgrade is `python -m alembic upgrade 0040_mobile_sms_delivery_keep`. Do not run `alembic upgrade head` or `heads`.
2. `orderfit-api-1` is still image `sha256:51332a8f1db4cd955b7c0834c2ff4bc022e0648ef169b6d894a935f41f3fa82e`. This branch is not that image. The callback token names were absent at the 10:14 PM Asia/Dhaka inspection. They were not printed again.
3. `/opt/orderfit/Caddyfile` still says `format json` and does not delete `request.uri`. The MO and DLR secrets must not be registered until that field is removed.
4. `E1951` has no published meaning. The catalog says it is unknown, retry no, and to escalate with the `requestId`. Request IDs `1120616450566402` and `1120616570597670` were not found in stored reports or the production SMS tables. No address form or `statusDetail` is assigned. AppLink still needs to say what that code means for those two ids.
5. AppLink has not said whether an HTTP 503 is retried for SMS MO, the delivery report, or the subscription notification, how many times, or on what interval.
6. A `STOP` that arrives only as a subscription `UNREGISTERED` notice needs `0039` before it can be stored. That revision stays unapplied, so the notice returns 503. MT, MO, and DLR do not need it.

## Actions still required

The operator approves the window, confirms the test business already has a local `REGISTERED` or `TRIAL` subscriber, and confirms any charge before the one live MT. Then run the named migration, remove `request.uri`, set the two callback secrets, and register only the two placeholder URLs. Do not set `APPLINK_SMS_DISPATCH_ENABLED` for that deploy. The live MT, `STATUS` MO, and DLR in the consented test path stay unexecuted.

AppLink needs to confirm the 503 retry behaviour for each callback, and to explain `E1951` for request IDs `1120616450566402` and `1120616570597670`. Outbound SMS is allowed only from `54.206.191.253`. That address was the host's egress at 2:26 AM Asia/Dhaka. Whether AppLink's allow-list already contains it is their confirmation, not something this check can see.

## Deployment review at about 3:17 AM Asia/Dhaka on 9 December 2026

Read-only. No deploy, migration, restart, env edit, Caddy edit, or SMS. Branch `cursor/applink-callback-readiness-8b6b` at `9db6139`. Decision: **NO-GO**.

### A. Verified facts

Production `br-odd-mountain-bitcs98e`, database `orderfit_mobile`, `alembic_version` `0035_merge_apparel`. Counts: subscriptions 0, SMS logs 0, alerts 0, delivery reports 0. Backup `br-green-hall-bisoamu1` (`orderfit-backup-20261208`) is `ready`, parent `br-odd-mountain-bitcs98e`, `written_data_bytes` 0, and its `alembic_version` is also `0035_merge_apparel`. Snapshot `snap-polished-rain-bimt2m1i` is still listed. Nothing was deleted.

Session Manager `fcb55217-43bb-4499-a514-6cfba3a136bc` printed one API image: repository `orderfit-mobile-api`, tag `sydney`, id `51332a8f1db4`, digest `sha256:51332a8f1db4cd955b7c0834c2ff4bc022e0648ef169b6d894a935f41f3fa82e`. No `before-sms` tag was present. `APPLINK_SMS_DISPATCH_ENABLED` is absent on `orderfit-api-1`. The Caddyfile is the site `54.206.191.253.sslip.io`, and line 7 is `format json`. There is no `request>uri delete`.

This branch's callback router is mounted at `/applink/callbacks` with `POST /sms/mo/{token}` and `POST /sms/delivery-report/{token}`. `0040_mobile_sms_delivery_keep` follows `0036_mobile_sms_command` only. `0037`–`0039` are not ancestors. SMS send reads no BDT amount. `subscription_amount_bdt` and `caas_report_amount_bdt` are different settings. The AppLink SMS note says the platform splits a long message and charges per part. This repo has no SMS unit price.

The financial engine was not edited. The 492-pass run that finished at 2:36 AM Asia/Dhaka was not repeated.

### B. Remaining blockers

There is no consented recipient. The running image is not this branch, and the database is not `0040`. Caddy would store a callback path. No SMS unit price is stored, so a carrier charge cannot be confirmed from these records. `E1951` and the HTTP 503 retry policy are still unspecified. AppLink's allow-list was not read.

### C. Migration and rollback risks

`python -m alembic upgrade 0040_mobile_sms_delivery_keep` from `0035` applies `0036`, then `0040`. It does not apply `0037`, `0038`, or `0039`. Those three stay unapplied. An `UNREGISTERED` subscription notice needs `0039` and is not required to send an SMS. With the tables empty, this upgrade adds tables, a nullable `message_id`, and two replacement functions. It does not delete the current SMS rows, because there are none.

`downgrade 0036_mobile_sms_command` drops `message_id` and restores the older delivery functions. The older prune can delete a direct-SMS report after one day when no alert has that id. `downgrade 0035_merge_apparel` drops `mobile.applink_sms_command` and `mobile.applink_sms_attempt`. That is the data loss. It does not drop `applink_sms_log`, `applink_alert`, or `applink_delivery_report`. Do not run `alembic upgrade head` or `heads`.

`docker tag orderfit-mobile-api:sydney orderfit-mobile-api:before-sms` and the reverse tag do not restore a different image. The host has one API image. Both names would point at `sha256:51332a8f1db4cd955b7c0834c2ff4bc022e0648ef169b6d894a935f41f3fa82e`. The tag is a second name, not a second copy. It becomes a rollback only after a different image is placed on `sydney` while `before-sms` still names this digest. That second image does not exist.

### D. Commands for approval only

Do not run these now.

```text
docker tag orderfit-mobile-api:sydney orderfit-mobile-api:before-sms
python -m alembic upgrade 0040_mobile_sms_delivery_keep
```

Replace only Caddyfile line 7, `format json`, with:

```text
format filter {
    wrap json
    fields {
        request>uri delete
    }
}
```

```text
docker exec orderfit-caddy-1 caddy validate --config /opt/orderfit/Caddyfile
```

Do not reload Caddy in this review. After a later approval, reload only if that validate succeeds, then register:

```text
https://54.206.191.253.sslip.io/applink/callbacks/sms/mo/<secret>
https://54.206.191.253.sslip.io/applink/callbacks/sms/delivery-report/<secret>
```

Leave `APPLINK_SMS_DISPATCH_ENABLED` unset. Recreate only the API service from `/opt/orderfit` after the new image is a different digest:

```text
docker compose up -d --no-deps api
```

Confirm `/health` and `/ready` are 200, and confirm `alembic_version` is `0040_mobile_sms_delivery_keep`. Do not call the SMS endpoint.

Rollback, only if `before-sms` still names the digest above and `sydney` names a different image:

```text
docker tag orderfit-mobile-api:before-sms orderfit-mobile-api:sydney
docker compose up -d --no-deps api
python -m alembic downgrade 0035_merge_apparel
```

### E. Approvals still required

Approve the named `0040` upgrade, a real second image, the Caddy line change, and the two callback secrets. Confirm the carrier's per-part SMS charge before any send. Name an existing business whose local row is `REGISTERED` or `TRIAL` and has `subscriber_id`. Do not insert one. The send also requires the owner or risk officer, and `https://api.applink.com.bd/sms/send`. The code does not also require `consented_at`. That column is nullable. A missing or ineligible row returns 409 `SUBSCRIBER_NOT_CONSENTED` and does not call the carrier.

### F. Decision

**NO-GO.** The branch can be reviewed. It is not ready to run on production. The database is `0035`, the only API image is the current one, there is no recipient, Caddy still logs the request path, and no SMS price is configured here.

Not verified this turn: the carrier's per-part tariff, AppLink's IP allow-list, whether the running image serves these callback routes, untagged dangling images outside the `orderfit-mobile-api` filter, the values of existing env vars, and the meaning of `E1951` or an HTTP 503 retry.

## Release attempt at about 3:15 PM Asia/Dhaka on 9 December 2026

The production change did not start. `aws sts get-caller-identity` returned `Your session has expired`. The host could not be reached, so the old image was not tagged, the database was not migrated, Caddy was not edited, and no token was generated. No SMS was sent. Decision remains **NO-GO**.

| Item | Label |
| --- | --- |
| `consented_at` required before a carrier SMS | IMPLEMENTED in commit `fa6707b`. Not on the running image |
| Named upgrade `0040_mobile_sms_delivery_keep` | Not run |
| Second API image and rollback tag | Not run |
| Caddy `request.uri` delete | Not run |
| MO and DLR tokens | Not generated |
| API container recreate | Not run |
| `APPLINK_SMS_DISPATCH_ENABLED` | Not set. It was absent on the last host read |
| Backup `br-green-hall-bisoamu1` | LIVE VERIFIED. `ready`, `written_data_bytes` 0, revision `0035_merge_apparel` |
| `GET /health` and `GET /ready` | LIVE VERIFIED on the current image. Both returned 200 |
| Egress `54.206.191.253` | Not rechecked. The last read was 2:55 AM Asia/Dhaka |
| Financial engine | Unchanged. The 492-pass run at 2:36 AM Asia/Dhaka was not repeated |
| SMS on a handset | Not sent. Do not claim it works |

Disposable Postgres: `3 passed` in 55.72 seconds. `test_registered_without_consent_time_does_not_send`, `test_direct_sms_accepts_once_and_does_not_confirm_delivery`, and `test_unconsented_business_does_not_send`. A `REGISTERED` row with `subscriber_id` and a null `consented_at` returns 409 `SUBSCRIBER_NOT_CONSENTED` and does not call the carrier. A row that has `consented_at` still can. Production still has 0 subscription rows, so there is still no recipient.

Next action, and do not send an SMS in it: on this PC run `aws login`. After that session works, and before any other host change, tag the running digest:

```text
docker tag sha256:51332a8f1db4cd955b7c0834c2ff4bc022e0648ef169b6d894a935f41f3fa82e orderfit-mobile-api:before-sms
```

Then run `python -m alembic upgrade 0040_mobile_sms_delivery_keep`, replace Caddy line 7 and validate before reload, set the two callback tokens without printing them, build this branch as a different image, and recreate only the API container. Leave `APPLINK_SMS_DISPATCH_ENABLED` unset. Do not register the URLs and do not call AppLink.

The handset test stays blocked until an existing business row is `REGISTERED` or `TRIAL`, has `subscriber_id`, and has `consented_at`. Do not insert that row. When one exists, one owner or risk-officer `POST /api/v1/applink/alerts/sms` to `https://api.applink.com.bd/sms/send`, with a new idempotency key, is the single send. Confirm the carrier's per-part charge first. BDT 1.39 per day is not that charge.

## Release after 5:42 PM Asia/Dhaka on 9 December 2026

The named migration and the new API image are on production. No SMS was sent. The handset test did not run.

| Item | Label |
| --- | --- |
| Egress `54.206.191.253` | LIVE VERIFIED from the host after the API recreate |
| Rollback tag `orderfit-mobile-api:before-sms` | LIVE VERIFIED. It still names `sha256:51332a8f1db4cd955b7c0834c2ff4bc022e0648ef169b6d894a935f41f3fa82e` |
| Backup `br-green-hall-bisoamu1` | LIVE VERIFIED. Still `ready`, `written_data_bytes` 0. Snapshot `snap-polished-rain-bimt2m1i` was still present and was not deleted |
| Consent time required before SMS | IMPLEMENTED in `fa6707b`. DEPLOYED in the running image |
| Separate API image | DEPLOYED. Running image `sha256:034c44441aaa5e4afe6f621693a257df4c013f926cef3968a03272205422d320`. `sydney` was retagged only after that digest differed from the rollback digest |
| Named upgrade `0040_mobile_sms_delivery_keep` | DEPLOYED and LIVE VERIFIED. `alembic_version` has that one row. `0037`, `0038`, and `0039` are not applied. `mobile.applink_sms_delivery_target(text,text)` exists |
| Caddy `request.uri` delete, access and error logs | DEPLOYED. `caddy validate` succeeded, then reload. LIVE VERIFIED: the next `/health` access-log line has no `request.uri` |
| MO and DLR tokens | DEPLOYED on the API. Each is 64 hex characters. They were not printed and the URLs were not registered |
| API container recreate | DEPLOYED. Only `orderfit-api-1` was recreated. `APPLINK_SMS_DISPATCH_ENABLED` is unset |
| `GET /health` and `GET /ready` | LIVE VERIFIED. Both returned 200 on the public host and inside the network |
| Callback routes | LIVE VERIFIED in the running OpenAPI document: `/applink/callbacks/sms/mo/{token}` and `/applink/callbacks/sms/delivery-report/{token}` |
| Financial engine | Unchanged since `6c4dbad`. No file under `backend/orderfit_mobile/engine` or the engine tests differs. The 492-pass run was not repeated |
| Callback URL registration with AppLink | Not done. The SMS API has no call that sets these URLs. They are entered in the AppLink portal |
| SMS on a handset | Not sent |

Tests before the migration: `3 passed` in 65.35 seconds on disposable Postgres. A `REGISTERED` row with no `consented_at` returns 409 and does not call the carrier.

Production `mobile.applink_subscription` has 0 rows, so 0 consented recipients. The AppLink SMS reference says a long message is split and charged per part. It does not state the BDT amount. BDT 1.39 per day is the subscription price, not the SMS price.

Next action for one real handset test, and do not send the SMS until all three are true:

1. In the AppLink portal, set the MO callback and the delivery-report callback to the two token URLs already configured on the API. The host is `https://54.206.191.253.sslip.io` and the paths are `/applink/callbacks/sms/mo/{token}` and `/applink/callbacks/sms/delivery-report/{token}`. Read the tokens from the API environment. Do not copy them into a document.
2. Confirm the carrier's per-part SMS price from AppLink or Banglalink.
3. Use an existing business row that is `REGISTERED` or `TRIAL` and has both `subscriber_id` and `consented_at`. Do not insert one.

When those three exist, one owner or risk-officer `POST /api/v1/applink/alerts/sms` with a new idempotency key is the single send. If the new API fails before that, retag `orderfit-mobile-api:before-sms` onto `orderfit-mobile-api:sydney` and run `docker compose up -d --no-deps api`. Leave the database at `0040`. The previous Caddy file is `/opt/orderfit/Caddyfile.before-sms`.

## Carrier STOP after 6:28 PM Asia/Dhaka on 9 December 2026

This run did not restart development. Commit `3d0a6a0` on `cursor/sms-carrier-stop-8b6b` is the code that was built. No SMS was sent.

| Item | Label |
| --- | --- |
| Named upgrade `0041_mobile_carrier_stop` | DEPLOYED and LIVE VERIFIED at about 7:01 PM Asia/Dhaka. Command `a78f497b-136a-4c39-8d2a-5a65cc8bc67a`. `alembic upgrade 0041_mobile_carrier_stop` only. `alembic upgrade head` was not run. `alembic_version` is that one row. `0037`, `0038`, and `0039` are not applied. `mobile.applink_subscription_check` is absent. `mobile.applink_note_unregistered(text, text)` exists. The one-argument function does not |
| Subscription `UNREGISTERED` notice | The new function stores `UNREGISTERED` and clears `reconcile_after`, `cancel_claim`, `cancel_attempted`, `cancel_sms_address`, and `confirmed_at`. The cancellation worker therefore has nothing to send for that notice. No subscription row was inserted |
| Cancellation worker | DEPLOYED. `APPLINK_CANCELLATION_DISPATCH_ENABLED` is unset. The running process reports the flag false, so the worker returns before any carrier call |
| STATUS reply | DEPLOYED. A reply requires a `REGISTERED` or `TRIAL` row whose `subscriber_id` matches the sender, a stored `consented_at`, and `APPLINK_SMS_PART_AMOUNT_BDT` as a positive per-part amount. The subscription price is not that amount. The variable is unset, so the running process reports the charge not approved |
| API image | DEPLOYED at about 7:03 PM Asia/Dhaka. Command `00fa07c8-c1e1-4f16-9c1a-eb025068e312`. Running image `sha256:01e74fa6869971e5ef6bcf67f7cd75d0a74b7b470a3c2b11ed649867df16486e`, also tagged `orderfit-mobile-api:sydney` and `orderfit-mobile-api:sms-0041`. Only `orderfit-api-1` was recreated. The first two public health checks during startup returned 502. `GET /health` and `GET /ready` then returned 200 |
| Rollback tags | LIVE VERIFIED. `orderfit-mobile-api:before-stop` is `sha256:034c44441aaa5e4afe6f621693a257df4c013f926cef3968a03272205422d320`. `orderfit-mobile-api:before-sms` is still `sha256:51332a8f1db4cd955b7c0834c2ff4bc022e0648ef169b6d894a935f41f3fa82e` |
| `APPLINK_SMS_DISPATCH_ENABLED` | Unset. The running process reports it false |
| Caddy `request.uri` | LIVE VERIFIED at about 7:09 PM Asia/Dhaka. Command `82a83ea3-decf-4048-94cd-a43b16fe1c8b`. The file has two `request>uri delete` entries and no bare `format json`. The adapted config has two `request>uri` fields set to `{"filter":"delete"}`, covering the access log and the stderr log. Three new access-log lines have no `request.uri`. No new stderr line was written during the check. Caddy was not reloaded |
| Production counts | LIVE VERIFIED before and after `0041`, with no address returned. Subscriptions 0, consented 0, eligible `REGISTERED` or `TRIAL` rows 0, SMS logs 0, alerts 0, delivery reports 0 |
| Per-part SMS price | Not confirmed. BDT 1.39 per day was not used as an SMS price |
| MT, MO, reply, and DLR | Not sent. There is no existing eligible row and no confirmed per-part tariff |
| Financial engine | Unchanged since `6c4dbad`. No file under `backend/orderfit_mobile/engine` or the engine tests differs. The 492-pass run was not repeated |

Disposable Postgres, before the image build: `5 passed` in 89.25 seconds for `tests/test_sms_0036_only.py` and `tests/test_sms_autostart.py`. The named upgrade in that test stops at `0041`, a STATUS message does not add an SMS send, and an `UNREGISTERED` notice returns HTTP 200 with `cancel_attempted` false. `5 passed` in 200.03 seconds for the cancellation cases in `tests/test_pro_activation.py`. The worker stays quiet unless the cancellation flag is on, and the unsubscribe text is not sent without an approved per-part charge.

If this API image fails, tag `sha256:034c44441aaa5e4afe6f621693a257df4c013f926cef3968a03272205422d320` back onto `orderfit-mobile-api:sydney` and run `docker compose up -d --no-deps api`. Leave the database at `0041`. Do not restore `orderfit-mobile-api:before-sms` unless that `034c4444` image is gone. Do not downgrade. The previous Caddy file remains `/opt/orderfit/Caddyfile.before-sms`.

A real handset test is still blocked. Do not insert a subscriber. Send only when an existing row is `REGISTERED` or `TRIAL` and already has `subscriber_id` and `consented_at`, and only after the carrier's per-part price is confirmed and set as `APPLINK_SMS_PART_AMOUNT_BDT`. One owner or risk-officer `POST /api/v1/applink/alerts/sms` with a new idempotency key is the single send. The MO and delivery-report URLs are still not registered in the AppLink portal.
