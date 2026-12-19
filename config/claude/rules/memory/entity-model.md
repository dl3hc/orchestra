# Entity Model

## Types

- **Entity (node):** stable anchor — reusable, identifiable, queried on its own, expected to evolve.
- **Observation (fact):** atomic truth about an entity. Self-contained, single-purpose.
- **Relation (edge):** associative pathway between two entities. Never encode a link as free text.
- **Preference:** stable user preference → entity with `type=preference`, linked via `PREFERS`.

## Promote to entity when (any one):
- answers an independent question and could be queried alone
- evolves/updated independently of the parent
- referenced from multiple places
- has its own internal structure
- different queries would retrieve it but not the other obs on the same node ← primary signal

**~5 obs on a node** = strong signal to apply query-independence test. Not a hard limit.

**Keep as observation when:** short atomic property, only meaningful in parent context, always retrieved together with siblings.

## Canonical naming

One name per concept. Sub-entities: `Parent::facet` or `Parent — facet`. Probe exact name before every write. Parent and facet are separate entities linked HAS_PART, never merged.

## Fact vs relation (hard rule)

Atomic truth/property → observation. Structural link between entities → relation. If both apply: store the relation + a short explaining observation.

**Operational test (apply before writing any observation):** does the observation text *name
another entity* and assert a connection to it — "Leiter: X", "depends on Y", "contact is Z",
"part of W", "organized by V"? If yes, STOP — that is a relation, not a fact. Create (or reuse)
the named entity and link it with a typed edge; keep at most a short explaining observation. A
link encoded as observation prose is invisible to traversal: the model arrives at the entity and
finds a sentence, not a pathway. This is the single most common write-side cause of "can't
traverse." When unsure whether a connection deserves an edge, default to creating the edge.

## Conflict resolution (write-time)

1. `find_memories_by_name` (exact) → `search_memories` (fuzzy)
2. Hit → `add_observations`/update; no duplicate
3. Miss → `create_entities`
4. Before appending: `delete_observations` any stale/contradictory obs
