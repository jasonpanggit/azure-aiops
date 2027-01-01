# Data Agent grounding follow-ups (from Phase 03.8 plan 42)

Deferred review items. Detail is in `phases/03.8-native-fabric-iq-adoption/03.8-REVIEW.md`. Any change to the published
Data Agent needs the owner's approval by name.

- IN-11: the relationships example has no subscription filter, although `/query` sends `AUTHORIZED_SCOPE`. The
  rubber-duck review asked for this before merge; it needs a new publish.
- IN-17: the exposure and path examples filter one placeholder subscription. If copied unchanged, the exposure query
  returns no rows, which could be reported as "no active exposure". Same: needs a new publish.
- IN-18: "current generation" is the newest reconciled one, not the application's activation pointer; they differ after
  a rollback. Resolve before relying on exposure answers in production.
- WR-13: publishing through the script can overwrite a portal edit to table or column descriptions. Save or discard
  portal drafts first.
