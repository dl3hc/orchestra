# Neo4j Schema

## Node Types

- **MemEntity** — any persistent concept. `name`, `type` (free-form; categories actually in
  active use: `project`, `concept`, `person`, `preference` — reuse the closest existing
  category before inventing a new one, per entity-model.md's dedup-first rule), `description`.
  Non-leaf: summary obs only.

  A generic POLE(+O)-style enum (PERSON|OBJECT|LOCATION|EVENT|ORGANIZATION) was documented
  here previously and removed 2026-09-24: it was never actually applied (real `type` values
  are the ones above), and POLE is a schema borrowed from person/place/event-centric domains
  (investigative/OSINT, conversational-assistant "who/where/when" extraction) that doesn't fit
  a project/decision/preference memory — forcing entities into it would just relabel most
  nodes as OBJECT and lose the distinctions that actually matter here.
  `MemSession`/`MemMessage`/`HAS_MESSAGE` (a raw conversation/message-log layer) were also
  removed the same day: defined here but never written by any tool call, confirmed dormant by
  a check of the live graph (no MemSession nodes), and
  conceptually at odds with this system's own no-append-log principle (memory.md) — a session
  transcript layer is a different kind of memory than the curated, durable facts this store is
  for.

## Relation Vocabulary (UPPERCASE_UNDERSCORE only — add here before using)

| Type | Direction | Use |
|---|---|---|
| `HAS_PART` | Whole → Part | **CANONICAL decomposition edge.** Parent = source, child = target. The ONLY edge for concept→facet / index→detail. |
| `PART_OF` | Part → Whole | membership/containment where the part is the natural anchor (e.g. dept → company, room → building). NOT for concept decomposition — that is always `HAS_PART`. |
| `RELATED_TO` | Entity → Entity | generic — **LAST RESORT.** Forbidden if any specific type below fits. A `RELATED_TO` edge is a typing failure to be fixed, not a default. |
| `DEPENDS_ON` | Entity → Entity | dependency |
| `CAUSES` | Cause → Effect | causal |
| `PRECEDES` | Earlier → Later | temporal/sequential |
| `OWNS` | Entity → Entity | ownership |
| `USES` | Entity → Entity/Tool | usage |
| `CONNECTS_TO` | System → System | integration |
| `WORKS_ON` | Person → Project | contribution |
| `LEADS` | Person → Org/Project | leadership / management of a team, division, or project |
| `PREFERS` | Person → preference | stable preference. **MANDATORY** for every `type=preference` node — never link a preference with `RELATED_TO`. |
| `LOCATED_IN` | Entity → Location | placement |

`HAS_FACT`/`HAS_PREFERENCE`/`HAS_MESSAGE`/`MENTIONS` were removed 2026-09-24: each pointed at a
node type (`MemFact`, `MemPreference`, `MemSession`, `MemMessage`) that was either never defined
anywhere in this document or is itself removed above — undefined-target edges are exactly the
kind of thing this table exists to prevent. The actual, working pattern for a preference is
`Person -[:PREFERS]-> Entity{type=preference}`, already covered by the `PREFERS` row.

## Typing discipline (enforced at write time)

Edges are the *only* thing the model can traverse. An untyped or mis-directed edge is invisible
to traversal even though it shows up in a text dump. Therefore:

1. **No `RELATED_TO` by default.** Pick the specific type. If none fits, the relationship is
   probably either (a) a decomposition (`HAS_PART`), (b) a preference (`PREFERS`), or (c) actually
   a property that belongs in an observation, not an edge. Only after ruling those out may
   `RELATED_TO` stand — and then add it here as a candidate for a new specific type.
2. **One direction per type.** `HAS_PART` is always Whole→Part. Do not also emit `PART_OF` for the
   same decomposition — pick `HAS_PART` and rely on traversal for the reverse. Mixed-direction
   decomposition makes edge direction meaningless and breaks every traversal that filters by type.
3. **No degenerate edges.** Never create a self-loop (source == target). Never create an edge to an
   entity that carries no observations and no summary — create/populate the target first. Both
   are hard-rejected server-side as of the mcp-neo4j-memory Fork (dl3hc) — this is no longer only
   a prose rule the calling model has to remember.
4. **Every `type=preference` node is reached by `PREFERS`** from its owner. No exceptions.
