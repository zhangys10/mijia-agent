# Deployment and rollback

## Configuration ownership

| Variable | Console | Makers adapter | Python |
|---|---|---|---|
| `XIAOMI_SESSION_SECRET`, `AI_PRINCIPAL_SECRET` | Yes | Never | Never |
| `AI_QUOTA_*`, KV binding | Yes (`AI_QUOTA_ENABLED=false` defers enforcement in remote mode too) | No | No |
| `AI_AGENT_BASE_URL` | New adapter's HTTPS origin | No | No |
| `AI_AGENT_INTERNAL_SECRET` | Sends | Verifies | No |
| `AI_AUTOMATION_TOKEN_SECRET` | Issues and verifies short-lived Web/Siri automation tokens | No | No |
| `AI_AUTOMATION_TOKEN_KEY_ID` | Optional token key version; issuer/verifier values must match | No | No |
| `MIJIA_CONSOLE_BASE_URL` | No | Uses | Uses |
| `AI_TOOLS_INTERNAL_SECRET` | Verifies | Sends | Sends |
| `AI_PYTHON_BASE_URL` | No | Uses (`https://<makers-host>/api`) | No |
| `AI_PYTHON_INTERNAL_SECRET` | No | Sends | Verifies |
| `AI_GATEWAY_API_KEY`, `AI_GATEWAY_BASE_URL`, `AI_GATEWAY_MODEL` | Retire after cutover | Not needed | Yes |
| `AI_GATEWAY_ALLOWED_MODELS` | — | — | Optional; defaults to configured model only |
| `AI_GATEWAY_TIMEOUT_MS` | — | — | Optional Gateway request timeout; defaults to 10000 ms and must remain below the assistant turn budget |
| `AI_ASSISTANT_MAX_OUTPUT_TOKENS` | — | — | Canonical assistant completion limit; defaults 512 |
| `AI_CAIYUN_BASE_URL`, `AI_CAIYUN_APP_KEY`, `AI_CAIYUN_APP_SECRET` | — | — | Required together to enable Caiyun Weather v2.6’s signed App Key/App Secret mode; no token auth or provider fallback |
| `AI_AMAP_BASE_URL`, `AI_AMAP_API_KEY`, `AI_AMAP_PRIVATE_KEY` | — | — | Required together with Caiyun to resolve mainland-China city and district names; the private key is used only server-side to generate AMap `sig` |
| `AI_WEATHER_TIMEOUT_MS`, `AI_WEATHER_CACHE_TTL_SECONDS` | — | — | Defaults 3000 ms and 300 seconds; values are bounded to 100–3000 ms and 60–600 seconds |
| `AI_SCENE_ACTION_LEDGER_STORE` | Console Blob namespace; defaults to `mijia-ai-scene-actions-v1` | No | No |
| `AI_ACTION_LEDGER_STORE` | Preferred generalized Console Blob namespace; legacy scene variable is a fallback | No | No |
| `AI_ACTION_AUTHORIZATION_SECRET` | Signs short-lived action tickets; legacy scene secret is a scene fallback | No | No |
| `AI_SCENE_EXECUTION_ENABLED` | Keep unset/`false` until all [Phase 3 executor gates](./TODO.md) pass | No | No |
| `AI_DEVICE_EXECUTION_ENABLED` | Keep unset/`false` until all [device executor gates](./TODO.md) pass | No | No |
| `AI_ENVIRONMENT` | `development`, `preview`, or `production` | `development`, `preview`, or `production` | `development`, `preview`, or `production`; defaults to production |

Use distinct secrets across service boundaries and environments. Python validates the
Python/tool secrets are at least 32 characters and distinct. Configure the same separation
for the console→Makers secret operationally. Use high-entropy generated values; do not
commit them. Gateway credentials are injected explicitly into the Python Cloud Function;
Makers Agent environment variables do not automatically become Cloud Function variables.

Python service URLs require HTTPS; development permits HTTP only on localhost/127.0.0.1.
Clients do not follow redirects carrying Authorization. Disable body/header logging in
proxies and tracing; access logs should not capture bindings or user text.

## Sequence

1. Run `npm run build --prefix adapters/edgeone` to sync `src/mijia_agent` into
   `adapters/edgeone/cloud-functions/api/mijia_agent`.
2. Set the new Makers project root to `adapters/edgeone`; link the correct development
   project and deploy the Agents plus Cloud Functions configuration. The root must keep
   `edgeone.json`, `agents/`, and `cloud-functions/` together. Configure Python's
   environment variables on `cloud-functions/api`, including Gateway credentials.
3. Verify Agents capability, routing, `context.store`, cancellation, `/api/healthz`,
   and `/api/internal/v1/assistant` ingress controls.
4. Test console→adapter→Python→Gateway and Python→console discovery with fake data.
5. Set console `AI_AGENT_BASE_URL` to the new Makers origin and keep the BYOK UI closed. Public Web Chat paths stay unchanged. For the quota-deferred
   development cutover, also set console `AI_QUOTA_ENABLED=false`: the console synthesizes
   disabled quota summaries and requires no adapter quota surface. Do not claim cost
   protection in this mode.
6. Complete execution/state/quota gates in TODO.md before any production cutover.

### Canonical token-envelope rollout

Deploy the Web console and Makers adapter changes as one coordinated release. The Web console
now sends `automationToken`, and the adapter rejects the retiring `sessionBinding` field; a
partially deployed pair therefore fails closed with `AI_INVALID_REQUEST` rather than using a
second authorization path. Ensure the console has `AI_AUTOMATION_TOKEN_SECRET` before rollout
and any configured `AI_AUTOMATION_TOKEN_KEY_ID` is the
same for `/api/ai/chat`, `/api/ai/tools`, and offline token generation. Edge Functions receive
these values through `context.env`; token issuance and verification must not depend on Node's
`process.env`. Redeploy the console after changing bindings, then verify a read-only home question
produces a successful `authorize` tool call followed by the selected home-read tool. Python
receives the opaque token only through the adapter and never logs it or sends it to the model.

## EdgeOne Cloud Functions

The Python service is deployed through `cloud-functions/api/index.py` as an ASGI
FastAPI application. Canonical external routes are `/api/healthz` and
`/api/internal/v1/assistant`;
EdgeOne strips `/api` before dispatch, so the Python routes stay unchanged. Set the
adapter's `AI_PYTHON_BASE_URL` to `https://<makers-host>/api`.

`cloud-functions/requirements.txt` pins the direct runtime dependencies
`fastapi==0.141.1` and `httpx==0.28.1`. The generated
`cloud-functions/api/mijia_agent` mirror is ignored by Git and must be rebuilt after
Python source changes. The included Dockerfile remains a local standalone/fallback
host; it is not the EdgeOne deployment path.

The companion console's Phase 2 exposure record uses the EdgeOne Makers Blob namespace
`mijia-ai-assistant-exposure-v1`. Its first authenticated settings request creates the
namespace. Home-exposure reads use Blob strong consistency; EdgeOne KV is not used for
authorization or exposure state. Keep scene execution disabled.
Each accepted exposure update also appends an immutable Blob audit record with the
server-derived actor principal, prior and new revisions, room-metric grants, and
selected-device count. Audit records contain no raw device IDs and are never returned
to the model or browser.

Use `npm run build` as EdgeOne's custom build command. EdgeOne detects
`adapters/edgeone/package.json` and executes the command from that directory; adding
`--prefix adapters/edgeone` there doubles the path. The generated Python builder output
is expected at `.edgeone/cloud-functions/api-python/api/`, and the runtime imports the
auxiliary package as `api.mijia_agent`.

The project's prior contract used `agents.framework=openai-agents-sdk`, `dir=agents`,
`timeout=60`, file routes and the `Makers-Conversation-Id` header. The standalone adapter
config carries that baseline forward. The EdgeOne Cloud Functions file routing, ASGI
entry, dependency merging, and build exclusions follow Tencent's current documentation,
but no live project deployment or function invocation has been performed.

## Rollback

Unset `AI_AGENT_BASE_URL` to route the console back to its same-project Agent implementation. Do not serve both writers for the
same command namespace. If a command is uncertain, inspect its executor receipt before
retrying on either backend. Quota remains a console-owned policy: disabled mode has no
ledger to reset; restoring enforcement requires a verified local KV configuration.

New Makers project histories are separate; no automatic cross-project memory migration
is promised. Principal rotation changes user IDs and requires an explicit quota/history plan.

## Climate profile deployment

The Console uses Blob store `mijia-ai-climate-memory-v1` (override with
`AI_CLIMATE_MEMORY_STORE`) and encrypted scheduled-session store
`mijia-xiaomi-scheduled-sessions-v1` (override with
`AI_XIAOMI_SCHEDULED_SESSION_STORE`) plus the existing Agent URL and internal secret.
The Console schedule runs once daily at 02:00 Asia/Shanghai; users must sign in again after
the seven-day Xiaomi binding expires. Deploy Console and Agent routes together because the
derivation request now uses the compact `cells` contract. Phase 1 has no climate execution flag. Follow
`docs/climate-profile-phase-1-validation.md` before enabling sampling.
