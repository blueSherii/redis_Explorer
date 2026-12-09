# Redis Explorer User Guide

---

## Release Notes

*Placeholder for release notes – to be filled during the release cycle.*

---

## Introduction

Redis Explorer is a cross-platform desktop GUI application that lets you
explore, query, and manage Redis instances. It supports standalone
servers, Redis Cluster, and Sentinel topologies, with TLS and ACL
authentication.

With Redis Explorer you can:

- Manage connections to many Redis instances from one place using the
  Connection Manager.
- Browse keys in a tree view, search and filter them, see each key's
  type and remaining TTL, and delete keys.
- Run Redis commands interactively with auto-completion, history, and
  syntax highlighting.
- Visualise memory usage and key distribution as charts.
- Monitor Pub/Sub traffic and the slow log in real time.
- Export keys to JSON snapshots and import them back into any instance.
- Switch between light and dark themes.

Redis Explorer currently runs from a source checkout; packaged
distributions (a PyPI package, standalone executables, and Homebrew
and Chocolatey formulas) are in progress. Until those channels are
live, install from source as described in [Installation](#installation).

For architecture details and contribution guidelines, see the Developer
Guide (`docs/developer_guide.md`).

## Installation

### Prerequisites

- Python 3.11 or newer with Tkinter support (on Debian/Ubuntu, install
  the `python3-tk` package).
- [uv](https://docs.astral.sh/uv/) (recommended) or pip for dependency
  management.
- `git` for cloning the source checkout.
- Network access to the Redis instance(s) you want to explore.

### Install from source (recommended)

```bash
git clone https://github.com/blueSherii/redis_Explorer.git
cd redis_Explorer
uv sync
```

`uv sync` installs the runtime and development dependencies declared in
`pyproject.toml` (pinned by `uv.lock`).

If you prefer plain pip, create a virtual environment and install the
three runtime dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install redis matplotlib pygments
```

### Packaged distributions (in progress)

The repository contains a PyInstaller spec and launcher, a Homebrew
formula, a Chocolatey package, and GitHub Actions release workflows.
The `v1.0.0` tag is published on GitHub, but prebuilt binary assets are
not attached to the release yet, and nothing is published on PyPI,
Homebrew, or Chocolatey. Until those channels are live, run Redis
Explorer from source as described above.

### First launch

From the repository root:

```bash
uv run python -m src.main
```

Or, with the dependencies installed in an active environment:

```bash
python -m src.main
```

Both forms must be run from the repository root — the application
imports its packages as `src.*`. On first start no connections are
saved yet; add your first server with the
[Connection Manager](#connection-manager).

## Configuration

This application persists two kinds of user settings: saved connections
and the interface theme. Connections are stored in a versioned JSON
file at `~/.redis_explorer/connections.json`, created automatically on
the first save and written atomically with owner-only permissions
(`0600`) because profiles may contain passwords. Command history is
kept separately in `~/.redis_explorer/command_history.json`. The theme
choice lives under the `"theme"` key of `settings.json` in the Redis
Explorer installation root — see [Theme Switching](#theme-switching).

### Connection Manager

The Connection Manager creates, edits, and tests connections: a modal
dialog titled **Add Redis Connection** (or **Edit Redis Connection —
`<name>`** when editing an existing profile) covering the three
supported topologies plus TLS and ACL credentials. Every form field maps
one-to-one to the JSON keys documented in
[saved connection profiles](#saved-connection-profiles), and both paths
— dialog or hand-edited file — run through exactly the same validation,
so a profile that saves from the UI is byte-equivalent to the JSON you
could write yourself.

> **Current state.** The dialog ships as `src.connection.ui.dialog`, is
> covered by the connection test suite, and is wired into the
> application window: **File ▸ Add Connection Profile…** and the
> **Add** / **Edit** buttons on the Connections tab all open it, and a
> profile saved from the dialog is written to `connections.json`
> through the store described below. The dialog also runs standalone
> for manual checks:
>
> ```bash
> uv run python -m src.connection.ui.dialog
> ```
>
> Run this way it prints the validated profile instead of persisting it
> (the standalone entry point does not write `connections.json`). The
> rest of this section describes the shipped dialog and store;
> [Topology Support](#topology-support) covers how saved profiles are
> used at runtime.

![The Add Redis Connection dialog on Standalone topology: profile name
`local-demo`, host `127.0.0.1`, port `6399`, and database `0` filled in,
the ACL credential fields beneath, and a green `Connection test
succeeded.` status line after pressing **Test Connection**](assets/connection-manager/editor.png)

*Captured from the shipped dialog with **Test Connection** wired to a
live PING against a throwaway Redis; the green line is the real result.*

![The same dialog with **Use TLS** enabled: the CA certificate, client
certificate, and client key rows are filled in and **Verify server
hostname** is on, alongside an ACL username and a masked password](assets/connection-manager/tls-acl.png)

*Captured from the shipped dialog; the certificate path rows and hostname
verification only enable while **Use TLS** is checked.*

#### Editor layout

The dialog groups its fields as follows:

- **Connection** — *Profile name* (must be non-empty and unique,
  ignoring case) and a *Topology* selector: **Standalone**, **Cluster**,
  or **Sentinel**. Switching topology swaps the server panel below;
  values you typed into the other panels are kept while you compare.
- **Standalone server** — *Host* (default `localhost`), *Port* (default
  `6379`), and *Database (db)* (default `0`). See
  [Topology Support](#topology-support) for what is valid per topology.
- **Cluster server** — comma-separated *Seed nodes* and *Retry
  attempts*. An empty seed list falls back to the Standalone panel's
  host and port, so a single-node address is enough to join a cluster.
- **Sentinel** — comma-separated *Sentinels* endpoints, *Service name*
  (required, e.g. `mymaster`), and optional credentials for the Sentinel
  nodes themselves, distinct from the master's. See
  [Topology Support](#topology-support).
- **ACL credentials** — masked *Password* and *Username*, with a show
  toggle. See [ACL credentials](#acl-credentials).
- **TLS** — a *Use TLS* enablement, *Verify server hostname* (on by
  default), and file pickers for the CA certificate, client
  certificate, and client key. See [TLS](#tls).
- **Timeouts (seconds, blank = default)** — *Socket timeout* and
  *Connect timeout* for data-plane clients.

Along the bottom are **Test Connection**, **Save**, and **Cancel**. The
dialog itself never touches disk and never opens a socket — connecting
happens only when you click **Test Connection**, and host applications
can disable that button where there is nothing to test against.

#### Adding or editing a connection

1. Open the editor as described above.
2. Pick the **Topology**, then fill its server panel: host and port for
   standalone, seed nodes for a cluster, sentinels plus service name
   for Sentinel.
3. If the server authenticates, enter the **Username** and **Password**
   ([ACL credentials](#acl-credentials)).
4. If the endpoint speaks TLS, enable **Use TLS** and supply the
   certificate paths ([TLS](#tls)); use **Test Connection** to confirm
   the handshake before saving.
5. Leave the timeouts blank unless the defaults do not suit you (for
   example, a server across a WAN).
6. Click **Test Connection**. Success shows `Connection test succeeded.`
   in the status line; failure shows the error in red and keeps your
   values editable. Network-level failures (`ConnectionError: …`) mean
   the server could not be reached — host, port, or firewall — rather
   than a complaint from the server itself.
7. Click **Save**. An invalid form is refused with a red list of
   `Field: message` lines — fix and save again. A valid form yields a
   validated profile which the application persists to
   `~/.redis_explorer/connections.json`.

**Cancel**, Escape, or closing the window always means *discard* — a
partially built profile is never produced.

#### TLS

TLS is off unless you enable **Use TLS**. When enabled:

- **CA certificate** — used to verify the server; required for private
  certificate authorities.
- **Client certificate / Client key** — mutual TLS. The two must be set
  as a pair; setting only one is rejected with
  `tls certfile and keyfile must be provided together`. Client
  certificates are optional when CA-only verification suffices.
- **Verify server hostname** — on by default. Disable it only for a
  self-signed lab server whose certificate does not match the address
  you connect to; never in production.

The dialog checks that the chosen files exist but not that they parse —
an unreadable or malformed certificate surfaces at connect time (during
**Test Connection**) rather than in the form. With TLS off, any stale
certificate paths are stripped from the saved profile. There is no
control for pinning TLS versions or cipher suites; the installed
redis-py's defaults apply.

#### ACL credentials

- Enter the Redis **Username** and **Password**; leave both blank for
  servers that require no authentication.
- For legacy `requirepass`-only servers (no named users), fill in just
  the password — the username is omitted independently, which
  authenticates as the server's `default` user.
- The password is masked in the UI (with an explicit show toggle) and
  is redacted in logs, status lines, and exception messages. It is
  stored verbatim in `connections.json` — an explicit choice for a
  local desktop tool whose store enforces `0600` permissions; disk-level
  encryption remains your operating system's responsibility.
- The application manages *using* credentials, not Redis ACL rules
  themselves: provision the user with `ACL SETUSER` or an `aclfile`.
  Insufficient key or command permissions surface as server errors
  while you work, not at save time.
- For Sentinel deployments, credentials for the Sentinel nodes
  (Sentinel panel) are separate from those of the discovered master
  (ACL credentials panel); both can be set independently.

#### Saved connection profiles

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
fails with a typed error naming the path. The four snippets below are
the shapes that validation accepts — shown per topology:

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
hand-edited file, since both go through `ConnectionConfig` validation:

| Key | Default | Notes |
| --- | --- | --- |
| `name` | — | Non-empty and unique ignoring case (enforced by the store) |
| `topology` | `"standalone"` | `standalone` / `cluster` / `sentinel`, case-insensitive |
| `host`, `port` | `localhost`, `6379` | Port 1–65535; also the cluster seed fallback |
| `db` | `0` | Standalone and Sentinel only — never sent to cluster clients |
| `username`, `password` | omitted | Each optional independently; see [ACL credentials](#acl-credentials) |
| `tls` | `false` | Gates every `tls_*` key below |
| `tls_ca_certs` | omitted | CA bundle used to verify the server |
| `tls_certfile`, `tls_keyfile` | omitted | Required as a pair (mutual TLS) |
| `tls_check_hostname` | `true` | Disable only for self-signed lab servers |
| `socket_timeout`, `socket_connect_timeout` | library defaults | Seconds; data-plane clients |
| `cluster.seeds` | `[]` | `host[:port]` strings; empty falls back to host/port |
| `cluster.retry_attempts` | library default | Maps to redis-py's `cluster_error_retry_attempts` |
| `cluster.require_full_coverage` | library default | Cluster read consistency |
| `sentinel.sentinels` | required for Sentinel | At least one endpoint when the topology is Sentinel |
| `sentinel.service_name` | required for Sentinel | Monitored master name |
| `sentinel.sentinel_username`, `sentinel.sentinel_password` | omitted | Sentinel-node auth, forwarded as `sentinel_kwargs` |
| `sentinel.socket_timeout` | `1.0` | Per-Sentinel RPC timeout — distinct from the flat key |

The file is written atomically (temp file plus rename), so an interrupted
save never corrupts previously saved profiles. Loading is forgiving: a
missing or empty file simply means *no connections*, and one bad profile
entry is skipped with a warning while the rest stay usable; a malformed
envelope raises a typed `CorruptConnectionsFileError` naming the path.
**Unknown keys are rejected loudly** — a typo like `"pasword"` in a
hand-edited file fails that profile's validation instead of being
silently ignored (at load time, the offending entry is the one skipped).

#### Connection Manager troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| `unknown connection profile keys: pasword` | Key typo in hand-edited JSON — the valid names are in the table above. At load time the bad entry is skipped with a warning. |
| `tls certfile and keyfile must be provided together` | Set both client certificate paths, or clear both. |
| `port must be an integer in 1..65535` | Port left blank-but-nonnumeric or out of range in the form or file. |
| `invalid endpoint '...' (expected host or host:port)` | Seed/Sentinel list item malformed — use `host`, `host:port`, or `[::1]:6379` for IPv6, separated by commas. |
| `TopologyConnectionManager needs a ConnectionConfig` | Programming error in host code calling the manager directly — pass a validated config. |
| Test fails with `ConnectionError: ...` | The server was unreachable (host, port, firewall, TLS mismatch) — not a server-side complaint. |
| Saved profile vanishes after restart | Its entry failed load-time validation and was skipped — check its keys against the table, or re-create it in the dialog. |

## Core Features

### Key Browser

The Key Browser lists, searches, and deletes the keys of the connected
Redis database as a tree. Key names are split on `:` — the Redis
namespace convention — so prefixes become folders: `user:1:name`
appears under folder `user`, then subfolder `1`. Folders show how many
keys they contain (`user/ (42)`), start expanded, and stay collapsed
if you collapsed them (a delete or search never re-expands your view).
Keys that are also prefixes (for example `user:1` alongside
`user:1:name`) render as real keys that have children — a key never
disappears behind its folder. An empty result is shown with a
`(no keys)` filler row, so an empty database looks different from a
failed fetch.

![The Key Browser tree over a 42-key demo database: folders show key
counts, and the selected leaf key `user > 1 > name` reports
`string · persistent` in the `Type / TTL`
column](assets/key-browser/tree.png)

*Captured from the shipped component over a live Redis holding 42
demo keys; the status bar reads `42 keys`.*

#### Opening the Key Browser

**Current state.** The Key Browser is wired into the packaged
application as the **Keys** tab: select a profile on the Connections
tab and press **Connect**, and the app builds a `KeyBrowser` over the
live client, attaches it to the shared `KeyBrowserSession`, and
switches to the Keys tab. Before you connect, the tab shows only the
`(no keys)` filler row. The browser also ships as an embeddable
component (`src.key_browser.ui`): embed `KeyBrowserTreeView` in any
Tk parent and attach a `KeyBrowserSession` backed by a connected
`KeyBrowser`; the API Reference documents both contracts
(`KeyBrowserSession`, `KeyBrowserTreeView`) with a wiring example.
Everything below describes the browser's behaviour once attached.

Once opened, the browser shows:

- A toolbar with a **Search:** entry, a **substring / glob** mode
  dropdown, and **Apply**, **Clear**, and **Refresh** buttons;
  **Delete Selected** sits at the right-hand end.
- The key tree in two columns: `Keys` and a read-only `Type / TTL`.
- A status bar along the bottom reporting the outcome of every action
  (key counts, confirmations, errors).

#### Searching keys

Type in the search box and press Enter (or click **Apply**) to filter
by key name. A mode dropdown next to the box chooses how the query is
interpreted:

- **substring** (default) — case-insensitive match anywhere in the key
  name, so `name` finds `User:1:Name`.
- **glob** — a Redis key pattern such as `user:*` or `cache:?7`, where
  `*` matches any run of characters and `?` exactly one.

Results are sorted and de-duplicated, and the status bar reports the
outcome (for example `42 keys match 'user:' (substring)`). **Clear**
drops the filter; **Refresh** re-fetches from the server. If the
server can't be reached during a refresh, your current tree stays on
screen and the status bar shows `Refresh failed: …` — transient
network problems never blank the browser.

![The Key Browser narrowed by a glob query `cache:*` (mode dropdown on
`glob`): six matching keys under `cache/ (6)`, and the status bar
reading `6 keys match 'cache:*' (glob)`](assets/key-browser/search.png)

*Captured from the shipped component over the same 42-key live demo
database.*

#### Viewing key details

Select a key row to inspect it. The second column reports the key's
data type and remaining TTL as read-only information
(`string · persistent`, `hash · 90s`). Only one key can be selected
at a time, and selecting a folder clears the selection — folders group
keys, they are not keys themselves.

There is no detail pane: today the `Type / TTL` column is all the
per-key inspection the browser offers. A value editor for the
selected key (the Value Inspector, described below) is planned as
part of the MANIFEST scope but has **not shipped yet**, and filtering
by data type is likewise not implemented (see Known Limitations).

#### Deleting keys

Select one key and click **Delete Selected**. A confirmation dialog
(`Permanently delete key 'user:1:name' from Redis?`) guards every
deletion. On confirm, the key is removed from Redis and from the tree,
and the status bar confirms it (`Deleted 'user:1:name' · 41 keys`).
Only single-key deletion exists today — the tree takes one selection
at a time; pressing **Delete Selected** with only a folder selected
prompts `Select a key to delete first.` instead of removing anything;
and deleting a key that vanished in the meantime is reported as
`'…' did not exist` rather than an error.

![The modal confirmation dialog guarding a delete: `Permanently delete
key 'user:1:name' from Redis?` with **No** / **Yes** buttons, over the
key browser tree](assets/key-browser/delete-confirm.png)

*Captured from the shipped component; confirming **Yes** removes the
key from Redis and refreshes the tree.*

#### Common usage examples

All three walkthroughs assume a connected database holding 42 keys,
among them `user:1:name`, `user:1:email`, `session:87:token`,
`cache:a7`, and `cache:b7`.

**Browse a namespaced dataset.**

1. Click **Refresh**. The tree fills with every key and the status
   bar reads `42 keys`.
2. Click the twisty beside `session/` to collapse that folder. It
   stays collapsed through later searches, deletes, and refreshes.
3. Expand `user/`, then its subfolder `1/`, and click the row `name`
   (the full key `user:1:name`). The second column shows its type and
   TTL — for example `string · persistent`.

**Find keys by substring, then by glob.**

1. Type `name` in the search box, leave the mode at **substring**,
   and press Enter. The tree narrows to every key whose name contains
   that text (`User:1:Name` included — matching ignores case) and the
   status bar reports the count, for example
   `5 keys match 'name' (substring)`.
2. Switch the mode dropdown to **glob**, replace the query with
   `cache:?7`, and click **Apply**. `?` matches exactly one
   character, so the tree shows `cache:a7` and `cache:b7` — status
   bar: `2 keys match 'cache:?7' (glob)`.
3. Click **Clear** to drop the filter and show the full keyspace
   again.

**Locate and delete a stale key.**

1. Search `token` in **substring** mode and select
   `session:87:token`.
2. Click **Delete Selected**. The dialog asks
   `Permanently delete key 'session:87:token' from Redis?` — click
   **No** to abort with nothing touched.
3. Click **Delete Selected** again and confirm with **Yes**. The key
   disappears from the tree and the status bar confirms
   `Deleted 'session:87:token' · 41 keys`.
4. If someone else already deleted the key, the same flow ends with
   `'session:87:token' did not exist` in the status bar instead of an
   error, and the tree updates to what the server actually holds.

### Value Inspector (planned)

A value editor — strings in a type-aware editor, hashes/lists/sets/
sorted sets field by field, streams with their metadata — is planned
as part of the MANIFEST scope but has **not shipped yet**. Today key
selection stays inside the Key Browser, whose `Type / TTL` column is
the only per-key inspection available.

### Command Runner

The Command Runner is an interactive console for talking to the
connected Redis instance directly. Type one Redis command at the
`redis>` prompt and press Enter; each exchange renders below in a
transcript styled after `redis-cli`, showing the command you typed
and its reply in full structure.

![The Command Runner console with three exchanges: PING answered by
PONG, SET demo:greeting "hello world" answered by OK, and
GET demo:missing answered by (nil), each followed by an italic
timing footer](assets/command-runner/first-commands.png)

*Three commands at the prompt: status replies, a quoted argument
sent as one value, and a missing key rendered as `(nil)`.*

#### Command Runner prerequisites

- An open connection to a Redis instance. Set one up in the
  Connection Manager first; the runner executes commands against the
  connection you have active. Commands typed while disconnected are
  reported as errors instead of being queued (see troubleshooting
  below).
- Whatever command permissions your user has on the server apply
  unchanged. The runner sends commands through without deciding what
  is safe; anything the server rejects is reported verbatim.

#### Writing Commands

- Enter one command per press of Enter: the verb comes first,
  followed by its arguments, for example `SET demo:greeting "hello
  world"`.
- The verb is case-insensitive — `get key` and `GET key` run the same
  command. It is dispatched as written, with no client-side
  interpretation of what the command does.
- Arguments use POSIX shell quoting. Wrap values that contain spaces
  in double quotes and they arrive at the server as a single
  argument. Quote characters and escapes such as `\n` and `\t`
  survive the round trip and are re-escaped in the display.
- A command name must start with a letter and may contain letters,
  digits, `_`, `.`, `-`, and `|`. The pipe is allowed deliberately so
  forms like `CLIENT|INFO` parse as one command name.
- As you type, the input line is syntax-highlighted: the verb,
  ALL-CAPS subcommands and flags, quoted strings, and numbers each
  get their own colour.

#### Key Bindings

- **Enter** — execute the current line.
- **↑ / ↓** — recall previous and next commands from your history.
  Moving past the newest entry restores the draft you were typing.
- **Tab or Ctrl-Space** — complete the word under the cursor. The
  first press inserts the longest common prefix of the available
  candidates; further presses cycle through them in place. The
  candidate popup accepts on Enter or double-click and dismisses on
  Escape or when focus leaves the input.

![The completion popup open over the partial verb HGETA at the
prompt, with rendered replies above: HGETALL demo:user:1 as numbered
field/value lines and LRANGE demo:list as a numbered list containing
a nested array](assets/command-runner/completion-and-arrays.png)

*Tab completion in progress, next to the numbered reply shape:
`HGETALL` renders field/value alternation, and nested arrays indent
three spaces per level.*

#### Reading Replies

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

- Commands that reach execution end with an italic timing footer
  such as `0.1 ms`; failures that reach the server or the connection
  check read `failed after 0.1 ms`. Local validation failures — an
  empty line, a line that cannot be parsed, or an invalid command
  name — are not timed and show no footer. A successful command
  whose reply is blank shows `(empty reply)`.
- The transcript keeps the most recent 1,000 lines; older output is
  evicted automatically so the console stays responsive in long
  sessions.

#### Command History

- Every command you attempt is recorded — including ones the server
  rejected — so ↑ can bring a failing command back for a
  fix-and-retry. Blank lines and input that never parsed as a command
  are not recorded, and repeating the same command twice in a row
  stores it only once.
- History holds the last 200 commands; the oldest are evicted as new
  ones arrive.
- History is saved to `~/.redis_explorer/command_history.json` and
  restored at startup, so the previous session's commands are ready
  to recall. Saves happen in the background shortly after each
  command and once more when you close the application; a missing or
  corrupted history file simply starts you with an empty history
  instead of blocking the console.

#### Command Runner Troubleshooting

Every failure is reported inline in the transcript, in red. The
console stays open and usable no matter what the command did —
failures never pop up dialogs and never interrupt your session.
Failures that reach the server or the connection check are followed
by a `failed after …` timing footer; validation failures (an empty
line, a parse error, an invalid command name) show only the red
error line.

![Two failures rendered in red inside the console: a GET typed on a
disconnected console showing Not connected to Redis dot Open a
connection first, then retry and a wrong-arity SET showing the raw
server error ERR wrong number of arguments, each closed by a failed
after footer](assets/command-runner/error-handling.png)

*Client-side complaints on top, a raw server `-ERR` reply below —
both stay in the transcript with a `failed after` footer.*

The messages you will see most often:

- `Empty command — type a Redis command (e.g. PING) and press
  Enter.` — Enter was pressed on an empty prompt.
- `Could not parse command: No closing quotation.` — a double quote
  was left open somewhere on the line; close it and try again.
- `Invalid command name '...': must start with a letter and contain
  only letters, digits, '_', '.', '-' or '|'.` — the first word of
  the line is not a legal Redis command name, for example because it
  starts with a digit. Nothing was sent to the server.
- `Not connected to Redis. Open a connection first, then retry.` —
  there is no active connection. Reconnect in the Connection Manager
  and press ↑ to rerun the command.
- Messages that quote the server's own text (for example `ERR wrong
  number of arguments for 'set' command`) mean the command reached
  Redis and was rejected there. The wording is exactly what redis-cli
  would show; fix the command syntax or permissions and resend.
- Messages that begin with an exception class name (for example
  `ConnectionError: ...`) are local or network failures rather than
  server complaints — check connectivity and the connection's
  settings in the Connection Manager.

If ↑/↓ stops recalling commands across sessions, the application
could not read or write its history file; command execution is
unaffected, and a failed save at shutdown is reported without
closing the console.

### Data Visualisation

The visualisation dashboard plots your Redis workload with two
Matplotlib charts — a **memory-usage** area chart and a
**key-distribution** bar chart — refreshed in place from a single
toolbar action or an auto-refresh tick. Open it to get a quick visual
read of how much memory an instance is consuming over time and how
its keys are spread across data types.

![The visualisation dashboard's two stacked charts: the Memory Usage
area chart above and the Key Distribution bar chart below](assets/visualisation/visualisation-dashboard.png)

*The visualisation dashboard: memory-usage area chart above,
key-distribution bar chart below.*

For live Pub/Sub traffic and the slow log, use the separate server
dashboard described in Real-time Monitoring; the two windows serve
different purposes and can be open side by side.

#### Opening the Dashboard

Before you start, make sure that:

- You are running from a source checkout with dependencies installed
  (`uv sync` in the repository root).
- Your interpreter provides Tkinter (on Debian/Ubuntu, install the
  `python3-tk` package) and Matplotlib.

Run the dashboard from a source checkout, in the repository root:

```bash
uv run python -m src.ui.chart_dashboard
```

The window — titled **Redis Explorer — Visualisation Dashboard** — is
arranged as follows:

- A toolbar with a **Refresh** button and an **Auto-refresh**
  checkbox. Auto-refresh is off by default; enabling it refreshes both
  charts about every two seconds.
- Two resizable panes stacked in a draggable split: **Memory Usage**
  on top, **Key Distribution** below. Drag the sash to resize them.
- A status bar at the bottom reporting how many refreshes have run,
  the time of the last refresh (for example
  `3 refresh(es) - last refresh 14:02:11`), and the most recent
  error, if any.

Both charts render immediately at launch with pre-filled history, so
there is no empty-window phase while you wait for data.

#### Chart Types

![Memory Usage area chart: the 'used' series with markers and the flat
'peak' reference line, plotted as Time (sample) against Memory
(MB)](assets/visualisation/visualisation-memory-usage.png)

*Memory usage area chart with `used` and `peak` series.*

**Memory Usage** — a line chart with the area under each line lightly
filled. It plots memory samples over time: the x-axis is the sample
number (`Time (sample)`) and the y-axis is memory in megabytes
(`Memory (MB)`). Two series appear in the legend:

- `used` — the measured usage at each sample point, drawn with small
  markers.
- `peak` — the highest value inside the visible window, drawn as a
  flat reference line so you can compare current usage against the
  window maximum at a glance.

The chart keeps a rolling window of the 40 most recent samples; older
points slide off the left edge as new ones arrive (a little over a
minute of history at the default auto-refresh rate).

![Key Distribution bar chart: one bar per Redis type (string, hash,
list, zset, set), plotted as Bucket against Count](assets/visualisation/visualisation-key-distribution.png)

*Key distribution bar chart, one bar per Redis type.*

**Key Distribution** — a vertical bar chart of key counts per bucket.
The default view groups keys by Redis type (`string`, `hash`, `list`,
`zset`, `set`), one bar per type: the x-axis is the bucket
(`Bucket`) and the y-axis is the number of keys (`Count`). All bars
update together on every refresh, so relative heights always reflect
the same point in time.

#### Interpreting the Charts

- **Memory Usage:** a flat `used` line means steady-state memory; a
  line that climbs across the window suggests keys are being added or
  values growing faster than they expire. The gap between `used` and
  `peak` shows how close current usage is to the recent maximum — a
  `used` line pinned near `peak` means the instance is at its recent
  high-water mark for the visible window.
- **Key Distribution:** compare bar heights to see which data types
  dominate the keyspace; a type that towers over the others is where
  capacity and cleanup efforts pay off. Watch how bars move after you
  run an operation to see its effect on the key mix.

**Note:** the default data source is a simulator. Out of the box,
both charts plot a built-in sample feed — a simulated stream of memory
usage and per-type key counts — so the dashboard shows meaningful
shapes from the first second. Live polling of a real Redis instance
(`INFO memory` / `DBSIZE`) is not yet wired into the dashboard; until
it is, treat on-screen values as illustrative rather than as
measurements of your instance. See Known Limitations.

#### Data visualisation troubleshooting

- **The window does not open.** Both Tkinter and Matplotlib must be
  installed; if either is missing the command exits with an import or
  `tkinter is unavailable` error. Install `python3-tk` (Debian/Ubuntu)
  and add Matplotlib with `uv sync`, then run again.
- **The status bar shows `sampler: …` or `chart: …`.** The data source
  or a chart update failed; the dashboard deliberately keeps the
  previous plot on screen and records the error text in the status bar
  instead of crashing. The next successful refresh overwrites it.
- **The charts stop changing.** Click **Refresh** manually; if the
  status bar's refresh count increases but the plots stay identical,
  the data source is returning the same window (or has failed — check
  for an error message in the status bar).
- **A pane is too small to read.** Drag the horizontal sash between
  the two charts, or maximise the window; each chart rescales its
  axes to the visible window on the next redraw.

### Topology Support

Redis Explorer connects to three deployment styles — **Standalone**,
**Redis Cluster**, and **Sentinel**. The topology is chosen in the
connection dialog before you connect; common fields (name, ACL
username, password, TLS) apply to all three, and switching the
topology swaps only its own fields.

#### Choosing a topology

The **Topology** selector sits in the dialog's **Connection** group,
above the server panels, so the chosen mode is explicit before you
fill anything in. Switching topology swaps only that panel — values
typed into the other panels are kept while you compare. Invalid input
never opens a socket: **Save** and **Test Connection** both validate
first, and every problem is listed as a red `Field: message` line
(see [Connection Manager](#connection-manager)).

- **Standalone** – a single Redis server addressed by host and port.
- **Cluster** – a sharded Redis Cluster; seed nodes let the client
  discover the rest of the cluster and route each key to its shard.
- **Sentinel** – primary/replica high availability supervised by
  Sentinel processes; the app connects to whichever node Sentinel
  currently reports as the master of your service.

#### Standalone

Enter **Host**, **Port** (default `6379`) and **Database (db)**
(default `0`). One client connection is kept for the session and
rebuilt on the next command after a connection error.

#### Redis Cluster

- **Seed nodes** tell the client where to find the cluster: any
  reachable members, written as `host:port` pairs separated by
  commas (spaces or semicolons also work). Leaving the field empty
  uses the Host/Port fields as the single seed node.
- The client fetches the slot map from the seeds and routes every
  command to the node that owns each key's shard, refreshing the map
  automatically when slots migrate or nodes are replaced.
- **Retry attempts** controls how often a command that hits a
  cluster error (for example a shard that just moved) is retried
  before the error is reported.
- Node membership comes from the server's `CLUSTER NODES` report,
  which is fetched once per connection and refreshed when the
  connection is rebuilt.

#### Sentinel (high availability)

- **Sentinels** – `host:port` pairs of your Sentinel processes
  (conventionally port `26379`); at least one is required.
- **Service name** – the monitored master's name (for example
  `mymaster`); required.

On connect, Redis Explorer asks the Sentinels in configured order
until one reports the current master, then connects to that node. A
Sentinel that does not answer within its timeout is skipped, and when
none answer the error lists every attempt.

When a command fails with a connection error during use, the master
is resolved again. If it moved, later commands transparently target
the new master and a fail-over event (previous address, new address,
reason) is emitted; if the address did not change, only the socket is
rebuilt. Fail-overs observed on a connection are counted.

#### Credentials and TLS per topology

- The ACL **username** and **password** authenticate against the
  Redis server itself — the standalone instance, the cluster
  members, or the master resolved via Sentinel.
- Sentinel processes may protect themselves with their own
  credentials (`sentinel_username` / `sentinel_password` in saved
  profiles). They are sent only to the Sentinels, never to the
  monitored Redis.
- TLS works on every topology. Certificate paths take effect only
  while **Use TLS** is enabled; with TLS off they are ignored.

#### Topology settings in saved profiles

Saved connection profiles stay compatible with files written before
topology support: a profile without a `topology` key loads as
`standalone`. Per-topology details live in optional sections — a
cluster profile:

```json
{
  "name": "prod-cluster",
  "topology": "cluster",
  "username": "explorer",
  "tls": true,
  "tls_ca_certs": "/ca.pem",
  "cluster": {
    "seeds": ["10.0.0.1:6379", "10.0.0.2:6379"],
    "retry_attempts": 3
  }
}
```

and a Sentinel profile:

```json
{
  "name": "prod-ha",
  "topology": "sentinel",
  "sentinel": {
    "sentinels": ["10.0.0.1:26379", "10.0.0.2:26379"],
    "service_name": "mymaster"
  }
}
```

Endpoints accept `host:port`, a bare host (implying port `6379`), or
bracketed IPv6 such as `[::1]:6379`. Unknown profile keys are
rejected when the file loads instead of being silently ignored.

#### Topology troubleshooting

- **"unknown topology …"** – allowed values are `standalone`,
  `cluster`, and `sentinel`.
- **"sentinel 'service_name' is required"** and **"sentinel
  'sentinels' needs at least one host:port endpoint"** – both
  Sentinel fields must be filled in.
- **"no Sentinel answered for service …"** – none of the listed
  Sentinels could be reached; check addresses, ports, timeouts, and
  Sentinel credentials.
- **invalid endpoint** – endpoints must look like `host` or
  `host:port`, with a port between 1 and 65535.

### Real-time Monitoring

The server dashboard watches a running Redis instance through two
live panes: a **Pub/Sub monitor** and a **slow-log viewer**. Each
monitor runs on its own background thread with automatic reconnect, so
the window stays responsive and connection errors never crash the GUI.
One **Start** action drives both monitors at once.

#### Opening the dashboard

Before you start, make sure that:

- You are running from a source checkout with dependencies installed
  (`uv sync` in the repository root).
- Your interpreter provides Tkinter (on Debian/Ubuntu, install the
  `python3-tk` package).
- The Redis instance you want to watch is running and reachable at the
  host and port you enter on the top bar.

Run the dashboard from a source checkout, in the repository root:

```bash
uv run python -m src.visualization.dashboard
```

![Monitoring dashboard](assets/monitoring-dashboard.png)
*The server dashboard running against a live Redis instance: the
Pub/Sub monitor above, the slow-log viewer below.*

The window is arranged as follows:

- A top bar with `host:` (default `localhost`), `port:` (default
  `6379`), and `channels:` (comma-separated list, default `alerts`)
  fields, and a **Start**/**Stop** toggle button.
- Slow-log filter fields, `min duration (ms):` and
  `command contains:`, applied with the **Apply filters** button.
- Two resizable panes stacked vertically: **Pub/Sub messages** on top
  and **Slow log (filtered)** below.
- A status bar at the bottom reporting `running` or `stopped`, how
  many lines each pane holds, and the most recent error, if any.

#### Watching Pub/Sub channels

1. Enter the host and port of the Redis instance to monitor.
2. List the channels to watch in the `channels:` field, separated by
   commas (for example `alerts,audit`).
3. Click **Start**. The button changes to **Stop** and the status bar
   shows `running`.

Each published message appears as one line in the Pub/Sub pane:

```text
[2026-12-04T09:30:00Z] alerts: disk usage above 90%
```

- Timestamps are UTC (ISO-8601); payloads are decoded as UTF-8, with
  invalid bytes shown as replacement characters.
- Channel names are exact and case-sensitive; the monitor does not
  support wildcard or pattern subscriptions.
- The channel box adds subscriptions when you click **Start**.
  Removing a name from the box (including the default `alerts`) does
  not unsubscribe a running dashboard; restart it to reset
  subscriptions.
- If the connection drops, the monitor reconnects automatically after
  about two seconds and keeps your subscriptions. Messages published
  while disconnected are not replayed.

![Pub/Sub messages pane](assets/monitoring-pubsub.png)
*The Pub/Sub pane watching the `alerts` and `audit` channels on a
live instance.*

#### Browsing the slow log

The slow-log pane polls `SLOWLOG GET` on the connected instance every
two seconds and appends newly recorded entries, oldest first. When you
start monitoring, the pane fills with the most recent entries the
server already holds (up to its reply default of ten); each entry then
appears exactly once:

```text
[2026-12-04T09:30:02Z] id=42 duration=15ms CMD: GET key
```

![Slow log pane](assets/monitoring-slow-log.png)
*The slow-log viewer mid-session: initial server entries plus newly
recorded ones, each appearing exactly once.*

To narrow the view, fill in the filter fields and click
**Apply filters**:

- `min duration (ms):` hides entries faster than the given number of
  milliseconds.
- `command contains:` keeps only entries whose rendered command
  contains the text, case-insensitively.

Filters affect entries fetched after you apply them; entries already
skipped by a stricter filter are not replayed when you loosen it.
Whether an entry exists at all is decided by the server: only commands
slower than its `slowlog-log-slower-than` threshold are recorded, and
the ring buffer is capped at `slowlog-max-len`.

#### Shared behaviour

- Both panes are read-only live tails capped at 500 lines each; older
  lines drop off as new ones arrive, and the view follows the newest
  line.
- Errors never interrupt the panes: a failed fetch or an invalid field
  value is reported in the status bar (for example `invalid port
  '6379a'`) while the other monitor keeps running.
- Click **Stop** to shut both monitors down; click **Start** again to
  resume against any edited host, port, or channel settings.

#### Monitoring troubleshooting

- **No messages in the Pub/Sub pane**: confirm monitoring is `running`
  in the status bar, that publishers publish after you clicked
  **Start** (nothing is replayed from before), and that the channel
  name matches exactly, including case. Verify with
  `redis-cli publish alerts test`.
- **Slow-log pane stays empty**: this is normal on a quiet or freshly
  restarted server — only commands slower than
  `slowlog-log-slower-than` are recorded. Check what the server holds
  with `redis-cli SLOWLOG GET`, and confirm your ACL user may run
  `SLOWLOG`; a refused command surfaces as an error in the status bar.
- **Slow-log entries missing after changing filters**: a poll's
  filtered-out entries are consumed and never re-delivered. Set
  filters before clicking **Start** when you want a complete view.
- **`invalid port` or `invalid min duration` in the status bar**: fix
  the field, then click **Start** (or **Apply filters**) again; the
  bad value does not affect the running monitor.
- **Gaps after a network blip**: monitors reconnect automatically,
  but anything published or recorded while disconnected is missing
  from the panes.
- **Dashboard window will not open**: the dashboard GUI requires
  Tkinter; install it for your interpreter (on Debian/Ubuntu, the
  `python3-tk` package). The headless controller remains usable for
  scripting.

### Export and Import

Export saves the values of selected keys to a JSON snapshot file; Import
loads such a snapshot back into the connected Redis instance. The feature
ships as two named commands in the command-runner registry —
**Export Keys…** (`export_keys`) and **Import Snapshot…**
(`import_snapshot`) — each opening its own dialog flow. Both require an
active connection; while disconnected the command reports *"Not connected
to Redis. Connect first, then retry export."* (or `…retry import.`).

> **Current state.** The two commands are registered through
> `install_export_import_commands()` and attach to any Tk menu via
> `attach_menus()`, but the main application window's menu bar does not
> yet list them; menu-bar integration is tracked as follow-up work. Until
> then the dialogs are reachable through the command-runner registry and
> headless dialog hosts (see *Scripting and headless use* below), and the
> snapshot contract itself is fully usable from scripts.

#### Exporting keys

1. Connect to the Redis instance whose keys you want to save.
2. Choose **Export Keys…**. A dialog lists every key in the connected
   database (discovered with `SCAN`); type in the filter box to narrow
   the list and click rows to check them. **Select all** and
   **Select none** act on the keys currently matching the filter.
3. Click **Export**, then choose a destination folder and file name. The
   suggested name is `redis-snapshot-<timestamp>.json`, where the
   timestamp is the current UTC time, for example
   `redis-snapshot-20261204T093000Z.json`.
4. A confirmation dialog reports how many keys were exported and to
   which path.

![The key-selection dialog as shipped: the filter box narrows the list
to the six `cache:*` keys, clicked rows toggle between ☐ and ☑ (two are
checked here), and Select all / Select none act on the filtered
keys](assets/export-import/select-keys.png)

*The ☐/☑ checklist toggles on click; the filter is case-insensitive and
matches key-name substrings.*

Cancelling the key selection or the file chooser aborts the export with
no side effects. Selecting no keys shows a "Nothing to export" notice
and writes no file.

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

#### Importing keys

1. Connect to the target Redis instance.
2. Choose **Import Snapshot…** and select a JSON file produced by the
   Export feature. The application first validates the file's structure
   and integrity hash; an invalid or tampered snapshot is rejected with
   an explanatory error dialog and nothing is written.
3. A preview dialog shows the file path, the export timestamp, and the
   key count, together with the warning: "Keys that already exist will
   be overwritten." Click Yes to apply or No to abort cleanly.
4. All snapshot keys are then written in one batched pipeline operation
   (Redis `PIPELINE` of `SET` commands). A confirmation reports how many
   keys were imported.

![The import confirmation as shipped: the snapshot file name, export
timestamp, and key count above the overwrite warning, with Yes and No
buttons](assets/export-import/confirm-import.png)

*The preview is computed before anything is written: a snapshot that
fails validation never reaches the confirm step.*

Import applies the snapshot as a whole: if the write step fails, the
whole import is reported as failed via an error dialog, so fix the cause
(for example the connection) and run it again rather than expecting a
partial import. Existing keys with the same names are overwritten.

#### Notes and limitations

- Snapshots are plain text files and safe to archive or inspect; do not
  edit them, because any change breaks the integrity check on import.
- Both operations use the current connection, including its TLS and ACL
  settings.

#### Scripting and headless use

The snapshot file contract lives in `src/command_runner/export_import.py`
and is independent of the GUI, so scripts can produce and consume the
same snapshots the dialogs write:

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

The dialog flows themselves are drivable without a menu bar: register
the commands with a Redis client provider and a dialog backend — either
any `DialogHost` implementation (`host=…`) or the application's Tk root
window (`root=…`) — then dispatch by id:

```python
from src import command_runner

# The provider is consulted on every call, so (re)connections are picked
# up without reinstalling the commands.
command_runner.install_export_import_commands(
    lambda: client, root=my_tk_root,
)
command_runner.attach_menus(my_menu)  # adds both commands to a Tk menu
result = command_runner.dispatch("export_keys")  # FlowResult(status=…)
```

### Theme Switching

Redis Explorer ships two interface themes (MANIFEST §5, M9): **Light**
(the default) and **Dark**. There are no custom themes; `"light"` and
`"dark"` are the only valid values.

- **What each theme means.** The light theme paints the window with a
  white background (`#ffffff`) and near-black text (`#1a1a1a`) for
  readability in well-lit environments. The dark theme uses dark
  charcoal surfaces (window `#1e1e1e`, panels `#2b2b2b`, buttons
  `#333333`, menus `#262626`) with light text (`#e8e8e8`), reducing eye
  strain in low-light conditions. Each theme defines the colours for
  the same widget roles: background, panel, button, menu, label, and
  foreground text.
- **Switching themes in the app.** Open the **View** menu. The
  **Light** and **Dark** radio items mark the active theme and switch
  to it when clicked; the **Switch Theme (Light → Dark)** command
  below the separator flips between the two themes in one click, and
  its label always names the direction of the next switch (for
  example, "Switch Theme (Dark → Light)" while the dark theme is
  active). Every change repaints the window immediately — no restart
  is needed — and the status bar shows the active theme (for example,
  `theme: dark`). There is no keyboard shortcut for theme switching.
- **How selections persist.** The chosen theme is stored under the
  `"theme"` key of a JSON file named `settings.json` in the Redis
  Explorer installation root, created on the first theme change (for
  example `{ "theme": "dark" }`). Any other keys already present in the
  file are preserved when the theme is written. If the file is missing,
  unreadable, or contains an invalid value, the application falls back
  to the light theme rather than raising an error. Theme names are
  matched case-insensitively (`"Dark "` is accepted as `"dark"`); an
  unknown name is rejected and changes nothing. The saved theme is
  restored automatically on the next start.
- **How themes are applied.** The theme engine is the `ThemeManager`
  API in `src/visualization/theme_manager.py` — `set_theme("dark")`,
  `toggle_theme()` (cycles light → dark → light), `get_current_theme()`,
  and `apply_theme(widget)`, which repaints ttk widgets immediately with
  the current palette. See the API Reference for the full surface.

![The full Redis Explorer window in the light theme: white surfaces
with near-black text, the Keys tab populated over a 42-key demo
database, and a status bar reading `Connected to demo-local
(127.0.0.1:6399) · theme: light`](assets/theme-switching/light-theme.png)

*Captured from the shipped application window; the status bar always
shows the active theme.*

![The same window in the dark theme: charcoal surfaces with light
text, the same 42-key database, and a status bar reading
`Connected · theme: dark`](assets/theme-switching/dark-theme.png)

*The dark palette reduces eye strain in low-light conditions; every
widget role repaints from the same palette.*

![The View menu open over the light-theme window: the Light item is
marked active, Dark sits below it, and a separator is followed by the
`Switch Theme (Light → Dark)` command](assets/theme-switching/view-menu-open-light.png)

*The View ▸ theme controls as shipped: a radio pair for explicit
selection and a command item for one-click toggling.*

## Troubleshooting

- **Cannot connect**: verify host and port, that the server is reachable
  (for example with `redis-cli ping`), and that a local firewall or
  security group is not blocking the connection.
- **TLS handshake failures**: confirm the certificate paths match your
  server's TLS configuration and that the certificates have not expired.
- **Authentication errors** (`WRONGPASS` or `NOPERM`): check the ACL
  username and password, and confirm the user is permitted to run the
  commands you are using.
- **GUI freezes**: ensure a long-running command has not blocked the
  application; restart it if it stays unresponsive.
- **Missing charts**: install `matplotlib` (`pip install matplotlib`).
- **Export fails**: make sure you are connected to the Redis instance,
  then check write permissions of the destination directory and
  available disk space. An export failure dialog naming a key usually
  means that key holds a non-string value (see Known Limitations).
- **Import rejected**: fix the cause named in the error dialog. "Snapshot
  file not found" points to a moved snapshot; an integrity/hash mismatch
  means the file was modified after it was exported — export the keys
  again.

## Known Limitations

- Redis Explorer is a desktop application only; there is no web-based or
  mobile interface.
- Visualisation is limited to the built-in charts; advanced analytics
  and database migration tools are out of scope. TTL analysis charts
  (MANIFEST §1) are not implemented yet — the dashboard offers the
  memory-usage and key-distribution charts only.
- The visualisation dashboard opens as its own window (via
  `python -m src.ui.chart_dashboard`), is not yet integrated into the
  main application menu, and plots a built-in simulated sample feed;
  live Redis polling for the charts is not yet wired in.
- Export/import handles string values only; keys holding other Redis
  types (lists, sets, sorted sets, hashes, streams) cannot be included
  in a snapshot yet.
- The main application window does not yet list **Export Keys…** and
  **Import Snapshot…** on its menu bar; the commands are available
  through the command-runner registry (`install_export_import_commands`,
  `attach_menus`, `dispatch`) and headless dialog hosts.
- The Key Browser lists, searches, and deletes keys only: TTL editing
  and data-type filtering (MANIFEST §5 M3) are not implemented, the
  `Type / TTL` column is read-only, and deletion works on one selected
  key at a time (no multi-select). The value inspector described in
  MANIFEST §1 has no implementation yet.
- The real-time monitoring dashboard is embedded in the main
  application's **Monitoring** tab, but it does not reuse a saved
  connection profile: enter the host, port, and channels on its top
  bar and press **Start** manually. It also opens as its own window
  via `python -m src.visualization.dashboard`.
- Monitoring panes are live tails capped at 500 lines with no save or
  export of the captured history, and Pub/Sub subscriptions do not
  support channel-name patterns.

---

This guide is maintained in the Redis Explorer repository under `docs/`.
If you find errors or missing coverage, please open an issue.
