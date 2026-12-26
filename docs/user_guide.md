# Redis Explorer User Guide

---

## Release Notes

*Placeholder — release notes are generated from `CHANGELOG.md` at
release time. See `CHANGELOG.md` in the repository root for the current
release (`v0.1.0`, 2026-12-10).*

---

## Introduction

Redis Explorer is a cross-platform desktop GUI for exploring and
managing Redis databases. The interface is built with
[Flet](https://flet.dev) — Python bindings for Flutter — and renders a
Material Design 3 theme through the bundled `flet-desktop` desktop
runtime.

Features:

- **Connection Manager** — create, test, edit, and delete named
  connection profiles for standalone servers, Redis Cluster, and
  Sentinel-managed deployments, with TLS and ACL support.
- **Key Browser** — browse the keyspace as a folder tree, search by
  substring or glob, inspect values type-aware, set or clear TTLs, and
  delete keys behind a confirmation dialog.
- **Command Runner** — an interactive `redis-cli`-style console with
  Tab completion, persisted command history, and syntax-highlighted
  replies.
- **Visualization** — live Memory Usage, Key Distribution, and TTL
  Analysis charts plus a curated server-info panel, refreshed on
  demand or automatically every five seconds.
- **Monitoring** — a real-time Pub/Sub message monitor and slow-log
  viewer, both bound to the selected connection profile.
- **Theme switching** — light and dark Material 3 themes, switched
  from the Settings pane and persisted across sessions.
- **Export / Import** — key-snapshot export and import are implemented
  as a scripting API; wiring them into the interface is the next
  milestone (see [Export and Import](#export-and-import)).

The application runs from a source checkout (see
[Installation](#installation)). The published `v0.1.0` packaged builds
still bundle the previous Tkinter interface; packaging the Flet
application is in progress.

This guide describes the Flet interface. For architecture, development
setup, and the contribution workflow, see the
[Developer Guide](developer_guide.md); for the Python API surface, see
the [API Reference](api_reference.md).

## Installation

### Prerequisites

- **Python 3.11 or newer** — the project declares
  `requires-python = ">=3.11"`.
- **git** — to clone the repository.
- **uv** — the supported dependency manager
  (<https://docs.astral.sh/uv/>).
- **No Tkinter.** The Flet interface renders through the `flet-desktop`
  Flutter runtime, which `uv sync` installs; the old `python3-tk`
  system package is no longer needed.

### Install from source

```bash
git clone https://github.com/blueSherii/redis_Explorer.git
cd redis_Explorer
git checkout flet-conversion
uv sync
```

`uv sync` installs the declared dependencies: `redis` (the Redis
client), `matplotlib` (charts), `pygments` (console highlighting), and
`flet` + `flet-desktop` (the GUI toolkit and its compiled desktop
client).

If you must skip uv, the equivalent pip install is:

```bash
pip install "redis>=5.0" "matplotlib>=3.8" "pygments>=2.17" \
    "flet>=1.1" "flet-desktop>=1.1"
```

uv remains the supported path — the project is an application, not an
installable library (`[tool.uv] package = false`), so there is no
`pip install redis-explorer` distribution to fall back on.

### Packaged distributions

Release `v0.1.0` (2026-12-10) is published on PyPI (sdist and wheel),
as PyInstaller binaries for Linux, macOS, and Windows (with per-file
SHA-256 checksums) on GitHub Releases, and via Homebrew and Chocolatey.
**These builds bundle the previous Tkinter interface** — the Flet
interface currently runs from a source checkout. Flet packaging is
tracked as follow-up work.

### First launch

From the repository root:

```bash
uv run python src/flet_app.py
```

The window opens titled **Redis Explorer** at 1100×720 with the
navigation sidebar on the left. The shell performs no Redis I/O and
starts no background work at launch — every pane connects only when
you tell it to — so the app starts instantly even with no servers
configured.

The UI modules are headless-safe: importing `src.flet_app` never opens
a display or touches the network, which is how the test suite exercises
every pane without a screen.

## Configuration

All application state lives under `~/.redis_explorer/`:

| File                   | Contents                                   |
| ---------------------- | ------------------------------------------ |
| `connections.json`     | saved connection profiles (mode `0600`)    |
| `command_history.json` | command-runner history (last 200 commands) |
| `settings.json`        | the `"theme"` key — `"light"` or `"dark"`  |

- `connections.json` is written atomically (temp file plus rename), so
  an interrupted save never corrupts previously saved profiles.
  Loading is forgiving: a missing or empty file simply means *no
  connections*, and one bad profile entry is skipped with a warning
  while the rest stay usable; a malformed envelope raises a typed
  error naming the path. **Unknown keys are rejected loudly** — a typo
  like `"pasword"` in a hand-edited file fails that profile's
  validation instead of being silently ignored.
- `command_history.json` is written by the Command Runner's debounced
  history store; a missing or corrupted history file simply starts you
  with an empty history instead of blocking the console.
- `settings.json` holds the theme preference; see
  [Theme Switching](#theme-switching).

## Navigating the App

The sidebar is a Material 3 `NavigationRail` with six sections. Select
one to mount its pane; panes are built lazily and re-mounted on every
navigation, so each pane always shows fresh state:

| Section            | Pane contents                                     |
| ------------------ | ------------------------------------------------- |
| Connection Manager | profile list with Test / Edit / Delete actions    |
| Key Browser        | key tree, search, value inspector, TTL editing    |
| Command Runner     | interactive Redis console                         |
| Visualization      | live charts and the server-info panel             |
| Monitoring         | Pub/Sub monitor and slow-log viewer               |
| Settings           | theme preference; export/import placeholder       |

Every pane that talks to Redis starts with a **Profile** dropdown and
a **Connect** button: pick a saved profile, connect, and the pane's
controls activate. All panes share one lazily built connection store
and connect through the same topology path, so a profile behaves
identically everywhere.

## Connection Manager

### The pane

The Connection Manager pane lists every saved profile. Each row shows
the profile name and a redacted summary of its target (host, port,
topology — passwords never appear), with three actions per row:

- **Test** — runs a bounded, redacted live connection test against the
  profile and reports the result inline. Testing runs off the UI
  thread, so the pane stays responsive.
- **Edit** — opens the editor dialog prefilled with the profile.
- **Delete** — asks for confirmation, then removes the profile from
  `connections.json`.

The **Add Connection** button at the top opens the editor for a new
profile.

### The editor dialog

The dialog is titled **Add Redis Connection** (or **Edit Redis
Connection** when editing). Every field maps one-to-one to the JSON
keys documented in [saved connection
profiles](#saved-connection-profiles), and both paths — dialog or
hand-edited file — run through exactly the same validation, so a
profile that saves from the UI is equivalent to the JSON you could
write yourself.

The dialog groups its fields as follows:

- **Connection** — *Name* (must be non-empty and unique, ignoring
  case) and a *Topology* dropdown: **Standalone**, **Cluster**, or
  **Sentinel**. Switching topology swaps the server panel below.
- **Standalone server** — *Host* (default `localhost`), *Port*
  (default `6379`), and *Database* (default `0`).
- **Cluster** — comma-separated *Seed nodes* and *Retry attempts*. An
  empty seed list falls back to the standalone host and port, so a
  single-node address is enough to join a cluster.
- **Sentinel** — comma-separated *Sentinels* endpoints and *Service
  name* (required, e.g. `mymaster`), plus optional credentials for the
  Sentinel nodes themselves, distinct from the master's, and a
  *Sentinel timeout* for the Sentinel RPCs.
- **ACL credentials** — masked *Password* and *Username*. See
  [ACL credentials](#acl-credentials).
- **TLS** — a *Use TLS* switch, *Verify server hostname* (on by
  default), and the CA certificate, client certificate, and client key
  paths. See [TLS](#tls).
- **Timeouts (seconds)** — *Socket timeout* and *Connect timeout* for
  data-plane clients; blank means the library default.

Along the bottom are **Test**, **Save**, and **Cancel**. The dialog
never touches disk and never opens a socket except through **Test**;
**Cancel** or closing the dialog always means *discard* — a partially
built profile is never produced.

Validation failures are listed in the dialog's status line — for
example `Fill in the profile name.`, `Enter at least one cluster seed
node.`, `Enter the Sentinel service name.`, or `TLS needs a CA bundle.`
A valid form is persisted to `~/.redis_explorer/connections.json`
through the store described below.

### TLS

TLS is off unless you enable **Use TLS**. When enabled:

- **CA certificate** — used to verify the server; required for private
  certificate authorities.
- **Client certificate / Client key** — mutual TLS. The two must be
  set as a pair; setting only one is rejected. Client certificates are
  optional when CA-only verification suffices.
- **Verify server hostname** — on by default. Disable it only for a
  self-signed lab server whose certificate does not match the address
  you connect to; never in production.

The dialog checks that the chosen files exist but not that they parse —
an unreadable or malformed certificate surfaces at connect time (during
**Test**) rather than in the form. With TLS off, any stale certificate
paths are stripped from the saved profile. There is no control for
pinning TLS versions or cipher suites; the installed redis-py's
defaults apply.

### ACL credentials

- Enter the Redis **Username** and **Password**; leave both blank for
  servers that require no authentication.
- For legacy `requirepass`-only servers (no named users), fill in just
  the password — the username is omitted independently, which
  authenticates as the server's `default` user.
- The password is masked in the UI and is redacted in logs, status
  lines, and exception messages. It is stored verbatim in
  `connections.json` — an explicit choice for a local desktop tool
  whose store enforces `0600` permissions; disk-level encryption
  remains your operating system's responsibility.
- The application manages *using* credentials, not Redis ACL rules
  themselves: provision the user with `ACL SETUSER` or an `aclfile`.
  Insufficient key or command permissions surface as server errors
  while you work, not at save time.
- For Sentinel deployments, credentials for the Sentinel nodes are
  separate from those of the discovered master; both can be set
  independently.

### Saved connection profiles

Every saved profile is a single JSON object; the file itself is a
versioned envelope:

```json
{
  "version": 1,
  "profiles": [ ... one object per connection ... ]
}
```

A legacy bare-list file (top-level `[ ... ]`) still loads and is
normalised to the envelope on the next save; any other `version` value
fails with a typed error naming the path. The snippets below are the
shapes that validation accepts — shown per topology:

Standalone, minimal — every key except `name` has a default:

```json
{"name": "local", "host": "localhost", "port": 6379}
```

Standalone with TLS and ACL, plus explicit timeouts:

```json
{
  "name": "prod-us",
  "topology": "standalone",
  "host": "redis.internal",
  "port": 6380,
  "db": 2,
  "username": "explorer",
  "password": "<secret>",
  "tls": true,
  "tls_ca_certs": "/etc/ssl/certs/redis-ca.pem",
  "tls_certfile": "/etc/ssl/clients/explorer-cert.pem",
  "tls_keyfile": "/etc/ssl/clients/explorer-key.pem",
  "tls_check_hostname": true,
  "socket_timeout": 5.0,
  "socket_connect_timeout": 2.5
}
```

Cluster — the same flat credentials and TLS keys apply to the seeds and
to every cluster node discovered from them:

```json
{
  "name": "prod-cluster",
  "topology": "cluster",
  "host": "10.0.0.1",
  "port": 6379,
  "username": "explorer",
  "password": "<secret>",
  "tls": true,
  "tls_ca_certs": "/ca.pem",
  "cluster": {
    "seeds": ["10.0.0.1:6379", "10.0.0.2:6379"],
    "retry_attempts": 3
  }
}
```

Sentinel — flat credentials authenticate to the discovered master; the
`sentinel_username`/`sentinel_password` pair authenticates only the
Sentinel RPCs:

```json
{
  "name": "ha-main",
  "topology": "sentinel",
  "username": "appuser",
  "password": "<secret>",
  "tls": true,
  "tls_ca_certs": "/ca.pem",
  "sentinel": {
    "sentinels": ["10.0.0.1:26379", "10.0.0.2:26379"],
    "service_name": "mymaster",
    "sentinel_username": "sentinel-ro",
    "sentinel_password": "<secret>"
  }
}
```

Key rules — identical whether a profile came from the dialog or a
hand-edited file, since both go through the same config validation.

Common and standalone keys:

- **`name`** — non-empty, unique ignoring case.
- **`topology`** — one of `standalone`, `cluster`, or `sentinel`.
- **`host`**, **`port`** — default `localhost`, `6379`; port 1–65535.
- **`db`** — default `0`; standalone and Sentinel only.
- **`username`**, **`password`** — each optional independently.
- **`tls`** — default `false`; gates every `tls_*` key.
- **`tls_ca_certs`** — CA bundle used to verify the server.
- **`tls_certfile`**, **`tls_keyfile`** — client cert/key; required
  as a pair (mutual TLS).
- **`tls_check_hostname`** — default `true`; disable only for
  self-signed lab servers.
- **`socket_timeout`**, **`socket_connect_timeout`** — library
  defaults; seconds.

Cluster keys:

- **`cluster.seeds`** — `host[:port]` strings; default `[]`; an empty
  list falls back to host/port.
- **`cluster.retry_attempts`** — library default; maps to redis-py
  retry attempts.
- **`cluster.require_full_coverage`** — library default; cluster read
  consistency.

Sentinel keys:

- **`sentinel.sentinels`** — required; at least one `host:port`
  endpoint.
- **`sentinel.service_name`** — required; monitored master name.
- **`sentinel.sentinel_username`** / **`sentinel.sentinel_password`** —
  omitted; Sentinel-node auth only.
- **`sentinel.socket_timeout`** — default `1.0`; per-Sentinel RPC
  timeout.

The file is written atomically (temp file plus rename), so an
interrupted save never corrupts previously saved profiles. Loading is
forgiving: a missing or empty file simply means *no connections*, and
one bad profile entry is skipped with a warning while the rest stay
usable; a malformed envelope raises a typed error naming the path.
**Unknown keys are rejected loudly** — a typo like `"pasword"` in a
hand-edited file fails that profile's validation instead of being
silently ignored (at load time, the offending entry is the one
skipped).

#### Connection Manager troubleshooting

- **`unknown connection profile keys: pasword`** — key typo in
  hand-edited JSON; the valid names are listed above. At load time the
  bad entry is skipped with a warning.
- **`tls certfile and keyfile must be provided together`** — set both
  client certificate paths, or clear both.
- **`port must be an integer in 1..65535`** — port left
  blank-but-nonnumeric or out of range in the form or file.
- **`invalid endpoint '...' (expected host or host:port)`** —
  seed/Sentinel list item malformed; use `host`, `host:port`, or
  `[::1]:6379` for IPv6, separated by commas.
- **Test fails with `ConnectionError: ...`** — the server was
  unreachable (host, port, firewall, TLS mismatch), not a server-side
  complaint.
- **Saved profile vanishes after restart** — its entry failed
  load-time validation and was skipped; check its keys against the
  list above, or re-create it in the dialog.

## Topology Support

Redis Explorer connects to three deployment styles — **Standalone**,
**Redis Cluster**, and **Sentinel**. The topology is chosen in the
connection dialog before you connect; common fields (name, ACL
username, password, TLS) apply to all three, and switching the topology
swaps only its own fields.

### Choosing a topology

The **Topology** dropdown sits in the dialog's **Connection** group,
above the server panels, so the chosen mode is explicit before you fill
anything in. Switching topology swaps only that panel — values typed
into the other panels are kept while you compare. Invalid input never
opens a socket: **Save** and **Test** both validate first, and every
problem is listed in the dialog's status line (see
[Connection Manager](#connection-manager)).

- **Standalone** – a single Redis server addressed by host and port.
- **Cluster** – a sharded Redis Cluster; seed nodes let the client
  discover the rest of the cluster and route each key to its shard.
- **Sentinel** – primary/replica high availability supervised by
  Sentinel processes; the app connects to whichever node Sentinel
  currently reports as the master of your service.

### Standalone

Enter **Host**, **Port** (default `6379`) and **Database (db)**
(default `0`). One client connection is kept for the session and
rebuilt on the next command after a connection error.

### Redis Cluster

- **Seed nodes** tell the client where to find the cluster: any
  reachable members, written as `host:port` pairs separated by commas
  (spaces or semicolons also work). Leaving the field empty uses the
  Host/Port fields as the single seed node.
- The client fetches the slot map from the seeds and routes every
  command to the node that owns each key's shard, refreshing the map
  automatically when slots migrate or nodes are replaced.
- **Retry attempts** controls how often a command that hits a cluster
  error (for example a shard that just moved) is retried before the
  error is reported.
- Node membership comes from the server's `CLUSTER NODES` report, which
  is fetched once per connection and refreshed when the connection is
  rebuilt.

### Sentinel (high availability)

- **Sentinels** – `host:port` pairs of your Sentinel processes
  (conventionally port `26379`); at least one is required.
- **Service name** – the monitored master's name (for example
  `mymaster`); required.

On connect, Redis Explorer asks the Sentinels in configured order
until one reports the current master, then connects to that node. A
Sentinel that does not answer within its timeout is skipped, and when
none answer the error lists every attempt.

When a command fails with a connection error during use, the master is
resolved again. If it moved, later commands transparently target the
new master and a fail-over event (previous address, new address,
reason) is emitted; if the address did not change, only the socket is
rebuilt. Fail-overs observed on a connection are counted.

### Credentials and TLS per topology

- The ACL **username** and **password** authenticate against the Redis
  server itself — the standalone instance, the cluster members, or the
  master resolved via Sentinel.
- Sentinel processes may protect themselves with their own credentials
  (`sentinel_username` / `sentinel_password` in saved profiles). They
  are sent only to the Sentinels, never to the monitored Redis.
- TLS works on every topology. Certificate paths take effect only while
  **Use TLS** is enabled; with TLS off they are ignored.

### Topology troubleshooting

- **"unknown topology …"** – allowed values are `standalone`,
  `cluster`, and `sentinel`.
- **"sentinel 'service_name' is required"** and **"sentinel
  'sentinels' needs at least one host:port endpoint"** – both Sentinel
  fields must be filled in.
- **"no Sentinel answered for service …"** – none of the listed
  Sentinels could be reached; check addresses, ports, timeouts, and
  Sentinel credentials.
- **invalid endpoint** – endpoints must look like `host` or
  `host:port`, with a port between 1 and 65535.

## Core Features

### Key Browser

The Key Browser lists, searches, inspects, and deletes the keys of the
connected Redis database as a tree. Key names are split on `:` — the
Redis namespace convention — so prefixes become folders: `user:1:name`
appears under folder `user`, then subfolder `1`. Folders show how many
keys they contain (`user/ (42)`) and stay collapsed if you collapsed
them (a delete or search never re-expands your view). Keys that are
also prefixes (for example `user:1` alongside `user:1:name`) render as
real keys that have children — a key never disappears behind its
folder. An empty result is shown with a `(no keys)` filler row, so an
empty database looks different from a failed fetch.

#### Connecting

Pick a saved profile in the **Profile** dropdown at the top of the pane
and press **Connect**. The pane builds the key browser over the live
connection and fetches the keyspace. Before you connect, the pane shows
a placeholder; **Disconnect** tears the connection down and clears the
tree.

#### The toolbar

- A **Search keys…** entry with a **substring / glob** mode dropdown
  and **Apply**, **Clear**, and **Refresh** buttons. Pressing Enter in
  the search box applies the filter.
- A **TTL (seconds)** entry with **Set TTL** and **Clear TTL** buttons
  for the selected key (see below).
- A **Delete** button for the selected key.

#### Searching keys

Type in the search box and press Enter (or click **Apply**) to filter
by key name. The mode dropdown chooses how the query is interpreted:

- **substring** (default) — case-insensitive match anywhere in the key
  name, so `name` finds `User:1:Name`.
- **glob** — a Redis key pattern such as `user:*` or `cache:?7`, where
  `*` matches any run of characters and `?` exactly one.

**Clear** drops the filter; **Refresh** re-fetches from the server. If
the server can't be reached during a refresh, your current tree stays
on screen and the status line shows the error — transient network
problems never blank the browser.

#### Inspecting values

Select a key row to inspect it. The pane loads a value snapshot for the
selected key and renders it per type:

- **Strings** render as selectable text.
- **Hashes, lists, sets, and sorted sets** render as item rows, capped
  for display (the status line notes when a payload was truncated).
- **Streams** render as an entry count.

A type-and-TTL line (for example `string · persistent` or
`hash · 90s`) sits above the value. Selecting a folder clears the
inspection — folders group keys, they are not keys themselves. Only one
key can be selected at a time.

#### Editing TTLs

With a key selected, type a whole number of seconds into the **TTL
(seconds)** entry and press **Set TTL** to apply an expiry (`EXPIRE`),
or press **Clear TTL** to remove one (`PERSIST`). A non-positive TTL
would *delete* the key, so only values `>= 1` are accepted; anything
else is refused with a status-line error. After a successful edit the
pane re-reads the value so the display stays truthful.

#### Deleting keys

Select one key and press **Delete**. A confirmation dialog guards every
deletion. On confirm, the key is removed from Redis and from the tree,
and the status line confirms it. Only single-key deletion exists today
— the tree takes one selection at a time; deleting a key that vanished
in the meantime is reported as `did not exist` rather than an error.

#### Common usage examples

All three walkthroughs assume a connected database holding 42 keys,
among them `user:1:name`, `user:1:email`, `session:87:token`,
`cache:a7`, and `cache:b7`.

**Browse a namespaced dataset.**

1. Press **Refresh**. The tree fills with every key.
2. Click the twisty beside `session/` to collapse that folder. It stays
   collapsed through later searches, deletes, and refreshes.
3. Expand `user/`, then its subfolder `1/`, and click the row `name`
   (the full key `user:1:name`). The inspector shows its value and the
   type-and-TTL line — for example `string · persistent`.

**Find keys by substring, then by glob.**

1. Type `name` in the search box, leave the mode at **substring**, and
   press Enter. The tree narrows to every key whose name contains that
   text (`User:1:Name` included — matching ignores case).
2. Switch the mode dropdown to **glob**, replace the query with
   `cache:?7`, and click **Apply**. `?` matches exactly one character,
   so the tree shows `cache:a7` and `cache:b7`.
3. Click **Clear** to drop the filter and show the full keyspace again.

**Set a TTL, then locate and delete a stale key.**

1. Search `token` in **substring** mode and select `session:87:token`.
2. Type `3600` into the **TTL (seconds)** entry and press **Set TTL**.
   The type-and-TTL line updates to `… · 3600s`.
3. Press **Delete**, confirm, and the key disappears from the tree. If
   someone else already deleted the key, the same flow ends with a
   `did not exist` notice instead of an error, and the tree updates to
   what the server actually holds.

### Command Runner

The Command Runner is an interactive console for talking to the
connected Redis instance directly. Type one Redis command at the
`redis>` prompt and press Enter; each exchange renders below in a
transcript styled after `redis-cli`, showing the command you typed and
its reply in full structure.

#### Connecting to Redis

Pick a saved profile in the **Profile** dropdown and press **Connect**.
The console activates against that connection; **Disconnect** ends it.
Commands typed while disconnected are reported as errors instead of
being queued. Whatever command permissions your user has on the server
apply unchanged — the runner sends commands through without deciding
what is safe; anything the server rejects is reported verbatim.

#### Writing commands

- Enter one command per press of Enter: the verb comes first, followed
  by its arguments, for example `SET demo:greeting "hello world"`.
- The verb is case-insensitive — `get key` and `GET key` run the same
  command. It is dispatched as written, with no client-side
  interpretation of what the command does.
- Arguments use POSIX shell quoting. Wrap values that contain spaces in
  double quotes and they arrive at the server as a single argument.
  Quote characters and escapes such as `\n` and `\t` survive the round
  trip and are re-escaped in the display.
- A command name must start with a letter and may contain letters,
  digits, `_`, `.`, `-`, and `|`. The pipe is allowed deliberately so
  forms like `CLIENT|INFO` parse as one command name.

#### Key bindings

- **Enter** — execute the current line (or press **Run**).
- **↑ / ↓** — recall previous and next commands from your history.
  Moving past the newest entry restores the draft you were typing.
- **Tab** — complete the word under the cursor. Candidates appear in a
  clickable suggestion strip; click one (or press Tab again) to insert
  it. Typing dismisses the strip.

#### Reading replies

Replies keep the structure Redis sent, rendered redis-cli style:

- Status replies and strings print as-is (`OK`, `PONG`).
- A key that does not exist prints `(nil)`; integers print bare.
- Arrays and sets appear as numbered lines (`1) "alpha"`) with string
  elements quoted so their type stays visible, nested arrays indented
  three spaces per level, empty collections shown as `(empty array)`,
  and set members sorted for a stable display.
- A hash read with `HGETALL` renders as flat numbered field/value
  alternation:

```text
redis> HGETALL demo:user:1
1) "name"
2) "sherif"
3) "role"
4) "admin"
```

- Commands that reach execution end with a timing footer such as
  `0.1 ms`; failures that reach the server or the connection check read
  `failed after 0.1 ms`. Local validation failures — an empty line, a
  line that cannot be parsed, or an invalid command name — are not
  timed and show no footer. A successful command whose reply is blank
  shows `(empty reply)`.
- The transcript keeps the most recent 1,000 chunks; older output is
  evicted automatically so the console stays responsive in long
  sessions. **Clear** wipes the transcript only — command history is
  kept.

#### Command history

- Every command you attempt is recorded — including ones the server
  rejected — so ↑ can bring a failing command back for a fix-and-retry.
  Blank lines and input that never parsed as a command are not
  recorded, and repeating the same command twice in a row stores it
  only once.
- History holds the last 200 commands; the oldest are evicted as new
  ones arrive.
- History is saved to `~/.redis_explorer/command_history.json` and
  restored at startup, so the previous session's commands are ready to
  recall. Saves happen in the background shortly after each command; a
  missing or corrupted history file simply starts you with an empty
  history instead of blocking the console.

#### Command Runner troubleshooting

Every failure is reported inline in the transcript, in red. The console
stays open and usable no matter what the command did — failures never
pop up dialogs and never interrupt your session.

The messages you will see most often:

- An empty prompt with **Enter** pressed — nothing was sent.
- `Could not parse command: No closing quotation.` — a double quote was
  left open somewhere on the line; close it and try again.
- `Invalid command name '...'` — the first word of the line is not a
  legal Redis command name, for example because it starts with a digit.
  Nothing was sent to the server.
- `Not connected` — there is no active connection. Connect a profile
  first, then press ↑ to rerun the command.
- Messages that quote the server's own text (for example `ERR wrong
  number of arguments for 'set' command`) mean the command reached
  Redis and was rejected there. The wording is exactly what redis-cli
  would show; fix the command syntax or permissions and resend.
- Messages that begin with an exception class name (for example
  `ConnectionError: ...`) are local or network failures rather than
  server complaints — check connectivity and the connection's settings
  in the Connection Manager.

If ↑/↓ stops recalling commands across sessions, the application could
not read or write its history file; command execution is unaffected.

### Visualization

The Visualization pane plots your Redis workload from **live server
data** — no simulator. It shows three charts and a server-info panel,
refreshed on demand or automatically.

#### Connecting and refreshing

Pick a saved profile in the **Profile** dropdown and press **Connect**.
Connecting triggers an immediate refresh, so the charts show real data
right away. The pane's status line reads `Connect to a Redis server,
then press Refresh.` until you do.

#### Refreshing

- **Refresh** re-polls the server once; the status line reports when
  the last refresh ran (for example `Refreshed at 14:02:11`).
- The **Auto-refresh (5s)** checkbox re-polls on a fixed five-second
  interval in the background; untick it to stop.

#### The charts

- **Memory Usage** — a line chart with the area under each line lightly
  filled. It plots memory samples over time: the x-axis is the sample
  number (`Time (sample)`) and the y-axis is memory in megabytes
  (`Memory (MB)`). Two series appear in the legend: `used` — the
  measured usage at each sample point, drawn with small markers — and
  `peak` — the highest value inside the visible window, drawn as a flat
  reference line so you can compare current usage against the window
  maximum at a glance. The chart keeps a rolling window of the 40 most
  recent samples; older points slide off the left edge as new ones
  arrive.
- **Key Distribution** — a vertical bar chart of key counts per bucket.
  The default view groups keys by Redis type (`string`, `hash`, `list`,
  `zset`, `set`), one bar per type: the x-axis is the bucket (`Bucket`)
  and the y-axis is the number of keys (`Count`). All bars update
  together on every refresh, so relative heights always reflect the
  same point in time.
- **TTL Analysis** — a histogram of keys binned by their time-to-live
  (the fixed TTL-bucket x-axis from the metrics layer), so you can see
  at a glance how many keys expire soon, soon-ish, or never.

Charts are rendered headlessly with Matplotlib (Agg backend) and
displayed as images, so no GUI toolkit event loop is involved in
plotting.

#### Server Info

A side panel renders the curated `INFO` rows: Redis version (with
cluster/Sentinel mode when applicable), connected clients against the
configured maximum, keyspace hits and misses with the hit rate,
configured memory limits, and server uptime. Missing fields render as
`n/a` — the row set stays stable across Redis versions so the layout
never jumps.

#### Interpreting the charts

- **Memory Usage:** a flat `used` line means steady-state memory; a
  line that climbs across the window suggests keys are being added or
  values growing faster than they expire. The gap between `used` and
  `peak` shows how close current usage is to the recent maximum.
- **Key Distribution:** compare bar heights to see which data types
  dominate the keyspace; a type that towers over the others is where
  capacity and cleanup efforts pay off.
- **TTL Analysis:** a tall bar in the "no expiry" bin means keys will
  never age out; tall bars in short bins mean heavy churn.

**Note:** the standalone Tkinter chart dashboard
(`uv run python -m src.ui.chart_dashboard`) remains in the source tree
as a legacy tool that plots a built-in simulated feed. The
Visualization pane is the supported path and plots real `INFO` and
`SCAN` data from your selected profile.

### Real-time Monitoring

The Monitoring pane watches a running Redis instance through two live
panes: a **Pub/Sub monitor** and a **slow-log viewer**. Both are bound
to the selected connection profile — unlike the legacy standalone
dashboard, they reuse your saved profiles and connect through the same
topology path as every other pane.

#### Connecting a profile

Pick a saved profile in the **Profile** dropdown and press **Connect**.
Each monitor has its own **Start** / **Stop** buttons (disabled until
you connect) and reports how many lines it currently holds.

#### Watching Pub/Sub channels

1. Type the channel name to watch in the **Channel** entry (for example
   `alerts`) and press **Subscribe**.
2. Press **Start** on the Pub/Sub monitor.

Each published message appears as one line:

```text
[2026-12-26T09:30:00Z] alerts: disk usage above 90%
```

- Timestamps are UTC (ISO-8601); payloads are decoded as UTF-8, with
  invalid bytes shown as replacement characters.
- Channel names are exact and case-sensitive; the monitor does not
  support wildcard or pattern subscriptions.
- Messages published while the monitor is stopped or disconnected are
  not replayed.

#### Browsing the slow log

The slow-log viewer polls `SLOWLOG GET` on the connected instance and
appends newly recorded entries, oldest first. When you press **Start**,
the pane fills with the most recent entries the server already holds;
each entry then appears exactly once:

```text
[2026-12-26T09:30:02Z] id=42 duration=15ms CMD: GET key
```

To narrow the view:

- `Min duration (ms)` hides entries faster than the given number of
  milliseconds.
- `Command contains` keeps only entries whose rendered command contains
  the text, case-insensitively.

Filters affect entries fetched after you apply them; entries already
skipped by a stricter filter are not replayed when you loosen it.
Whether an entry exists at all is decided by the server: only commands
slower than its `slowlog-log-slower-than` threshold are recorded, and
the ring buffer is capped at `slowlog-max-len`.

#### Shared behaviour

- Both panes are read-only live tails capped at 500 lines each; older
  lines drop off as new ones arrive.
- Errors never interrupt the panes: a failed fetch is reported in the
  pane's status line while the other monitor keeps running.
- Press **Stop** to shut a monitor down; press **Start** again to
  resume against any edited settings.

#### Monitoring troubleshooting

- **No messages in the Pub/Sub pane**: confirm the monitor is started,
  that publishers publish after you pressed **Start** (nothing is
  replayed from before), and that the channel name matches exactly,
  including case. Verify with `redis-cli publish alerts test`.
- **Slow-log pane stays empty**: this is normal on a quiet or freshly
  restarted server — only commands slower than
  `slowlog-log-slower-than` are recorded. Check what the server holds
  with `redis-cli SLOWLOG GET`, and confirm your ACL user may run
  `SLOWLOG`; a refused command surfaces as an error in the status line.
- **Slow-log entries missing after changing filters**: a poll's
  filtered-out entries are consumed and never re-delivered. Set filters
  before pressing **Start** when you want a complete view.
- **Gaps after a network blip**: anything published or recorded while
  disconnected is missing from the panes.

### Export and Import

Export saves the values of selected keys to a JSON snapshot file;
Import loads such a snapshot back into the connected Redis instance.

**Status.** The snapshot contract is fully implemented and tested at the
data layer (`src/command_runner/export_import.py`), but the Flet
interface does not wire the export/import dialogs in yet — the Settings
pane shows an *Export / Import* placeholder for this milestone. Until
it lands, use the scripting API below, or the **Data ▸ Export Keys…** /
**Data ▸ Import Snapshot…** menu flow of the previous Tkinter
interface (the `main` branch and the `v0.1.0` packaged builds).

#### The snapshot format

The snapshot is a versioned JSON document:

```json
{
  "version": 1,
  "metadata": {
    "exported_at": "2026-12-04T09:30:00+00:00",
    "hash": "<sha256 digest of the data section>"
  },
  "data": {
    "user:123": "some value",
    "session:abc": "xyz"
  }
}
```

- `data` maps each exported key name directly to its value.
- `hash` is the SHA-256 digest of the canonical JSON form of `data`
  (sorted keys, no whitespace). Import verifies this digest before
  applying anything, so a corrupted or hand-edited snapshot is rejected
  rather than partially applied.
- Snapshots are plain text files and safe to archive or inspect; do not
  edit them, because any change breaks the integrity check on import.
- Export handles string values only; keys holding other Redis types
  (lists, sets, sorted sets, hashes, streams) cannot be included in a
  snapshot yet.

#### Scripting and headless use

The snapshot file contract is independent of the GUI, so scripts can
produce and consume the same snapshots the dialogs write:

```python
import redis

from src.command_runner.export_import import (
    export_selected_keys,
    import_snapshot,
)

client = redis.Redis(host="127.0.0.1", port=6379, decode_responses=True)

# Write a snapshot of two keys (values must be JSON-serialisable).
export_selected_keys(
    ["user:1:name", "user:2:name"],
    "redis-snapshot-20261204T093000Z.json",
    get_value_callable=client.get,
)

# Validate and load; raises ValueError on a malformed or tampered file.
data = import_snapshot("redis-snapshot-20261204T093000Z.json")
```

- `export_selected_keys(keys, path, get_value_callable=…)` raises
  `ValueError` with a clear message when the key list is empty, a value
  cannot be retrieved, or a value is not JSON-serialisable.
- `import_snapshot(path)` checks the version, the metadata fields, and
  the SHA-256 integrity hash before returning the `data` dict;
  `validate_snapshot(snapshot)` runs the same checks on an already
  loaded dict.
- Create the client with `decode_responses=True` so values are plain
  strings — the same convention the GUI flows use.
- Both operations use the current connection, including its TLS and ACL
  settings.

### Theme Switching

Redis Explorer ships two interface themes: **Light** (the default) and
**Dark**. There are no custom themes; `"light"` and `"dark"` are the
only valid values.

- **Switching themes.** Open the **Settings** section. The *Appearance*
  card holds a theme switch: flip it and the whole window repaints
  immediately with the other Material 3 color scheme — no restart is
  needed. The card also shows the current theme and the path of the
  settings file.
- **How selections persist.** The chosen theme is stored under the
  `"theme"` key of `~/.redis_explorer/settings.json`, created on the
  first theme change (for example `{ "theme": "dark" }`). Any other
  keys already present in the file are preserved. If the file is
  missing, unreadable, or contains an invalid value, the application
  falls back to the light theme rather than raising an error. The
  saved theme is restored automatically on the next start — the window
  opens in the persisted mode before its first paint.
- **How themes are applied.** The theme engine is the `FletThemeManager`
  API in `src/flet_theme.py` — `get_current_theme()`, `set_theme(...)`,
  and `apply_theme_to_page(page, theme)`, which builds the Material 3
  `ThemeData` and applies it to a live Flet page. See the API Reference
  for the full surface.

The previous Tkinter interface's **View ▸** theme menu is superseded by
the Settings pane; the legacy `ThemeManager` in
`src/visualization/theme_manager.py` still exists for the old interface
and tests.

## Troubleshooting

- **Cannot connect**: verify host and port, that the server is
  reachable (for example with `redis-cli ping`), and that a local
  firewall or security group is not blocking the connection.
- **TLS handshake failures**: confirm the certificate paths match your
  server's TLS configuration and that the certificates have not
  expired.
- **Authentication errors** (`WRONGPASS` or `NOPERM`): check the ACL
  username and password, and confirm the user is permitted to run the
  commands you are using.
- **The window does not open**: make sure `uv sync` completed — the
  `flet-desktop` package provides the Flutter desktop runtime. No
  Tkinter (`python3-tk`) is needed for the Flet interface.
- **GUI freezes**: long-running work (connection tests, command
  execution, chart refreshes) runs off the UI thread, so the window
  stays responsive; if it ever becomes unresponsive, restart it.
- **Missing charts**: `matplotlib` is installed by `uv sync`; if you
  used the pip fallback, install it with
  `pip install "matplotlib>=3.8"`.
- **Export fails** (scripting): make sure you are connected to the
  Redis instance, then check write permissions of the destination
  directory and available disk space. An export failure naming a key
  usually means that key holds a non-string value (see Known
  Limitations).
- **Import rejected** (scripting): fix the cause named in the error.
  "Snapshot file not found" points to a moved snapshot; an
  integrity/hash mismatch means the file was modified after it was
  exported — export the keys again.

## Known Limitations

- Redis Explorer is a desktop application only; there is no web-based
  or mobile interface.
- Export/import is not yet wired into the Flet interface (the Settings
  pane shows a placeholder); the snapshot API works from scripts today,
  and handles string values only — keys holding other Redis types
  cannot be included in a snapshot yet.
- The Key Browser takes one selected key at a time (no multi-select
  deletion), offers no data-type filtering, caps value inspection at
  500 displayed items per collection, and renders streams as an entry
  count only.
- Monitoring panes are live tails capped at 500 lines with no save or
  export of the captured history, and Pub/Sub subscriptions do not
  support channel-name patterns.
- Visualization charts are point-in-time snapshots with a rolling
  40-sample memory window; advanced analytics and database migration
  tools are out of scope.
- The published `v0.1.0` packaged builds bundle the previous Tkinter
  interface; the Flet interface runs from a source checkout until
  Flet packaging lands. The legacy Tkinter modules remain in the source
  tree until the migration is merged.

---

This guide is maintained in the Redis Explorer repository under `docs/`.
If you find errors or missing coverage, please open an issue.
