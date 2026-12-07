# Command Runner — Documentation-Ready Contract (M4)

**Card:** `t_2823947f` · **Grounded against:** `main` @ `e890207` (2026-12-07)
**Modules:** `src/command_runner/` — `integration.py`, `executor.py`, `results.py`, `history.py`, `completion.py`, `ui/console.py`
**Method:** every quoted output below was produced by a live headless run of `build_command_console()` against a stub client at this commit (scratch-only history paths; no repo file needed to pass). Consumers: `docs/user_guide.md` §Command Runner, `docs/developer_guide.md`.

---

## 1. What it is (and isn't)

The command runner is an **interactive GUI console** (`redis>` prompt) that executes one Redis command line per Enter — it is *not* a CLI program. There is no `argparse`, `__main__`, or `[project.scripts]` entry point anywhere in `src/command_runner/`. The single construction API is `build_command_console()` in [`integration.py`](integration.py); the app shell places the widget and users type Redis commands at the prompt. Do not document a `redis-explorer --help`-style CLI.

## 2. Command syntax (user-facing)

- One line per command: `VERB [arg …]`. The verb is uppercased and dispatched via redis-py `execute_command(verb, *args)`, so verbs are case-insensitive (`get k` ≡ `GET k`).
- **shlex/POSIX quoting** (`shlex.split(line, posix=True)`): `SET key "hello world"` sends one argument. Embedded `\n`, `\r`, `\t`, `\\`, `"` survive the round-trip and are re-escaped in displayed bulk strings.
- **Verb validation** (`[A-Z][A-Z0-9._|-]*` on the uppercased first token): must start with a letter; may contain letters, digits, `_`, `.`, `-`, `|`. The `|` is deliberate for subcommand pipes like `CLIENT|INFO`.
- One `execute()` call performs exactly **one** round trip — no retries, no implicit re-runs, cancellation out of scope.

## 3. Key bindings (Tk widget, [`ui/console.py`](ui/console.py))

| Key | Action |
|---|---|
| `Return` | submit / execute line |
| `↑` / `↓` | history recall, older/newer; past the newest entry the user's in-progress draft returns |
| `Tab` or `Ctrl-Space` | completion: first press inserts the longest common prefix of candidates, further presses **cycle** in place |
| popup `Return` / double-click | accept candidate |
| popup `Escape` / focus-out / typing in input | dismiss popup |

Input is syntax-highlighted live (Pygments lexer: keyword verb, ALL-CAPS subcommand/flag, string, number, argument). Completion candidates come from an injected `CompletionProvider`; completion never runs on the UI thread and an unattached provider yields no popup.

## 4. Reply rendering (redis-cli flavour — verified)

| Reply kind | Rendering |
|---|---|
| status / bulk string | raw text (`OK`, `PONG`) at top level |
| nil | `(nil)` |
| integer / float | bare number (`42`) |
| array | numbered lines `1) "alpha"`; nested arrays indent 3 spaces/level; empty → `(empty array)`; bulk elements quoted with escapes so types stay visible |
| map/dict (e.g. `HGETALL`) | flat numbered field/value alternation — the RESP2 transport shape |
| set | numbered, sorted for stable display |

Verified samples (live run, stub client):

```
redis> HGETALL demo:user:1          redis> LRANGE demo:list 0 -1
1) "name"                           1) "alpha"
2) "sherif"                         2) "beta"
3) "role"                           3) 1) "nested"
4) "admin"                             2) 1
```

## 5. Transcript shape per submission

Each submission renders top-to-bottom: echoed `redis> <command>` line → reply body (or `(empty reply)` when a successful result carries no text and no raw reply) → error line(s) for failures (styled as errors, never a dialog) → timing footer.

**Footer nuance (verified):** the footer appears only when a duration was measured. Server-side failures render `failed after 12.3 ms`; successful commands render `12.3 ms`. *Local validation failures (empty input, parse error, invalid verb) are not timed and show no footer.* The transcript is capped at **1000 chunks** (`ConsoleSession.DEFAULT_TRANSCRIPT_CHUNK_LIMIT`, oldest evicted; override via `transcript_limit`).

## 6. History semantics ([`history.py`](history.py))

- File: `~/.redis_explorer/command_history.json` (`default_history_path()`), layout `{"version": 1, "commands": [...]}`, oldest first.
- Cap **200** entries (`DEFAULT_HISTORY_LIMIT`), oldest evicted; a command identical to the current newest entry is stored once; blank lines never stored.
- **"Attempted counts"**: every command that parses into a valid verb is appended exactly once per execution — server `-ERR` replies included. Blank lines, parse failures, and invalid verbs never reach history (verified live).
- Persistence: `append()` performs no I/O; autosave is debounced to a ~0.5 s daemon timer and writes are **atomic** (temp file + `os.replace`). A missing/corrupt/unreadable file starts the store empty rather than raising. `save()`/`close()` flush synchronously; app shutdown flushes via `ConsoleSetup.close()`.

## 7. Safe example invocations (outputs verified at HEAD)

Use a disposable dev Redis and namespaced demo keys:

| Command | Rendered reply |
|---|---|
| `PING` | `PONG` |
| `SET demo:greeting "hello world"` | `OK` (quoting: one argument) |
| `GET demo:greeting` | `hello world` |
| `GET demo:missing` | `(nil)` |
| `HGETALL demo:user:1` | numbered field/value lines (§4) |
| `LRANGE demo:list 0 -1` | numbered, nested arrays indented (§4) |
| `DBSIZE` | bare integer |

## 8. Error cases — always a red error line in-transcript, never a raise or dialog

| Case | Exact message (verbatim) | Footer |
|---|---|---|
| blank input | `Empty command — type a Redis command (e.g. PING) and press Enter.` | none |
| unbalanced quote | `Could not parse command: No closing quotation.` | none |
| bad verb (`123bad x`) | `Invalid command name '123bad': must start with a letter and contain only letters, digits, '_', '.', '-' or '|'.` | none |
| not connected | `Not connected to Redis. Open a connection first, then retry.` | `failed after … ms` |
| server `-ERR` reply | raw server message shown verbatim (redis-py `ResponseError.str()`), e.g. `ERR wrong number of arguments for 'get' command` | `failed after … ms` |
| local/transport exception | `<ExceptionClassName>: <message>` — class name distinguishes environment breakage from server complaints | `failed after … ms` |
| no executor wired (headless session) | `No backend wired: attach a CommandExecutor to run commands.` | n/a |

## 9. Degradation contract (revised, t_1ef3856b)

A disconnected client provider, an unwritable history file, an unknown Pygments style name, and foreign entries in the history file all **degrade gracefully**: the console keeps working; durability/recall/palette are lost, never the session. `CommandResult.failure` guarantees a non-empty user-facing error; renderers keep a single failure path (`SUCCESS` vs `ERROR` — `-MOVED`/`-ASK` redirects handled by redis-py count as success).

**Every degradation is logged** (card t_1ef3856b closed the silent-degradation gap). Loggers follow the repo convention `logging.getLogger(__name__)`: `src.command_runner.executor`, `.history`, `.integration`, `.ui.console`. Level policy:

| Level | When | Examples |
|---|---|---|
| `debug` | user-caused, high-frequency, already rendered verbatim in the transcript | empty line, shlex parse error, invalid verb, not-connected, server `-ERR` reply |
| `warning` | environment breakage the user cannot fix by typing differently | connection provider raising, transport exceptions, history append/autosave trouble, corrupt/unreadable history file, unknown Pygments style, executor raising, Tk pane destroyed mid-render |

Failure **episodes are deduplicated**: a wedged history store or broken disk logs one warning, not one per command/debounce cycle (the executor's append guard and `JsonFileHistoryStore._last_save_error` both reset on the next success). A missing history file on first run is the normal state and stays silent; only unreadable/corrupt files log. Tk paint/submit paths guard `TclError` so a torn-down tab never leaks an exception into the mainloop. Pinned by `src/tests/test_command_runner_error_handling.py` (caught / logged / handled / displayed matrix per condition).

## 10. Integration API appendix (developer-guide material)

```python
setup = build_command_console(
    get_client,                # () -> redis-like | None, consulted per command (reconnect-safe)
    history=…,                 # omitted ⇒ auto-build the default JSON store from history_path;
                               # explicit None ⇒ no history backend at all (kiosk/test mode)
    history_path=…,            # override ~/.redis_explorer/command_history.json
    history_limit=200,
    completion_provider=…,     # optional CompletionProvider (in-memory, never blocks UI thread)
    parent=tk_frame,           # omit for the headless ConsoleSession (tests/automation)
    dark=False, style_name=None,   # palette: built-in or named Pygments style, falls back on unknown
    **widget_kwargs,           # e.g. height=20, transcript_limit=…
)  # → ConsoleSetup(console, runner, history_store, tag_styles)
```

`ConsoleSetup`: `is_available()` (connection pill), `submit(text)` (programmatic Enter → `CommandResult`), `close()` (**never raises**; returns `None` on success or an actionable error string the shell logs/toasts). Re-wiring is hot: `attach_executor` / `attach_history_store` / `attach_completion_provider` are re-callable at runtime — reconnects need no console rebuild.

## 11. Screenshot scenarios (captured, on `main`)

The three scenarios below were captured from a display session and landed at `docs/assets/command-runner/`; they are embedded in `docs/user_guide.md` §Command Runner:

1. **[`first-commands.png`](../../docs/assets/command-runner/first-commands.png)** — the core loop: connected console with `PING` → `PONG`, `SET demo:greeting "hello world"` → `OK`, `GET demo:missing` → `(nil)`; shows prompt, highlighted input, echoed lines, timing footers in one frame.
2. **[`completion-and-arrays.png`](../../docs/assets/command-runner/completion-and-arrays.png)** — Tab-completion popup open on a partially typed verb plus a rendered numbered `HGETALL` block with a nested array; shows completion UX and redis-cli-style reply formatting together.
3. **[`error-handling.png`](../../docs/assets/command-runner/error-handling.png)** — failures stay friendly: a disconnected-console error (red line + `failed after … ms`) and a server arity error, both in-transcript with no dialog or crash.

Re-capture recipe: run §7 against a dev Redis in the Tk widget from a display-enabled session; CI is headless (Tk widget tests self-skip there).

## 12. Caveats for the docs lane

- **No CLI exists** (§1); if a reader asks for argv/options, point them at §10 instead.
- **History backend selection (revised, t_b92392e3):** an `_UNSET` sentinel distinguishes "caller did not choose" from an explicit `history=None`. Omitting `history` auto-builds the default JSON store; passing `history=None` explicitly runs with **no history backend** (recall no-ops, `close()` is a silent success). The earlier "None ⇒ auto-store" semantics are gone; pinned by `TestHistoryBackendSelection`.
