# Architecture

## Repository boundary

```mermaid
flowchart TD
    Web["Web assistant / future Siri"] --> Console["Web console: identity and quota"]
    Console --> Makers["New repo: Makers lifecycle adapter"]
    Makers --> Python["New repo: Python ASGI Cloud Function (/api)"]
    Python --> Gateway["Makers AI Gateway"]
    Python --> Tools["Web console: authenticated tools API"]
    Tools --> Xiaomi["Existing Xiaomi scene services"]
    Console --> KV["EdgeOne KV: soft quotas"]
    Makers --> Store["Makers conversation store"]
```

The physical-execution edge now includes per-home exposure, individual scene approval or
a confirmed home-level bypass, revision-bound checks, and a console-owned durable action ledger. The deployment-wide execution
flag remains disabled until the operational gates in `docs/TODO.md` pass.

| Responsibility | Owner after extraction | Reason |
|---|---|---|
| QR login, encrypted Xiaomi Cookie, raw Xiaomi user ID | Web console | Existing trusted credential boundary |
| Stable HMAC principal, home ownership, browser conversation handle | Web console | Never trust caller-supplied identity |
| Quota policy and reserve/commit/release | Web console Edge Functions | KV binding exists there; preserve one shared web/Siri ledger. Implementation is deferred (M3): remote mode runs with quota disabled and no ledger |
| Gateway provider, intent selection, safe tool validation | Python | Agent development belongs in the new repo |
| Conversation messages, lifecycle, platform cancellation | New repo Makers adapter | Preserve existing platform storage/runtime semantics |
| Python HTTP hosting | EdgeOne Cloud Functions (`cloud-functions/api`) | Deploy the ASGI boundary with the Makers project |
| Real scene IDs, risk review, enabled state, execution | Web console | Model and Python consume opaque aliases only |
| Reminder interpretation, preference policy | Future Python modules | Shared agent behavior across entrypoints |
| Durable reminder delivery, long-term preference storage | Future adapters | Not active conversation memory or quota KV |
| Web assistant UI | Web console | Existing authenticated application |

## Trusted context

The existing console derives `usr_` + Base64URL(HMAC-SHA256(secret, `xiaomi:` + userId)).
It validates current home access, issues scoped conversation handles, reserves quota,
and sends a short-lived sealed automation token to the Makers entrypoint. The token remains
opaque in both the adapter and Python. Only the console tools API can decrypt it.

Each adapter request authenticates the console using `AI_AGENT_INTERNAL_SECRET`,
then calls the console's `authorize` operation with `AI_TOOLS_INTERNAL_SECRET` and the
same automation token to validate current home membership before touching memory. Python
accepts only `AI_PYTHON_INTERNAL_SECRET`; it passes the token to the console, never the model.

These three secrets are server-only and independently rotated. Model requests contain
only user text, bounded history, locale/timezone, and sanitized scene summaries.
Model tool arguments may select an alias, never a principal, home or raw device address.

The Python endpoint does not independently enforce quotas. Its only permitted caller
is the adapter, whose only caller is the console. Quota implementation is deferred (M3):
while console `AI_QUOTA_ENABLED=false`, remote mode requires no adapter quota summary,
no internal quota route, and no ledger on either side — the console returns a fixed
principal-bound disabled summary, and neither service enforces limits or model-cost
protection. That mode is development-only. When quota is re-enabled, the adapter owns
settlement: it commits actual model usage after success, preserves usage reported by
finalized errors, and conservatively charges the original estimate when
Gateway/transport usage is unknown; clearly pre-flight errors release their reservation.
Protect both internal surfaces with service secrets and deployment ingress controls;
never expose their credentials to browsers or Siri. A future public Python ingress must
authenticate and reserve quota explicitly rather than reusing this internal endpoint.

Configured remote Agent origins must use HTTPS; plain HTTP is allowed only for local
development hosts. The web console preserves the stable status and code for disabled
execution, uncertain execution, store unavailability, and home authorization failures
rather than collapsing them into a generic agent failure.

The Makers project root is `adapters/edgeone`. That root co-locates the Agent marker
(`edgeone.json` and `agents/`) with the Cloud Functions marker (`cloud-functions/`).
Its Cloud Function entry
`cloud-functions/api/index.py` directly constructs `app = FastAPI(...)`—the entry marker
Tencent documents for ASGI routing—then registers the shared lifespan and routes. It
exposes the ASGI application at the external `/api` prefix; EdgeOne removes that prefix
before dispatch, so FastAPI continues to declare `/healthz` and the canonical
`/internal/v1/assistant` route.
`src/mijia_agent` remains the canonical source and is copied into the Cloud Functions
build tree by `npm run build --prefix adapters/edgeone`. EdgeOne's generated runtime
imports route entries with the Cloud Functions output root on `sys.path`, so the entry
imports the package as `api.mijia_agent`.
This hosting change does not grant Python access to EdgeOne KV or conversation state.

## Model and scene decisions

The provider uses the configured OpenAI-compatible Gateway with a required model
allowlist, fixed non-thinking mode, bounded output and timeout. No production model
is hardcoded. The baseline recorded `@makers/deepseek-v4-flash` as verified on
2026-09-17; this remains a deployment observation, not a source default.

The canonical assistant now uses two phases for physical actions. An `ai:chat` turn lets the
model select an opaque scene or safe device operation from a sanitized catalog. Python sends
that proposal to the console, which validates the current exposure, revision, value, online
state, execution flag and message-bound request before sealing a short-lived action token.
Python immediately uses that token for the existing terminal write path, without a model
follow-up. The console revalidates again before its durable claim. Scene discovery remains
revision-approved; device writes still require explicit selection, a separate default-off
write toggle and the scene-editor safe-property allowlist. Deployment flags remain off until
the checks in `docs/TODO.md` pass.
`get_home_status` is read-only and needs only `ai:chat`: Python fetches the sanitized
environment snapshot from the console tools API only after the model selects the tool.
The exposure-filtered snapshot is returned as structured `Result.homeStatus` data and
as a bounded, sanitized tool result for the model's final answer. Repeated identical
home reads within one turn reuse the same result. The console dashboard uses the same
collector, so browser UI and agent answers share one read path and sanitization contract.
`get_device_status` follows the same read-only pattern for the per-room device on/off
snapshot ("which lights are on"): the console builds it from the same device sync
pipeline and lighting model as its home dashboard, Python returns it as
`Result.deviceStatus` and supplies a bounded, sanitized device-state projection to the
model after selection. Raw DIDs, property addresses, and Xiaomi records never enter the
model context.
Negation, conditions, quoted commands and ambiguous language produce clarification.
The matching grammar is intentionally narrow; broader language requires tests or a
separate confirmation flow. A model reply never overrides the executor's actual status.

## State and idempotency

Python handles one bounded turn and holds no durable state. Multiple Python workers
can therefore serve turns; all history and receipts are supplied/managed by Makers.
The adapter retains the latest 12 history messages and scopes memory by principal,
home and platform conversation. A successful replay changes the response request ID to
the current attempt and reports zero new token usage. A finalized failure replay keeps
the model usage already reported by the failed turn; it must not discard that known
usage or make a new model call. This does not mean zero request quota consumption; the
console still owns settlement policy.

The adapter records processing before the call and retains uncertain outcomes after
timeout. A process-local set prevents concurrent turns in the same conversation on
one worker. **Neither this set nor a read-then-write Makers state entry establishes a
distributed atomic execution claim.** The first migration must not enable physical
execution until the console owns a durable principal/home/idempotency-key receipt,
independent of conversation, with atomic claim and uncertain-outcome reconciliation.
Deleting history must not delete that executor ledger.

Current adapter failure caching is conservative: failed/uncertain attempts do not
automatically rerun. Receipt retention/cleanup and deletion behavior on the real Makers
store need validation. No exactly-once hardware guarantee is claimed.

## Preserved product decisions

- China-first deployment; Makers AI Gateway; env-configured default/override/unlimited user quotas.
- EdgeOne KV is eventually consistent and supplies soft quotas only; production remains fail-closed.
- Web assistant first, then Siri/Automation Token using the same authenticated quota path.
- No user model keys. Assistant requests use the authenticated console → Makers → Python
  path; retired direct command endpoints and router code are removed. Console token
  generation does not carry BYOK fields.
- Preview produces mock text without Gateway/device access.
- Home Assistant stays a future executor adapter.
- Inferred/unknown device relationships cannot authorize execution; existing domain semantics stay in the console.
- No locks, gas, access control, camera workflows or arbitrary MIoT tools.
- Reminders default to notifications/options; long-term habits produce suggestions with explicit user consent.
- No new database is imposed by this extraction. Durable executor and reminder storage remains an explicit design gate.

## Phase 1 climate profile learning

Climate learning is a read-only sidecar. The authenticated Console owns Xiaomi reads,
opaque sensor/actuator bindings, 90-day history, review state, and the
`mijia-ai-climate-memory-v1` Blob namespace. An EdgeOne scheduled function samples once
per day without sending history through the browser. Its seven-day Xiaomi binding is
AES-GCM sealed in a separate Blob namespace and never enters Python. Confirmed Console
writes may be attributed only after matching readback. Before Agent ingress, the Console
reduces at most 80 recent evidence points into opaque time/ambient cells containing
weighted target and mode statistics. Python deterministically derives the four-by-five
matrix from that compact payload. This route never invokes the Gateway and grants no
device authority.
One room may map to multiple opaque controllers from anywhere in the home, and one shared
controller may be mapped to multiple rooms. Derivation separates each room/controller pair.
Periodic unchanged device-state points remain Console-owned raw history; only their
bounded sufficient statistics and compacted manual evidence cross the Agent adapter.
