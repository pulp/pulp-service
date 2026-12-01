# agent-splunk

An AI agent that queries the Akamai edge logs in Sumo Logic for 5xx errors, analyzes them using an LLM (Claude or Gemini via Vertex AI), and automatically creates or updates Jira issues based on the findings.

## Request tracing

For each 5xx error group seen at the Akamai edge, the agent traces sample requests across the three hops
and reports which one emitted the error (`akamai-edge`, `nsgw`, `pulp-api`, `pulp-content`). `pulp-worker` never
answers HTTP requests, so it is never the origin; it is reported as a contributing cause when a worker task in the
same domain overlaps a timed-out request:

```
client → Akamai (Sumo Logic: _index=rh_akamai) → NSGW Envoy gateway (CloudWatch: <cluster>.openshift-ingress) → Pulp (CloudWatch: <cluster>.pulp-<env>)
```

| Tool | Data source |
|---|---|
| `sumo_search` (`shared/sumo`) | Akamai DataStream access logs (Sumo Logic `_index=rh_akamai`; lowercase fields `reqhost`, `reqpath`, `statuscode`) |
| `cloudwatch_trace_logs` `source=nsgw` | `pulpp01ue1.openshift-ingress` / `pulps01ue1.openshift-ingress` (gateway pods only) |
| `cloudwatch_trace_logs` `source=pulp` | `crcp01ue1.pulp-prod`, `pulpp01ue1.pulp-prod` / `crcs02ue1.pulp-stage`, `pulps01ue1.pulp-stage` |

Requests are correlated by method, path, and timestamp (± 2 min); the Akamai client IP appears in the
Envoy `x-forwarded-for` field, and pulp-api correlation IDs link the access line to tracebacks.
The origin is decided from the Envoy response flags and details (see `skills/trace-requests.md`,
which is embedded into the system prompt). An unconfirmed origin is reported as `unknown`.

## Jira deduplication

The model only extracts the raw attributes of each error group (origin, method, status, a sample request path,
the distribution base path, and the error signature). Whether an issue already exists is decided in Go
(`jira/errorkey.go`, `jira/errorissue.go`), not by a model-written JQL search:

| Label | Derived from | Groups |
|---|---|---|
| `agent-splunk` | always set | every issue the agent creates |
| `splunk-key-<hash>` | origin + method + exact status + normalized path (ids, UUIDs, digests → placeholders; content file paths → `<file>`; domain and distribution base path literal) | one endpoint |
| `splunk-sig-<hash>` | origin + error type + normalized message (ids, digests, numbers stripped), e.g. `UnboundLocalError` + `cannot access local variable '_' ...` | one code bug on any number of endpoints |

- `jira_find_error_issue` looks up the open issues carrying either label (plus legacy agent issues whose summary
  starts with `[origin] [METHOD] [status] <path>:`) and tells the model where to record the occurrence.
- `jira_record_error_occurrence` comments on a matching issue and adds the key label to it (and the signature label,
  unless the issue already tracks a different signature), so the next lookup for that path finds it directly. It
  refuses non-matching, `triaged` and closed issues, and issues outside the `PULP` project.
- `jira_create_error_issue` builds the summary and the "Issue key" section, sets both labels, and refuses to create
  an issue when one already matches the key or the signature (including issues created earlier in the same run,
  which JQL search may not have indexed yet). There is no generic create-issue tool, so every issue the agent
  creates carries `agent-splunk` and its `splunk-key-<hash>` label.
- `jira_edit_issue` keeps the `agent-splunk`, `splunk-key-*` and `splunk-sig-*` labels when the model replaces an
  issue's labels.

Content paths always need the distribution base path, so a distribution and its subdirectories get one key. A lookup
fails instead of returning a partial result when the search exceeds 1,000 issues. Credentials in error messages
(auth headers, `key=value` secrets, URL user info, long opaque tokens) are redacted before the message is hashed or
written into an issue. New issues get the `services` component.

A signature is only used when both the error type and a message are known: a bare type such as `TimeoutError` is too
generic to group on. To fold an existing issue into the signature grouping, add its `splunk-sig-<hash>` label (shown
in the "Issue key" section of any issue created with that signature).

CloudWatch is optional: without AWS credentials, the agent still analyzes the Akamai logs but reports the origin as
`unknown (trace unavailable)`.

## Prerequisites

- Go 1.25+
- Google Cloud credentials configured (for Vertex AI access)
- A Sumo Logic access ID/key with read access to `_index=rh_akamai`
- A Jira Cloud instance with API token access

## Environment Variables

| Variable | Description |
|---|---|
| `ANTHROPIC_VERTEX_PROJECT_ID` | Google Cloud project ID for Vertex AI |
| `CLOUD_ML_REGION` | Vertex AI region (default: `us-east5`) |
| `SUMO_API_URL` | Sumo Logic API endpoint for the deployment (e.g. `https://api.sumologic.com`, `https://api.us2.sumologic.com`) |
| `SUMO_ACCESS_ID` | Sumo Logic access ID |
| `SUMO_ACCESS_KEY` | Sumo Logic access key |
| `JIRA_URL` | Jira instance URL (e.g. `https://redhat.atlassian.net`) |
| `JIRA_API_TOKEN` | Jira credentials in `email:api_token` format (e.g. `user@company.com:ATATT3x...`) |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` | Optional. Read-only credentials for the `app-sre-logs` AWS account (`us-east-1`) to trace requests through the NSGW and Pulp logs. Locally: `rh-aws-saml-login app-sre-logs` |

## Usage

```bash
# Build (agent-splunk is not part of tools/agents/go.work)
GOWORK=off go build -o agent-splunk .

# Test
GOWORK=off go test ./...

# Run with defaults (Claude, Akamai 5xx errors in the last hour)
./agent-splunk

# Run with a custom question
./agent-splunk -question "check for 5xx errors in the last 30 minutes"

# Dry run: analysis and request tracing only, no Jira issues searched/created/commented
# (Jira tools are not registered, so JIRA_URL / JIRA_API_TOKEN are not needed)
./agent-splunk --dry-run

# Run with Gemini
./agent-splunk -model gemini-2.5-pro
```

### Container

```bash
# from tools/agents (the build needs ../shared)
podman build -f agent-splunk/Containerfile -t agent-splunk .
podman run --env-file .env agent-splunk
```
