# Connection Validation Contract — Test Matrix (card t_e7fe9748)

Grounded in MANIFEST §1–§4 and the shipped code on `main`
(`topology.py` @ e0078e0-era, `profiles.py`, `ui/editor.py`, `ui/dialog.py`).
This document **supersedes** the 2026-12-02 matrix in the card thread, which
referenced a `test_connection(profile)` API that does not exist and expected
runtime errors (`ConnectionError`/`TypeError`) where the contract now defines
*validation* errors raised before any socket is opened.

Consumers: t_553e2c71 (`src/tests/test_connection.py`, @testing) and
t_9eef038c (M2 gate, ≥90% coverage on `src/connection`).

## 0. Layers and canonical errors

| # | Layer | Module / entry point | Rejects with |
|---|-------|----------------------|--------------|
| L1 | Model | `topology.ConnectionConfig.from_dict` / dataclass `__post_init__` | `TopologyConfigError` (⊂ `TopologyError`, `ValueError`) |
| L2 | Store | `profiles.save_profiles` / `load_profiles` | `ProfileValidationError`; `CorruptConnectionsFileError` |
| L3 | Form | `ui.editor.ConnectionEditorController.validate()` → `{field: msg}`; `build_profile()` | `ConnectionEditorError(errors)` (a `ValueError`) |
| L4 | View | `ui.dialog.ConnectionEditorDialog` (thin Tk shell, hooks `is_name_taken`, `on_test`) | inline red error list; never a partial result |
| L5 | Runtime | `topology.TopologyConnectionManager` (`build_client`, `resolve_master`, `execute_with_failover`) | `MasterResolutionError`, `ClusterDiscoveryError` |

Rulebook is single-source: L3's final legality check delegates to L1's
`from_dict`; anything L1 complains about surfaces in L3 under the `_model`
key. Tests must pin *both* the field-level messages and the delegation.

## 1. Field matrix (L1 model + L3 form)

`form msg` = exact `validate()` message; `model err` = `from_dict`/constructor
message substring. "—" = layer accepts it (rule lives elsewhere).

| Field | Valid example | Invalid / edge | Expected outcome |
|---|---|---|---|
| `name` | `"prod-us"` | `""` / `"   "` | L3: `name` → `"Profile name is required."`. L2 save: `ProfileValidationError` matching `"needs a non-empty name"`. **L1 accepts empty name** (persistence-only rule) — do not expect a model error. |
| `name` | distinct `"Local"` / `"cache"` | duplicate ignoring case (`"Prod"` vs `"prod"`) | L3 via `is_name_taken` hook: `"Profile name 'Prod' is already used."`; edit mode never flags the profile's own name. L2 save: `ProfileValidationError` matching `"duplicate profile name"`. Broken hook (raises) fails open, no crash. |
| `topology` | `"standalone"`/`"cluster"`/`"sentinel"`; `" Cluster "` coerced (strip+lower); `TopologyKind` instance | `"peers"`; non-string `3` | L1 `TopologyConfigError`: `"unknown topology 'peers' (expected one of: standalone, cluster, sentinel)"` / `"topology must be a string or TopologyKind"`. Editor `.topology` setter raises immediately on switch. |
| `topology`↔sections cross-check | `cluster` with no `cluster` section → auto-`ClusterOptions()` | `sentinel` kind without section; `sentinel` section on standalone/cluster | L1: `"requires a 'sentinel' options section"` / `"'sentinel' options are only valid with topology 'sentinel'"`. |
| `host` | `"localhost"`, `"redis.internal"`, IPv6 host | `""` (standalone); contains space | L3: `"Host is required."` / `"Host cannot contain spaces."` (`profile_dict` defaults blank→`"localhost"`; L1 itself does not check emptiness). Host optional in L3 for **sentinel** topology. |
| `port` | `6379`, `1`, `65535`; form string `"6379"` coerced to int | `"0"`, `"-1"`, `"65536"`, `"abc"`, float `63.79`, `True` (bool), `""` | L3: `"Port must be a whole number between 1 and 65535."`; L1: `"port must be an integer in 1..65535"` — bool **rejected** despite int-subclass. Port blank is legal in L3 only for sentinel. |
| `db` | `0`, `15`; form `""`→`0` | `"-1"`, `"1.5"`, `"x"`, `True` | L3: `"Database must be a whole number >= 0."`; L1: `"db must be an integer >= 0"` (bool rejected). |
| `username` | `"admin"` / omitted / form `""`→`None` | form `" admin "` trimmed | Carried into redis kwargs only when not None (`AuthOptions.to_redis_kwargs`). No type check at L1 — form always yields `str|None`; **do not** test non-string username (stale row). |
| `password` | `"s3cr3t"` / omitted (form `""`→`None`) | any value | Never echoed in error text; `repr(config)` shows `password='***'` (`None` when unset); `AuthOptions.password` and `SentinelOptions.sentinel_password` are `repr=False`; JSON round-trip **keeps** the plaintext (by design). |
| `tls` (flat bool) | `true`/`false` | truthy coercion edge: `"no"` → `bool("yes")`-style `True` in `from_dict` | Pin current contract: any non-empty string is enabled; L1 strips `ca_certs/certfile/keyfile` to a bare `TlsOptions(enabled=False)` when `tls.enabled is not True`. |
| TLS pairing | cert+key both set | certfile without keyfile (or reverse) | L1 `TlsOptions`: `"tls certfile and keyfile must be provided together"`; L3 reports under field `tls_certfile`: `"TLS certificate and key files must be set together."`. |
| TLS file paths | existing files (content not parsed — existence only) | nonexistent path while `verify_tls_paths=True` (default) | L3: `"<label> not found: <path>"` for each of CA / cert / key; with `verify_tls_paths=False` accepted untouched (remote material). Ignored entirely when TLS off. |
| `tls_check_hostname` | default `True`; explicit `False` self-signed lab | — | Maps to redis-py `ssl_check_hostname` in `TlsOptions.to_redis_kwargs()` (test kwargs dict, not a live handshake). |
| `socket_timeout`, `socket_connect_timeout` | `5.0`, `"1.5"`→float, blank→`None` | `"0"`, `"-1"`, `"abc"` (form reports; `_maybe_float` collapses junk to None so only the message guards) | L3: `"Socket timeout must be a positive number of seconds, or blank."` / `"Connect timeout …"`; L1: `"must be a positive number or None"`. |
| `decode_responses` | default `True` | — | Forwarded verbatim to client kwargs. |
| `cluster.seeds` | `["10.0.0.1:6379", "10.0.0.2"]`; form text `"a:1, b:2"`/`;`/newline-separated; bare host defaults 6379; IPv6 `"[::1]:6380"` | `"host:notaport"`, `""` endpoint, 3-sequence | `Endpoint.parse` → `TopologyConfigError "invalid endpoint …"`; L3 under `cluster_seeds`: `"Invalid seed node '…' — use host or host:port (comma-separated)."` Empty seeds legal (config host/port become the single seed via `startup_nodes`). |
| `cluster.retry_attempts` | `0`, `3` | `"-1"`, `"x"` | L3: `"Cluster retry attempts must be a whole number >= 0."`; L1: `"retry_attempts must be >= 0"` (bool rejected). Maps to `cluster_error_retry_attempts`. |
| `sentinel.sentinels` | ≥1 endpoint | none/empty list | L1: `"sentinel 'sentinels' needs at least one host:port endpoint"`; L3: `"Sentinel endpoints are required (host:port, comma-separated)."` plus per-item `"Invalid sentinel endpoint …"`. |
| `sentinel.service_name` | `"mymaster"` | `""`/whitespace | L1: `"sentinel 'service_name' is required (e.g. 'mymaster')"`; L3 same wording under its field. |
| unknown keys | — | top-level `"pasword": …`; section key `{"cluster": {"seed": …}}`; `from_dict("not-a-dict")` | L1: `"unknown connection profile keys: pasword"` / `"unknown keys in 'cluster': seed"` / `"connection profile must be a dict"`. Typos must **surface**, never silently vanish. |
| nested `tls` dict form | `{"tls": {"enabled": true, "check_hostname": false}}` | unknown key inside → plain `TypeError` from `TlsOptions(**…)` | Pinned behaviour: L2 entry-belt skips the bad entry with a redacted warning; L3 reports it under `_model`. |
| round-trip | every topology incl. TLS + ACL + sections | — | `from_dict(cfg.to_dict()) == cfg` for standalone/cluster/sentinel; `to_dict()` carries plaintext password (full-fidelity) while repr masks. |

## 2. Store matrix (L2, `profiles.py`)

`load_profiles(path)` — path always injected (`tmp_path`);
`default_connections_path()` resolves `~/.redis_explorer/connections.json`
**per call** → monkeypatch `HOME` (or `Path.home`) to test the default.

| Case | Input | Expected |
|---|---|---|
| missing file | path does not exist | `[]`, no exception |
| empty / whitespace file | `""`, `"   \n"` | `[]` |
| invalid JSON | `"{oops"` | `CorruptConnectionsFileError`; message names path + reason, **not** contents |
| unsupported version | `{"version": 99, "profiles": []}` | `CorruptConnectionsFileError` with `"unsupported profiles file version 99"` |
| wrong shape | `{"profiles": {}}`, `"scalar"` | `…'profiles' must be a list…` / `expected a JSON object or list` |
| legacy bare list | `[ {...}, ... ]` | accepted, order preserved (normalised by next save) |
| bad entry among good | `[{good}, "str", {bad-port}, {good}]` | valid neighbours load **in order**; bad entries skipped with redacted warning (no exception) |
| secret hygiene | JSON error reason containing `password=abc` | log/exception text shows `password=***` via `redact()`; test the regex directly (`password/passwd/secret/token/api_key`, case-insensitive, 200-char cap) |

`save_profiles(profiles, path)` —

| Case | Input | Expected |
|---|---|---|
| happy path | list of `ConnectionProfile` (or plain dicts via `from_dict`) | file written, `{"version": 1, "profiles": […]}`, returns target `Path`; round-trip equality incl. TLS/ACL/topology sections |
| scalar instead of sequence | one profile / one Mapping | `ProfileValidationError` matching `"expects a sequence of profiles"` |
| blank name | `name=""` | `ProfileValidationError` `"needs a non-empty name"`; **nothing written** (validate before write) |
| duplicate name | `"Prod"` + `"prod"` | `ProfileValidationError` `"duplicate profile name"`; nothing written |
| bad Mapping entry | `{"port": 0}` | `ProfileValidationError` `"profile #N: …"` wrapping the L1 message, redacted |
| perms / atomicity | save to fresh dir | file mode `0600`; no leftover `.tmp*`; failed save (e.g. unserialisable later step or read-only dir) leaves previous file intact; `os.replace` is the commit point |

## 3. Interactions that must be mocked (deterministic, offline)

| Interaction | Isolation mechanism (required) |
|---|---|
| Redis server I/O (`redis.Redis`) | **Inject** `TopologyConnectionManager(cfg, redis_client_factory=fake)`; assert the kwargs the factory receives (`host, port, db, decode_responses, timeouts, username/password, ssl*`). Never open sockets; never patch `socket` globally. `mocker.patch("redis.Redis")` is acceptable only to pin `_default_standalone_factory` wiring. |
| Redis Cluster (`RedisCluster`) | inject `cluster_client_factory`; expect `startup_nodes=[{"host","port"},…]` (seeds or host/port fallback) and no `db`. `discover_cluster_nodes` fed with canned `CLUSTER NODES` text via a fake client's `execute_command`/`cluster_nodes`. |
| Sentinel (`Sentinel`) | inject `sentinel_factory` returning fakes: `discover_master(service) -> (host, port)`, `master_for(service, **kwargs)`; cover rotation to the next sentinel after failure, all-fail → `MasterResolutionError`, caching (`refresh=False`), failover event on moved master, and that ACL creds are nested under `sentinel_kwargs` (live-redis-py behaviour pinned in `_sentinel_kwargs`). |
| Failover notification | capture `FailoverEvent(previous, current, reason)` through the `on_event` callback + `manager.failover_count`. |
| TLS certificate files | editor/store only check existence — create empty dummy files under `tmp_path`; no PEM parsing, no certgen. |
| Profile storage ("key storage") | every test passes an explicit `tmp_path` path; `~/.redis_explorer/connections.json` must never be touched (monkeypatch `HOME` for default-path tests only). |
| Tk dialog / key-browser UI | connection validation never calls the key browser — assert *absence* by not needing it. Dialog-level cases use the session-scoped offscreen `tk_root` fixture from root `conftest.py`, guarded by `skipif(not TK_AVAILABLE)`; drive widgets programmatically, inject `on_test` as a recording fake (returns truthy / returns `False` → `"Test failed."` / raises → redacted `"Test failed: …"`). |
| Time | none needed — `sentinel.socket_timeout=1.0` is only forwarded as a kwarg; no sleeps or polling. |

## 4. Required pytest cases for `src/tests/test_connection.py` (t_553e2c71)

Parametrise wherever a column exists. Coverage of these is the M2 acceptance
surface; deep module suites stay canonical.

- **CV-MODEL-01** `from_dict` valid: legacy flat M2 profile (no `topology`
  key) loads as standalone with defaults — 6379/db0/tls off.
- **CV-MODEL-02** port table {`0`,`-1`,`65536`,`"abc"`,`None`,`True`} →
  `TopologyConfigError "port must be an integer in 1..65535"`; boundary
  {`1`,`65535`} pass.
- **CV-MODEL-03** db table {`-1`,`True`,`"x"`} rejected; `0`, `15` pass.
- **CV-MODEL-04** timeout table {`0`,`-1.0`, string} → positive-number-or-None.
- **CV-MODEL-05** unknown top-level key + unknown section key + non-dict input.
- **CV-MODEL-06** topology parse: aliases/whitespace pass; `"peers"`, `3` fail.
- **CV-MODEL-07** sentinel section/kind cross-consistency both directions;
  cluster auto-options.
- **CV-MODEL-08** TLS: pairing rule both ways; disabled-TLS path stripping;
  truthy-string coercion pinned.
- **CV-MODEL-09** repr masking: password never in `repr()` for config /
  AuthOptions / SentinelOptions; `to_dict` keeps it.
- **CV-MODEL-10** round-trip equality for standalone/cluster/sentinel fixtures.
- **CV-ENDPOINT-01** `Endpoint.parse`: `"host"`, `"h:p"`, `"[::1]:6380"`,
  tuple/list/dict/Endpoint forms; malformed `"h:x"`, empty, `""` rejected.
- **CV-FORM-01** empty/blank name blocked with exact message; trim behaviour.
- **CV-FORM-02** duplicate-name hook forms (callable + iterable), case
  folding, own-name exemption in edit mode, broken-hook fail-open.
- **CV-FORM-03** host required except sentinel; spaces rejected.
- **CV-FORM-04** port/db/timeout message tables (exact UI strings).
- **CV-FORM-05** TLS pairing + missing-file errors with default
  `verify_tls_paths`; pass-through with it disabled.
- **CV-FORM-06** sentinel form: endpoints required, service name required,
  invalid endpoint named; cluster seeds/retry messages.
- **CV-FORM-07** all-errors-at-once (multi-bad form returns full map).
- **CV-FORM-08** `_model` backstop: monkeypatch `from_dict` to raise →
  message lands under `"_model"`, redacted and ≤200 chars.
- **CV-FORM-09** edit round-trip: controller built from each topology profile,
  untouched `build_profile()` == original.
- **CV-STORE-01…08** one per store-matrix row above (load×6, save×validation,
  atomic/perms, `redact`).
- **CV-DIALOG-01** Save → validated profile in `dialog.result`, window closes;
  invalid Save → stays open, inline errors; Cancel/Escape → `result is None`.
- **CV-DIALOG-02** `on_test` hook: receives validated profile only (invalid
  form validates instead of calling); `False` → `"Test failed."`; exception →
  `"Test failed:"` + redacted reason; button disabled without hook.
- **CV-NET-01** standalone factory kwargs assertion via DI fake (no sockets).
- **CV-NET-02** cluster kwargs incl. empty-seeds fallback to host/port, db
  excluded, `cluster_error_retry_attempts` mapping.
- **CV-NET-03** sentinel resolution: first-answer, rotation after error,
  all-fail `MasterResolutionError`, caching vs `refresh=True`.
- **CV-NET-04** failover: master moved → `FailoverEvent` emitted,
  `failover_count==1`, `execute_with_failover` retries within budget and
  re-raises last error when exhausted; `retries<0` → `TopologyConfigError`.
- **CV-NET-05** `parse_cluster_nodes` canned CLUSTER NODES text: masters/
  replicas/fail flags/handshake `:0` nodes skipped; zero-parsable output →
  `ClusterDiscoveryError`; bytes input accepted.

## 5. Corrections to the superseded 2026-12-02 matrix (@testing)

1. No `test_connection(profile)` function exists — live testing is the
   dialog's `on_test` **hook** (owner supplies it) over
   `TopologyConnectionManager`; mock via constructor factories.
2. Invalid port/type rows now fail at *validation* with
   `TopologyConfigError`/`ProfileValidationError`/`ConnectionEditorError` —
   never a runtime `ConnectionError` from a real connect attempt.
3. Non-string username/password rows dropped: the model does not type-check
   credentials; the form can only produce `str|None`.
4. TLS file "FileNotFoundError" rows re-scoped: existence is an *editor-side*
   check (`verify_tls_paths`); redis-py would only fail at connect time,
   which unit tests never reach.
5. Profile storage is `profiles.py` (schema v1, atomic, 0600) — tests inject
   `tmp_path`; nothing may read or write the user's real
   `~/.redis_explorer/connections.json`.
