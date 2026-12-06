# Connection Manager — Configuration Contract (internal spec for docs)

Card `t_21dc7592` · grounded in `main` @ `a481961`
(`src/connection/topology.py`, `src/connection/profiles.py`,
`src/connection/ui/{editor,dialog}.py`). Complements — does not replace —
`CONNECTION_VALIDATION_MATRIX.md` (test-level error-message contract).

## 1. Supported connection types

One protocol (Redis), three topologies (`topology` key, string enum):

| `topology` | Client built | Notes |
|---|---|---|
| `"standalone"` *(default)* | `redis.Redis` to `host:port/db` | one cached client |
| `"cluster"` | `redis.cluster.RedisCluster` | seeded from `cluster.seeds`, falls back to `host:port` |
| `"sentinel"` | `redis.sentinel.Sentinel` → `master_for(service_name)` | master resolved via quorum; failover handled |

Values are trimmed and lower-cased on parse (`" Cluster "` → `cluster`).
Anything else raises `TopologyConfigError`.

## 2. Keys, required/optional, defaults

All keys optional at the model layer; `name` non-empty + unique is enforced
at the store layer (save) and form layer (UI). Unknown keys are **rejected**
(typo protection) — `"pasword": "…"` fails loudly.

### Flat keys (top level)

| Key | Type | Default | Validation |
|---|---|---|---|
| `name` | string | `""` | store: non-empty, unique case-insensitively; UI: required, dup-checked via hook |
| `topology` | `"standalone"\|`"cluster"`\|`"sentinel"` | `"standalone"` | unknown value rejected |
| `host` | string | `"localhost"` | UI: non-empty (except sentinel), no spaces |
| `port` | int | `6379` | 1–65535, bool rejected; UI-only for sentinel |
| `db` | int | `0` | ≥ 0; **not sent to cluster clients** |
| `username` | string\|null | `null` | ACL username (Redis ≥ 6); omitted from kwargs when null |
| `password` | string\|null | `null` | ACL password / legacy AUTH; masked in reprs |
| `tls` | bool | `false` | gates all TLS keys (see §3) |
| `tls_ca_certs` | string\|null | `null` | CA bundle path → `ssl_ca_certs` |
| `tls_certfile` | string\|null | `null` | client cert → `ssl_certfile`; needs `tls_keyfile` |
| `tls_keyfile` | string\|null | `null` | client key → `ssl_keyfile`; needs `tls_certfile` |
| `tls_check_hostname` | bool | `true` | → `ssl_check_hostname`; set false only for self-signed lab servers |
| `socket_timeout` | float\|null | `null` | seconds, > 0 when set |
| `socket_connect_timeout` | float\|null | `null` | seconds, > 0 when set |
| `decode_responses` | bool | `true` | forwarded verbatim |

### `cluster` section (optional; auto-created as `{}` when topology is cluster)

| Key | Type | Default | Notes |
|---|---|---|---|
| `seeds` | list of endpoints | `[]` | empty legal → `host:port` becomes the single seed |
| `retry_attempts` | int\|null | `null` | ≥ 0 → `cluster_error_retry_attempts` |
| `require_full_coverage` | bool\|null | `null` | forwarded when set |

### `sentinel` section (required iff topology is `"sentinel"`; invalid elsewhere)

| Key | Type | Default | Notes |
|---|---|---|---|
| `sentinels` | list of endpoints, ≥ 1 | — | required; tried in order until one answers |
| `service_name` | string | `""` → rejected if blank | e.g. `"mymaster"` |
| `socket_timeout` | float\|null | `1.0` | per-Sentinel RPC timeout (distinct from flat key) |
| `sentinel_username` | string\|null | `null` | ACL for the *Sentinels themselves* |
| `sentinel_password` | string\|null | `null` | ditto; masked in reprs |

**Endpoint format** (items of `seeds`/`sentinels`): `"host"`, `"host:port"`
(port default 6379), IPv6 `"[::1]:6379"`, or `{"host": …, "port": …}`.
UI text fields split on commas/semicolons/whitespace.

## 3. TLS options

- Enabled only by flat `"tls": true` (or nested `{"tls": {"enabled": true, …}}`).
  With TLS off, `tls_*` paths are **silently stripped** to a bare disabled
  config (`TlsOptions(enabled=False)`) — the audited M2 behaviour.
- Client-cert pairing is validated: setting `tls_certfile` without
  `tls_keyfile` (or reverse) raises at load/save time.
- Verification: hostname verification defaults **on**
  (`tls_check_hostname`, maps to redis-py `ssl_check_hostname`). CA pinning
  via `tls_ca_certs`. Model layer does not read the files; the UI form
  checks *existence only* (disable with `verify_tls_paths=False` when cert
  material lives off-machine). File *content* is never parsed or validated.
- No TLS/SSL protocol version is pinned anywhere — redis-py defaults apply
  (OS OpenSSL negotiation). Do not promise "TLS 1.2/1.3 selectable" in docs.
- SNI follows hostname verification in redis-py; there is no separate key.

## 4. ACL options

The manager **consumes** Redis ACL credentials; it does **not** manage ACL
rules (no `ACL SETUSER`, no allow/deny rule editing, no permission listing —
server-side ACL policy is out of scope for the config contract):

- `username` + `password`: Redis 6+ ACL user / legacy password. Omitted
  individually from redis-py kwargs when null (so password-only or
  user-with-empty-password both work).
- Sentinel nodes may have their own ACL: `sentinel_username` /
  `sentinel_password`. These are forwarded under redis-py's
  `sentinel_kwargs` (a top-level password authenticates only the
  `master_for` clients, not the Sentinels — redis-py 8.2 behaviour, verified live).

## 5. File format

`~/.redis_explorer/connections.json` (resolved per call; honours `$HOME`),
schema-versioned envelope:

```json
{
  "version": 1,
  "profiles": []
}
```

Each item of `profiles` is one of the example objects in §5 below.

A bare top-level list of profile objects is also accepted on load (legacy /
hand-edited files) and normalised to the envelope by the next save. Any
other `version` value → `CorruptConnectionsFileError`.

### Example — minimal standalone

```json
{"name": "local", "host": "localhost", "port": 6379}
```

### Example — standalone + ACL + full TLS

```json
{
  "name": "prod-us", "topology": "standalone",
  "host": "redis.internal", "port": 6380, "db": 2,
  "username": "explorer", "password": "***",
  "tls": true,
  "tls_ca_certs": "/etc/ssl/certs/redis-ca.pem",
  "tls_certfile": "/etc/ssl/clients/explorer-cert.pem",
  "tls_keyfile": "/etc/ssl/clients/explorer-key.pem",
  "tls_check_hostname": true,
  "socket_timeout": 5.0, "socket_connect_timeout": 2.5
}
```

### Example — Cluster

```json
{
  "name": "prod-cluster", "topology": "cluster",
  "host": "10.0.0.1", "port": 6379,
  "username": "explorer", "password": "***",
  "tls": true, "tls_ca_certs": "/ca.pem",
  "cluster": {"seeds": ["10.0.0.1:6379", "10.0.0.2:6379"], "retry_attempts": 3}
}
```

### Example — Sentinel (Sentinel ACL + mastered instance credentials)

```json
{
  "name": "ha-main", "topology": "sentinel",
  "username": "appuser", "password": "***",
  "tls": true, "tls_ca_certs": "/ca.pem",
  "sentinel": {
    "sentinels": ["10.0.0.1:26379", "10.0.0.2:26379"],
    "service_name": "mymaster",
    "sentinel_username": "sentinel-ro", "sentinel_password": "***"
  }
}
```

All four snippets load via `ConnectionConfig.from_dict()` (each is a
`profiles.save_profiles` entry; see §6 test note).

## 6. Constraints & gotchas

- **Plaintext credentials at rest** — by design for a local desktop tool.
  Mitigated: file written `0600` via atomic temp-file + `os.replace`
  (readers never see partial writes; failed saves keep the old file). Disk
  encryption is the user's OS responsibility.
- **Secrets never in logs/reprs/exception text**: reprs mask with
  `'***'`; foreign error strings pass through `redact()`; only
  `to_dict()`/the JSON file carry plaintext (full-fidelity round-trip).
- **Name uniqueness** is case-insensitive (`Prod` ≡ `prod`) and enforced at
  save time (`ProfileValidationError`), *not* by the model — a single
  config may have an empty name in code.
- **Typo keys never vanish silently**: unknown top-level or section keys
  raise on load *and* save.
- **`"tls": "no"` is truthy** (coerced with `bool()`); only falsy JSON
  values disable TLS. Pin `false`, not `"false"`.
- **TLS-off stripping**: enabling-then-disabling in the editor drops path
  values on rebuild (`to_dict()` shows nulls) — paths aren't remembered.
- **One bad entry doesn't hide the rest**: load skips an invalid profile
  with a redacted warning log; only whole-file corruption raises. Entry
  order is preserved (the UI list order).
- `db` is ignored on cluster connections; `cluster.seeds: []` is legal
  (falls back to `host`/`port`).
- Sentinel ↔ section cross-validation both ways: topology sentinel without
  a `sentinel` section → error; a `sentinel` section on standalone/cluster
  → error.
- Two distinct socket timeouts exist: flat `socket_timeout` (data clients)
  and `sentinel.socket_timeout` (per-Sentinel RPC, default 1.0). Don't
  conflate them in user docs.
- Runtime behaviour is *typed errors*, not silent `False`: no
  `test_connection(profile) -> bool` API exists; live-connect errors
  surface as `MasterResolutionError` / `ClusterDiscoveryError` /
  redis-py exceptions via `TopologyConnectionManager`.

## 7. Documentation surface

Suggested docs/ placement (owned by @documentation): user_guide §Connections
← §1–§5 of this file (user-facing keys, examples); api_reference ←
`ConnectionConfig` / `TlsOptions` / `ClusterOptions` / `SentinelOptions` /
`TopologyConnectionManager` docstrings, which are authoritative for
signatures; developer_guide ← layering (model L1 → store L2 → form L3 →
view L4 → runtime L5) per `CONNECTION_VALIDATION_MATRIX.md`.
