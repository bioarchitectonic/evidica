# Evidence Chain test vectors

Data for checking an implementation of the Evidence Chain hash rule. Evidica's
own check (`chain_errors` in `src/evidica/evidence_chain.py`) runs them in
`tests/test_chain_vectors.py`.

## The rule

```text
event_hash = SHA-256(previous_event_hash + event_json), in lowercase hex
```

- The two strings are joined, and the result is encoded as UTF-8 and hashed.
- `previous_event_hash` is the `event_hash` of the event before. For the first
  event it is the empty string.
- `event_json` is hashed as it is stored. Do not parse it and serialise it
  again, and do not normalise its text.

## The files

Each file is one JSON object:

- `description`: what the chain holds.
- `events`: the chain, in order. Each event has `previous_event_hash`,
  `event_json` and `event_hash`.
- `expected`: for a sound chain, `valid` is true, `event_count` is the number
  of events and `head_hash` is the last `event_hash`. For a changed chain,
  `valid` is false and `errors` lists the problems in order.

An error names the `index` of the event, counted from 0, and one of:

- `previous_hash_mismatch`: the event's `previous_event_hash` is not the
  `event_hash` of the event before it.
- `event_hash_mismatch`: the event's `event_hash` is not the recomputed hash.

After a problem the check goes on with the stored `event_hash` of that event,
so a single changed event is reported once.

| File | Chain | Expected |
| --- | --- | --- |
| `all-event-types.json` | 11 events with all eight event types, text outside ASCII (Korean, an emoji, a combining accent, a quotation mark, a backslash), an archived group and a removed piece of evidence | valid |
| `changed-event.json` | the same chain with one word changed in one event | one `event_hash_mismatch` |
| `removed-event.json` | the same chain with one event left out | both errors at the event that followed |

`export-1.2.2.zip` is not a vector. It is a whole export, the synthetic demo as
Evidica 1.2.2 wrote it on 2026-08-18, and it shipped as the demo until 1.2.5.
`tests/test_verify.py` checks that `evidica verify` still accepts it: its
events have no `event_json` and hold no passage.

## Where they come from

The events were written once, on 2026-12-27, by a development build of
Evidica 1.2.6 through `EvidenceChainStore`, the code that records events in the
application. Everything in them is made up. The id and the time of an event are
random when it is written, so these files are data: tests read them and do not
write them again. That build did not yet record the passage in an attachment
event, so the `evidence_added` events here hold no `quote_sha256`, `page` or
`document_sha256`. The hash rule does not depend on what an event holds.

For an implementation that writes events too: `event_json` is the event object
as JSON with sorted keys, no space after `,` and `:`, and characters outside
ASCII written as themselves. In Python that is
`json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":"))`.
`created_at` is a float, written the way Python writes one. Other languages
write some numbers differently, which is one more reason to hash `event_json`
as stored. The test checks that every `event_json` here has this form.
