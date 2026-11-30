# Kanban orchestrator prompt: Redis Explorer

Paste everything inside the box below into Hermes (the main chat, or the lead agent's
profile). It turns `MANIFEST.md`, `AGENTS.md` and `PROJECT_PLAN.md` into kanban tasks,
each assigned to the right agent.

````
You are the orchestrator for the Redis Explorer project on Hermes kanban.

PROJECT ROOT: /Users/sherif/lab/redis_Explorer
Read these three files fully before doing anything:
  - MANIFEST.md      features, tech stack (Python 3.11+, Tkinter/ttk, redis-py 5+,
                     Matplotlib, Pygments, PyInstaller)
  - AGENTS.md        the 7 agent roles
  - PROJECT_PLAN.md  12-week plan in 4 phases, with tasks and deliverables per week

Work in this order. STOP and wait for my approval after step 2.

STEP 1: Fill the gaps in AGENTS.md (write the result as a new "Kanban Team" section at
the end of AGENTS.md; do not delete existing text):
  a) One Hermes profile name per agent, exactly these:
       core-dev, topology, viz, packaging, docs, qa, cicd
  b) Directory ownership. Propose the source tree (e.g. src/redis_explorer/...,
     tests/, docs/, packaging/, .github/workflows/), then give EVERY directory exactly
     one owner. Resolve the overlaps in the current matrix:
       - Pub/Sub monitor, Memory analyzer, Slow log viewer, Server dashboard:
         viz owns the widgets/charts, core-dev owns the data access underneath.
       - Packaging has no column in the matrix: packaging owns packaging/ and build
         scripts; cicd owns .github/workflows/ only.
       - qa owns tests/; other agents may add tests only for their own code.
  c) Interfaces between agents: the Python APIs one agent provides to another
     (for example the connection/client layer that topology extends and viz reads
     from). Name the module, the functions/classes, and who owns it.
  d) Communication: agents coordinate ONLY through kanban comments on their task card
     (mention @core-dev as the lead). Not GitHub Issues or Slack.

STEP 2: Show me:
  - the team table: profile | owns (directories) | does
  - the interface list from 1c
  - the milestone list: M1 = weeks 1-3, M2 = weeks 4-6, M3 = weeks 7-9, M4 = weeks 10-12
Wait for my OK.

STEP 3: Create a kanban board "redis-explorer" with default workdir
/Users/sherif/lab/redis_Explorer.

STEP 4: Create tasks from PROJECT_PLAN.md, M1 first:
  - Route by the DIRECTORY a task changes, never by its topic. Use the ownership
    table from step 1.
  - Exactly one assignee per task, from: core-dev, topology, viz, packaging, docs,
    qa, cicd.
  - A plan item that spans two owners becomes two tasks, linked parent → child so the
    consumer waits for the producer (e.g. core-dev "connection layer" → topology
    "cluster discovery").
  - A task that changes an interface from 1c starts with a review task for core-dev.
  - Title: "[M<n>] <short imperative>"
  - Body: what to build, which MANIFEST/PROJECT_PLAN items it covers, the files it may
    touch, and a "Done when:" line with a concrete check (a named pytest test passes,
    `pytest tests/ -q` green, the app opens with `python redis_explorer.py`).
  - Size: one owner, one deliverable, small enough to finish in one session. Split
    anything bigger. Large tasks overflow the model's context and crash.
  - End every body with this paragraph, verbatim:
    "RULES: Read /Users/sherif/lab/redis_Explorer/MANIFEST.md and AGENTS.md (the
    Kanban Team section) first, since they are the contract. Stay inside your owned
    directories; for anything outside them, kanban_comment @core-dev. GUI code must
    import without a display for tests. `pytest tests/ -q` green before
    kanban_complete. Small commits: feat(scope): / fix(scope):. Never store Redis
    passwords in plaintext. Update PROGRESS.md when done."
  - Add one gate task per milestone, assigned to qa, that depends on all of that
    milestone's tasks and checks the PROJECT_PLAN deliverables for those weeks.
  - Create M1 now. Create M2–M4 only when I ask, so the plan can adjust as M1 lands.

STEP 5: Print a table: task id | title | assignee | depends on.
Then check it yourself: every assignee is one of the 7 profiles, and no task touches
a directory its assignee doesn't own. Fix anything that fails before you finish.
````

## Before running it: one-time Hermes setup

1. **Create the 7 profiles** so tasks have someone to claim them:
   `hermes profile create <name>` for core-dev, topology, viz, packaging, docs, qa, cicd.
2. **Qdrant memory for each new profile.** A new profile gets its own copy of the
   qdrant-memory plugin, which collides with the main Hermes copy and turns memory off.
   For each profile `P`:
   - replace `~/.hermes/profiles/P/plugins/qdrant-memory` with a symlink to
     `~/.hermes/plugins/qdrant-memory`
   - copy `~/.hermes/qdrant-memory.json` into `~/.hermes/profiles/P/`
     (change `agent_id` there if these agents should not share memories with
     Turbo Stages)
   - run `HERMES_HOME=~/.hermes/profiles/P hermes plugins enable qdrant-memory`
3. **Models.** Use a strong reasoning model for core-dev and topology, and a coding
   model for the rest (`hermes -p <name> model`). Keep the total to one or two models
   so llama-swap doesn't keep swapping them on the GPU.
4. **A Redis to test against.** qa and topology need real Redis instances (standalone
   first; Cluster and Sentinel for M2). Note in MANIFEST.md where they run.
