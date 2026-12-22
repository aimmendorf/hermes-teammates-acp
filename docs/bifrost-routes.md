# Optional Bifrost teammates

These are examples, not installed roles. The default 14-role roster is unchanged.
Add only the entries you want to an operator-controlled supervised roster. Choose
an allowed model for each role. Do not supply `toolsets`,
`reasoning_effort`, `web_research` or any other admission flag.

```yaml
teammates:
  local_reader:
    route: bifrost-local
    model: local-llama-swap/qwen9
    access: read_only
    automatic_context: true
    instructions: Review only the provided inputs. State what you could not verify.
  local_writer:
    route: bifrost-local
    model: local-llama-swap/gemma12-q4
    access: scoped_write
    staged_writer: true
    instructions: Propose a small fix with a regression test.
  public_answer:
    route: bifrost-free
    model: free-fast
    access: public_only
    automatic_public: true
    instructions: Answer only the public question from the supplied brief.
```

## Choosing a route

In ProviderRouter's 18-case RX 9070 XT run (llama.cpp Vulkan b13580),
`local-llama-swap/qwen9` was the pick for private review, JSON and long context,
and `local-llama-swap/gemma12-q4` for private staged coding with strict JSON Schema.
For lower latency, try `local-llama-swap/qwen9-fast` or `local-llama-swap/gemma26-fast`.
These are hardware-specific recommendations, not changes to the default roster.

For public questions, `free-fast`, `free-structured` and `free-balanced` are
failover aliases defined in `spec.json` under `routing_aliases`. Before dispatch,
the plugin checks the alias's `free-cloud` virtual key and validates its primary
and **every** fallback. Each target must name an allowed free-cloud provider
with zero retries and a model on both the provider and virtual-key allowlists.
One invalid target blocks the entire request. The plugin sends the alias unchanged
in one request; Bifrost handles failover. `Requested` identifies the configured
model or alias, and `Served` reports the model returned by the gateway.

To request a provider directly, use a qualified `model` instead, for example:

- `groq-free/qwen/qwen3.8-27b`
- `groq-free/openai/gpt-oss-120b`
- `cloudflare-free/@cf/openai/gpt-oss-120b`
- `kilo-free/kilo-auto/free`

Direct targets pass the same checks without consulting `routing_aliases`.

## What crosses the boundary

- **Local:** Explicit `context` and staged `read_paths` are private inputs. For a
  writer, give `source_root` and exact `writable_paths`, including any new files.
  No `edit_plan`. The 128 KiB cap includes UTF-8 JSON escaping and writer schema.
  The model must support strict JSON Schema. As with the Codex writer, invalid
  edits block the whole handoff. Review artifacts are not applied to the checkout.
- **Free cloud:** The goal, explicit nonempty `public_brief` and static role
  instructions are sent externally. Make all three public yourself; the plugin
  cannot detect private data pasted into them. No web access. Project paths,
  `context`, `edit_plan`, follow-ups and source runs are refused. The request
  builder never includes acceptance checks, revision feedback, board text, history,
  local paths or parent results. Provide any public revision details in a fresh
  public brief. The summary labels the requested alias and returned model.
- These roles use the same supervised card claim, stop, recovery and **Review**
  flow. They do not run a native agent, shell, tools or MCP. A dead owner is not
  replayed. A stop aborts the local HTTP wait; a provider may already have
  received the request. The plugin never retries or switches teammates.

## Transport and GPU

The trusted Windows operator provisions `%LOCALAPPDATA%\ProviderRouter\bifrost\spec.json`
and the two CurrentUser DPAPI files (`local-only.dpapi`, `free-cloud.dpapi`).
Only numeric IPv4 loopback is accepted for the gateway (default `127.0.0.1:8080`)
and local llama-swap backend (`127.0.0.1:8090`). This assumes the configured
loopback services and the OS account are trusted. Keep Bifrost governance on,
content logging off, route tiers separate and retries at zero. The key goes only
in the gateway `x-bf-vk` header. No HTTP proxies or redirects are followed.

Local models are pinned to `local-llama-swap/`; only that prefix may differ in
an answer. A local assignment **can use the GPU**. It checks `/health` before
sending inference. A 503 there or on local completion blocks the run with
`gpu_paused`; other health failures also block it. No cloud fallback. A bare
local name always gets the local prefix; it never selects a cloud alias.

The example ten-provider `free-cloud` key is configured for 250 requests per hour.
The plugin accepts an integer `request_max_limit` from 1 to 500 with a `1h`
reset; it does not raise the gateway's actual limit. A 429 ends that attempt.
Only final provider usage is recorded. Input excludes reported cached reads;
reasoning is part of output. Missing optional counters, including cache writes,
remain null. Never put credentials in roster YAML, tool arguments or a brief.

## Supplying the files yourself

No companion repository is required. Set these variables in the environment of
Hermes, not in a brief. The two files are independent.

**Routing.** Set `BIFROST_SPEC_DIR` to a trusted local directory containing
`spec.json` and the DPAPI key files above. Unset or empty uses
`%LOCALAPPDATA%\ProviderRouter\bifrost`; UNC overrides are refused. Provision
keys under the Windows account running Hermes (PowerShell `ConvertFrom-SecureString`
without `-Key`, saved as ASCII hex). Restrict write access to the directory.
This example describes policy the gateway must already enforce; the plugin does
not configure Bifrost or create credentials.

```json
{
  "gateway": {"host":"127.0.0.1", "port":8080, "enforce_governance_header":true, "disable_content_logging":true},
  "providers": {
    "local-llama-swap": {"tier":"local", "network_config":{"base_url":"http://127.0.0.1:8090", "max_retries":0}, "allowed_models":["qwen9","gemma12-q4"]},
    "groq-free": {"tier":"free-cloud", "network_config":{"max_retries":0}, "allowed_models":["qwen/qwen3.8-27b","openai/gpt-oss-120b"]}
  },
  "virtual_keys": {
    "local-only": {"tier":"local", "allowed_providers":["local-llama-swap"]},
    "free-cloud": {"tier":"free-cloud", "allowed_providers":["groq-free"], "allowed_models":["qwen/qwen3.8-27b","openai/gpt-oss-120b"], "request_max_limit":250, "request_reset_duration":"1h"}
  },
  "routing_aliases": {
    "free-fast": {"virtual_key":"free-cloud", "primary":"groq-free/qwen/qwen3.8-27b", "fallbacks":["groq-free/openai/gpt-oss-120b"]}
  }
}
```

**Advisory quota.** Set `PROVIDER_ROUTER_LATEST_SNAPSHOT` to a local **file**
(default `%LOCALAPPDATA%\ProviderRouter\latest-snapshot.json`). Any monitor can
publish UTF-8 JSON up to 64 KiB. Replace the example timestamps with real UTC
values. Missing, invalid or stale data (over 600 seconds old or more than 60
seconds ahead) yields `unknown`, never permission to dispatch. No keys belong
in the snapshot.

```json
{
  "schema_version": 1, "observed_utc": "2026-01-01T00:00:00Z",
  "gateway": {"status":"healthy", "configured_routes":{"virtual_keys":{
    "free-cloud":{"request_max_limit":250, "request_reset_duration":"1h"}
  }}},
  "local": {"llama_swap":{"status":"idle", "paused":false, "loaded_models":[]}},
  "paid": {"openai-codex":{"binding":"weekly", "buckets":{
    "weekly":{"effective_pct":75, "reset_utc":"2026-01-04T00:00:00Z"}
  }}}
}
```
