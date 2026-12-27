# Fernpad 2.4 release plan

Fernpad is a small offline notes app. This plan covers the **2.4 release**, the *beta* period
and the `stable` rollout. See the [design notes](https://example.com/fernpad/design) and the
changelog at <https://example.org/fernpad/changelog>. Plain addresses such as
https://example.net/fernpad/status work too.

## Goals

The release should feel faster and work better with screen readers. Nothing in it changes the
file format, so notes written by older versions open exactly as before and nobody has to
convert anything by hand.

### Performance

Cold start must stay under 400 ms on a three year old laptop. Search across ten thousand notes
must show its first results in under 50 ms.

### Accessibility

Every button gets a label, and the focus order follows the visual order.

## Schedule

| Week | Milestone | Owner |
|------|-----------|-------|
| 1 | Feature freeze | Desktop team |
| 2 | Beta build | Release team |
| 3 | Release candidate | QA team |
| 4 | General availability | Release team |

### Freeze dates

The branch is cut on the Monday of week 1. Only fixes land after the cut.

### Notes

Holidays move the schedule by one week at most.

## Risks

- The sync server upgrade may slip.
- Two translations are late.

### Notes

The sync upgrade is the risk to watch. If it slips, the beta ships without sync.

## Rollout

### Beta

The beta goes to ten percent of users through the update channel. Beta testers can switch
back to the stable channel at any time.

### General availability

Everyone gets the update after two quiet weeks in beta.
