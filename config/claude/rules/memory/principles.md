# Memory Principles (governing spec)

`memory.md`, `entity-model.md`, `neo4j-schema.md` implement these. Principle wins over rule on conflict.

1. **One question per node.** If a node answers multiple independent questions, split it.
2. **Decompose complexity.** Complex concept → index over HAS_PART children. Decompose until splitting no longer improves retrieval.
3. **Non-leaf = summary only.** Parents orient; children hold detail. Never add detail obs to a non-leaf.
4. **Canonical anchors.** One name per concept. Evolve facts in place; never duplicate entities.
5. **Associative network.** Edges are pathways — reach concepts through hierarchy, causality, time, ownership, dependency, similarity. Not just DB joins.
6. **Retrieval-first.** Before storing, ask: "How would someone naturally ask for this six months from now?" Optimize for future retrieval, not current insertion.
7. **Progressive refinement.** obs → entities → HAS_PART children as complexity grows. Graph becomes more detailed without reorganizing.
8. **Emergent structure.** No domain-specific rules. Same principles apply to code, people, conversations, anything.
