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
- Browse keys in a tree view, search and filter them, edit TTLs, and
  delete keys.
- Inspect and edit values for common Redis types in the value inspector.
- Run Redis commands interactively with auto-completion, history, and
  syntax highlighting.
- Visualise memory usage and key distribution as charts.
- Monitor Pub/Sub traffic and the slow log in real time.
- Export keys to JSON snapshots and import them back into any instance.
- Switch between light and dark themes.

Redis Explorer is distributed as a Python package on PyPI, as standalone
executables built with PyInstaller for Windows, macOS, and Linux, and
through Homebrew and Chocolatey.

For architecture details and contribution guidelines, see the Developer
Guide (`docs/developer_guide.md`).

## Installation

### Prerequisites

- Python 3.9+ installed (not needed for standalone executables).
- `git` for installing from a source checkout.
- Network access to the Redis instance(s) you want to explore.

### Install from PyPI

```bash
pip install redis-explorer
```

This installs the command-line entry point `redis-explorer`, which
launches the GUI.

### Install with Homebrew (macOS and Linux)

```bash
brew install redis-explorer
```

### Install with Chocolatey (Windows)

```powershell
choco install redis-explorer
```

### Standalone executable

Pre-built binaries are available on the GitHub releases page. Download
the archive for your platform, extract it, and run the `redis-explorer`
executable. No Python installation is required. Each release archive is
published with a SHA-256 checksum file; verify the checksum before use.

### First launch

Run `redis-explorer` from a terminal, or open the application shortcut
created by your package manager. On first start the connection list is
empty; add your first server with **Connections → Add New**.

## Configuration

Settings and saved connections live in the user configuration file at
`~/.redis_explorer/config.json`. The file is created automatically on
first start and can be edited manually while the application is closed.

### Connection Manager

- Open **Connections → Add New**.
- Choose the topology: **Standalone**, **Cluster**, or **Sentinel**
  (see [Topology Support](#topology-support)).
- Provide host and port (defaults to `6379` for standalone instances).
- Optionally configure TLS and ACL credentials, as described below.
- Click **Test Connection**; a green indicator confirms success.
- Saved connections appear in the sidebar. Select one and click
  **Connect** to open it, **Edit** to change it, or **Remove** to
  delete it.

### TLS

- Enable **Use TLS** in the connection dialog.
- Specify `ca.pem`, `cert.pem`, and `key.pem` as required by your
  server. Client certificates are optional for CA-only verification.
- Use the test button to confirm the handshake before saving.

### ACL authentication

- Enter the **Username** and **Password** fields. The UI masks
  passwords.
- Leave the username empty for legacy `requirepass`-only servers.
- Insufficient key or command permissions are reported as server errors
  while you use the application.

## Core Features

### Key Browser

- Tree view of keys with folders representing prefixes.
- Search by key name pattern and filter by data type.
- Edit TTL directly on a key; set `-1` to remove the expiration.
- Delete single keys or multi-selected groups after confirmation.

### Value Inspector

Selecting a key in the Key Browser opens its value in the inspector:

- String values are shown in an editor matched to the data type and can
  be edited directly.
- Hashes, lists, sets, and sorted sets are listed field by field;
  sorted sets also show each member's score.
- Streams show their metadata (length, last id) alongside recent
  entries.
- The inspector header reports the key type and remaining TTL.

### Command Runner

- Interactive console with auto-completion and syntax highlighting.
- History navigation via ↑/↓ arrows.
- Results are rendered in an output pane that preserves the raw reply
  structure.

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

#### Troubleshooting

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

The topology radio group sits above every other field so the chosen
mode is explicit before connecting. Invalid input never opens a
socket: validation problems appear next to the **Connect** button.

- **Standalone** – a single Redis server addressed by host and port.
- **Cluster** – a sharded Redis Cluster; seed nodes let the client
  discover the rest of the cluster and route each key to its shard.
- **Sentinel** – primary/replica high availability supervised by
  Sentinel processes; the app connects to whichever node Sentinel
  currently reports as the master of your service.

#### Standalone

Enter **Host**, **Port** (default `6379`) and **DB** index (default
`0`). One client connection is kept for the session and rebuilt on
the next command after a connection error.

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
loads such a snapshot back into the connected Redis instance. Both
commands are available from the application menu as **Export Keys…** and
**Import Snapshot…**, and require an active connection (you get a
"connect first" error while disconnected).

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

Import applies the snapshot as a whole: if the write step fails, the
whole import is reported as failed via an error dialog, so fix the cause
(for example the connection) and run it again rather than expecting a
partial import. Existing keys with the same names are overwritten.

#### Notes and limitations

- Snapshots are plain text files and safe to archive or inspect; do not
  edit them, because any change breaks the integrity check on import.
- Both operations use the current connection, including its TLS and ACL
  settings.

### Theme Switching

- Open the **View → Theme** menu and choose **Light** or **Dark**. The
  shortcut `Ctrl+T` (Windows/Linux) or `⌘T` (macOS) toggles the theme
  instantly.
- The chosen theme is saved in `~/.redis_explorer/config.json` under
  the `"theme"` key and applied automatically on startup.
- Light theme uses a bright background with dark text for readability
  in well-lit environments; dark theme applies a dark background with
  light text, reducing eye strain in low-light conditions. Custom
  themes can be added by editing the `"custom_themes"` array in the
  config file, following the documented JSON schema.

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
- **Import rejected**: fix the cause named in the error dialog. "No
  such file" points to a moved snapshot; an integrity/hash mismatch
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
- The real-time monitoring dashboard opens as its own window (via
  `python -m src.visualization.dashboard`) and is not yet integrated
  into the main application menu.
- Monitoring panes are live tails capped at 500 lines with no save or
  export of the captured history, and Pub/Sub subscriptions do not
  support channel-name patterns.

---

This guide is maintained in the Redis Explorer repository under `docs/`.
If you find errors or missing coverage, please open an issue.
