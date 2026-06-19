# consul-client-tail

A read-only liveness tail of the local access path on each Consul **client** named
in an inventory, for use during a rolling server upgrade. It answers the one
question the servers cannot: does each client still serve its apps?

Per client it reads the same local paths a consumer uses (Nomad, Traefik, nginx +
consul-template):

- **kv**: `GET /v1/kv/<key>`, the forward read path to the servers.
- **service**: `GET /v1/health/service/<name>?passing`, the catalog/health read.
- **dns**: `<name>` resolved over the agent's DNS port, service discovery.

plus the agent's own checks (`GET /v1/agent/checks`). Node failure and a service's
healthy count are already visible from the servers
([consul-server-tail](https://github.com/zinrai/consul-server-tail),
[consul-state-verify](https://github.com/zinrai/consul-state-verify)); this tool
covers only the residual that is irreducibly client-local.

## Usage

```
consul-client-tail --inventory inventory.json
```

The inventory is the only input that defines what to probe. `--interval` (default
5s) and `--timeout` (default 2.0s) are optional. The tool tails: it prints each
client's line once at start, then again only when that client's set of failing
probes changes, so a clean window stays quiet and a blip stands out.

## inventory.json

Each client lists where to reach it and the KV keys, services, and DNS names to
probe on it. These differ per client (a Traefik host and an nginx host watch
different things):

```json
{
  "clients": [
    {
      "http": "10.0.0.21:8500",
      "dns":  "10.0.0.21:8600",
      "probe": {
        "kv":       ["app/config", "db/primary/dsn"],
        "services": ["web", "api"],
        "dns":      ["web.service.consul", "api.service.consul"]
      }
    },
    {
      "http": "10.0.0.22:8500",
      "dns":  "10.0.0.22:8600",
      "probe": {
        "kv":       ["nginx/site"],
        "services": ["web"],
        "dns":      ["web.service.consul"]
      }
    }
  ]
}
```

`http` and `dns` say where to reach the agent; `probe` says what to read there:

- **http**: the client agent's HTTP address (required).
- **dns**: its DNS address (required when `probe.dns` is set).
- **probe.kv**: keys read via `GET /v1/kv/<key>`.
- **probe.services**: names read via `GET /v1/health/service/<name>?passing`.
- **probe.dns**: names resolved over the agent's `dns` address.

Any `probe` list may be omitted. The agent's own checks are probed regardless.

Run it where the client APIs are reachable: on a deployment that binds client
agents to `127.0.0.1`, run it on the client host against `127.0.0.1`; where the
agents are reachable from a monitoring host, point it at all of them from there.

## What it shows

```
02:16:46  consul-client-tail  2 client(s), every 5s
02:16:46  OK    10.0.0.21:8500
02:16:46  OK    10.0.0.22:8500
02:17:43  FAIL  10.0.0.21:8500
    kv app/config: HTTP 500
```

A client line reappears only when its failure set changes: a probe that starts
failing, one that recovers, or a different probe failing. `kv ... HTTP 500` during
a server replacement is the transient forward-read blip this tool exists to catch.
A `missing (404)` means the key is gone, so declare KV keys that normal operations
keep.

## Requirements

Python 3, standard library only (no third-party packages). HTTP access to each
client agent, and UDP access to its DNS port when `dns_names` is used. No ACL token
assumed.

## License

This project is licensed under the [MIT License](./LICENSE).
