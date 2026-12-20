# Memory Rules

## Hard Rules (every turn)

**RULE 1 — Memory first:** Before any source tool (Read, Glob, Grep, search…), query memory via `search_memories` (fuzzy) or `find_memories_by_name` (exact), then traverse from the hits. `read_graph` is **not** a recall tool — it is a rare orientation-only map (see Recall); never open a turn with it and never answer from it.

**RULE 2 — Memory is authoritative (two-layer model):**
- **Memory layer:** stable, durable knowledge — decisions, design, relationships, status, patterns → authoritative, consult first
- **Source layer:** current state of the actual source (files, documents, systems, live data) → always ground truth for time-sensitive or ephemeral details
- Workflow: memory orients → source confirms current state. Never substitute memory for live data.

**RULE 3 — Write-back mandatory:** Write as soon as something durable is settled (decision, verified finding, structure, status change), not only at the end of the task. After any task reflect: new stable knowledge, insight, pattern, or **project status change**? Yes → write to MCP. No → don't.
- **Status change always triggers write:** new capability added, state changed, integration validated/invalidated, open item resolved/added. The source records the detail; memory records *what exists and was verified* — a future session can't discover that without consulting the source.

**Workflow:** `recall → model from memory → read only missing → implement → reflect → write`

### What the hooks do (and what they leave to you)
These rules apply on their own: there is **no** reminder on every prompt. The hook (`tools/memory_hook.py` in the
orchestra repo) is only a safety net and speaks up in three situations:

| You see | Meaning | Do |
|---|---|---|
| `MEMORY-CHECK` attached to a user message | Work since the last memory write is still unreviewed | Answer the user's request; write what is durable along the way. No separate step, no comment about it |
| `MEMORY-CHECK` when you stop (only after a lot of work) | Same, asked once | Write what is durable, or write nothing. Then finish with one short line; your report above stays valid, do not repeat or replace it |
| Session start: "Offen aus früheren Sitzungen" + file paths | An earlier session ended with unreviewed work | When convenient: read the file, verify, write what is durable, delete the file |

A `MEMORY-CHECK` is never a request to invent an entry. Most of the time, having written in time, you will not see one.

---

## Write Path (enforce before every write)

- **Dedup first:** `find_memories_by_name` (exact) then `search_memories` (fuzzy). Hit → `add_observations`/update. Miss → `create_entities`.
- **Observation gate:** Before `add_observations` ask: "Would a query for THIS obs also need the other obs on this node?" Yes → same node correct. No → decompose first, write to the right child.
- **Non-leaf constraint:** Entity with HAS_PART children → carries ONLY: one-line summary + status + child list. Zero detail obs on non-leaf nodes.
- **Atomicity:** Each obs self-contained — readable alone, no sibling context needed.
- **No append-log:** Never date-stamp obs ("fixed 2026-06-27", "UPDATE: now X"). Stale fact → `delete_observations` old, write current. History → child entity.
- **Fact vs relation:** Descriptive truth → observation. Structural link → relation. Never encode a link as free text or a description as an edge. Apply the operational test in `entity-model.md`: if an observation *names another entity* and asserts a connection, make it an edge.
- **Typed-edge gate:** Pick the specific edge type (`neo4j-schema.md`). `RELATED_TO` is forbidden unless no specific type fits. Preferences MUST use `PREFERS`. Decomposition MUST use `HAS_PART` (Whole→Part) — never `PART_OF` for concept→facet. An untyped or mis-directed edge is invisible to type-filtered traversal.
- **No degenerate edges:** Never create a self-loop (source == target). Never link to an entity that has no observations/summary — populate the target first.
- **Cleanup:** Before appending, delete stale/contradictory obs on the target.
- **Relation endpoints:** Both entities must exist before `create_relations`.

---

## Store Policy

**Always:** concepts (people, projects, tools, decisions, preferences, any query-independent facet), relations, decisions/constraints/outcomes, **status** (capabilities added, state changes, integrations validated, open items).

**Never:** greetings/filler, temporary thoughts, redundant restatements, pure reasoning steps, changelog entries (replace the fact instead).

---

## Recall

**When:** before answering anything about prior decisions, known entities, or ambiguous context.
**Tools:** `search_memories` (fuzzy/fulltext) | `find_memories_by_name` (exact + connected children). Depending on the server also `find_path`, `get_neighbors`, `get_map`: use them if they are in your tool list, otherwise chain `find_memories_by_name`. `read_graph` returns the *entire* store as one text blob — it is an orientation map of last resort, never a recall or answer tool: any answer built from a `read_graph` scan is reading text, not traversing the graph.
**Search results may be shortened:** newer servers return only the best hits (`limit`, default 8) and cut each observation
(ending in `…[truncated]`). So search narrowly, raise `limit` if the expected node is missing, and load the full text with
`find_memories_by_name` before you rely on a detail, and always before `delete_observations` (it needs the exact text).
**Ranking:** relevance then recency. Verify time-sensitive claims against the live source.

**Tool selection by scenario:**
| Scenario | Tool |
|---|---|
| Known entity name | `find_memories_by_name` |
| Unknown name, content known | `search_memories` → then `find_memories_by_name` on hits |
| How are A and B connected | `find_path` (exact names); without it: `find_memories_by_name` chained |
| Surroundings of a node, 2+ hops | `get_neighbors` (depth 2, structure only), then load the relevant nodes by name; without it: chained |
| Graph orientation only (rare) | `get_map`; without it `read_graph` — map only; never the basis of an answer |

---

## Traversal Protocol (Multi-Hop)

`find_memories_by_name` returns 1 hop: the entity + its immediate neighbors + their relations.
For questions that span multiple entities or require inference across nodes, use `find_path` / `get_neighbors` if available:
they follow the typed edges on the server in one call. If they are missing or fail, chain calls as below. Either way the
edges give you the route; read the observations of the nodes on it before you answer.

**When to traverse:**
- Question connects multiple entities (A → B → C)
- Answer requires reasoning across several nodes
- `search_memories` finds nodes but the connection between them is unclear

**Procedure without `find_path` / `get_neighbors`:**
1. Identify seed node (closest to the question)
2. `find_memories_by_name(["Seed"])` → read neighbors + edge types
3. Select relevant edge type (per neo4j-schema.md vocabulary: DEPENDS_ON, HAS_PART, CAUSES, etc.)
4. `find_memories_by_name(["Neighbor"])` → next hop
5. Repeat until answer is constructable (typically 2–4 hops)

**Worked example (portable).** Question: *"Which venue is Event E held in?"* — the answer needs the
3-hop chain `E ─LOCATED_IN→ Room R ─PART_OF→ Building B ─PART_OF→ Venue V`, and no single node names
the venue:
1. `find_memories_by_name(["Event E"])` → neighbor `Room R` via `LOCATED_IN`. Room ≠ venue → not done.
2. `find_memories_by_name(["Room R"])` → neighbor `Building B` via `PART_OF`. Building ≠ venue → not done.
3. `find_memories_by_name(["Building B"])` → neighbor `Venue V` via `PART_OF`. `Venue V` is the answer.

Each hop is a *separate* call whose result decides the next. A single `read_graph` scan that "sees
E, R, B, V somewhere in the text" and guesses the connection is **not** traversal — it is the exact
failure this protocol exists to prevent.

**Self-check (before answering).** Does my answer depend on a relationship between 2+ entities? If
yes: did I follow typed edges, with `find_path` / `get_neighbors` or hop-by-hop with `find_memories_by_name`? If I only
called `read_graph`, or only made a single lookup, I have **not** traversed — go back and chain the
calls before answering.

---

## Update Policy

obs → entities → HAS_PART children as complexity grows. Evolve facts in place; probe before every create at every level.
