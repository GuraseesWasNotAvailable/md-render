# Table examples

## Small table

| Size | Price |
|------|------:|
| Small | 3.50 |
| Large | 5.25 |

## Aligned columns

| Left | Center | Right |
|:-----|:------:|------:|
| a | b | c |
| longer left | mid | 1234 |

## Pipes in cells

| Pattern | Meaning |
|---------|---------|
| `a|b` | either a or b |
| x \| y | an escaped pipe |

## Wide table

| Component | Current version | Target version | Migration notes | Owner team | Status |
|-----------|-----------------|----------------|-----------------|------------|--------|
| Editor core | 2.3.1 | 2.4.0 | Rebuild the undo stack before the freeze so large notes stay responsive | Desktop | In progress |
| Search index | 1.8.0 | 2.0.0 | Reindex on first launch and show progress in the status bar | Platform | Planned |
| Sync client | 0.9.4 | 1.0.0 | Needs the new server, so it ships behind a flag until the upgrade lands | Sync | Blocked |

Text after the wide table.

## Header only

| Region | Primary contact | Backup contact | Escalation path | Review cadence | Notes |
|--------|-----------------|----------------|-----------------|----------------|-------|

Text after the header only table.
