# Monitoring Widget Contracts (M7)

## Pub/Sub Widget (`src/visualization/pubsub_widget.py`)
- **Channel / Topic**: Configured via `channels` argument to `PubSubWidget`; subscribes to each listed Redis channel.
- **Message schema** (dict per entry returned by `get_new_messages()`):
  - `timestamp` – ISO‑8601 UTC string (e.g. `2023-01-01T12:00:00Z`). **Required**.
  - `channel` – string name of the channel the message arrived on. **Required**.
  - `data` – raw payload (bytes) from Redis; decoded to UTF‑8 string on retrieval. **Required**.
- **Optional fields**: none.
- **Malformed‑message behavior**: Non‑`message` Redis Pub/Sub packet types are ignored by the internal loop (`item['type'] != 'message'`). If `data` is not bytes, the queue still stores it; UI should handle decoding errors gracefully (the code decodes with `errors='replace'`).
- **Observable widget update**: Each call to `get_new_messages()` (or `get_formatted_messages()`) returns a list of newly‑received messages; UI renders lines like `[timestamp] channel: data`. Tests assert that after publishing a test message, the widget’s queue contains a dict matching the schema and that the formatted string matches the expected pattern.

## Slow‑Log Widget (`src/visualization/slowlog_widget.py`)
- **Channel / Topic**: No Pub/Sub channel; widget polls `SLOWLOG GET` on the configured Redis host/port.
- **Message schema** (dict per entry returned by `get_new_entries()`):
  - `id` – integer identifier of the slow‑log entry. **Required**.
  - `timestamp` – ISO‑8601 UTC string derived from the entry’s epoch seconds (`datetime.fromtimestamp(..., tz=timezone.utc).isoformat().replace('+00:00', 'Z')`). **Required**.
  - `duration` – integer duration in **milliseconds** (Redis reports microseconds; the widget converts µs → ms). **Required**.
  - `command` – list of command arguments as strings. Modern redis-py returns the rendered command as a single bytes blob (split on whitespace); legacy shapes pass argument parts (decoded UTF‑8, `errors='replace'`). **Required**.
- **Optional fields**: none.
- **Malformed‑message behavior**: Raw records arrive either as dicts (modern redis-py reply parsing: `id`/`start_time`/`duration`/`command`) or 4‑item sequences (`id, timestamp, duration, cmd`); both shapes are normalized. Anything else — including dicts missing required fields — is skipped. Filtering (`min_duration`, `command_contains`) silently drops entries that do not meet criteria. Errors in connection trigger reconnection logic; no exception propagates to the UI.
- **Observable widget update**: The UI polls `get_new_entries()` (or `get_formatted_entries()`) periodically; each new entry appears as a line like `[timestamp] id=42 duration=15ms CMD: GET key`. Tests simulate a mock Redis client, push a fabricated slow‑log entry, and verify that the widget queues a dict with the correct schema and that the formatted string matches the expected pattern.

## Server Dashboard Elements
- The main dashboard (`src/visualization/dashboard.py` – if present) integrates the Pub/Sub and Slow‑Log widgets. It does not introduce a separate message contract; it simply forwards the lists returned by each widget to the UI layer. The observable effect is that the dashboard UI updates its Pub/Sub pane and Slow‑Log pane whenever the respective widget’s queue yields new items.
- **Coverage requirement**: `src/visualization/pubsub_widget.py`, `src/visualization/slowlog_widget.py`, and the dashboard integration module (if existent) must each achieve **≥ 90 % test coverage** (unit + integration) in `src/tests/`.

*All contracts derived from MANIFEST §§1‑4 and the actual widget implementations.*