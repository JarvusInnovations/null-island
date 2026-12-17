---
status: done
depends: [viewer-landing-speed]
specs:
  - specs/screens/map-viewer.md
pr: 73
---

# Plan: the landing note names its start on a 12-hour clock

## Scope

The owner, 2026-12-17, about the landing note that read `Starting from 21:50 island time @ 60x`: "show the time there in 12hr am/pm".

Then, from a check of the live site the same day: the note took the clock's drawn time when it showed, not the moment the landing started, so on a slow first load it read `Starting from 22:44` and `Starting from 22:34` for a landing at about 22:28. It says "Starting from", so it names the landing's `from`.

In: the time in the landing note, which moment it names, and its browser tests.

Out: the clock, the status line, the time form, the address bar, **Copy link** and the feeds list, which keep 24-hour UTC. Island time stays UTC.

## Implements

- `specs/screens/map-viewer.md`:
  - [The landing note](../specs/screens/map-viewer.md#the-landing-note): the note names the moment the landing started from, its `from`, however far the clock has run when it shows; that time on a 12-hour clock, `9:50 pm`, written from the UTC hour and minute, never the visitor's locale.

## Approach

1. The spec: the note names the start, one sentence for the form, and the example words.
2. `viewer.js`: the note takes `LOADED_AT`, the landing's `from`, instead of the drawn time. `twelveHour(t)` writes the hour with no leading zero, the minutes, a space and `am` or `pm`, from `getUTCHours` and `getUTCMinutes`. The note's text is its only use; its accessible text is the same text, since the `role="status"` region reads its words.
3. Browser tests: the existing note test matches the new form and still checks the time against the clock. A new test opens four landings at fixed real times, the page's clock set before it loads and each feed read sent on to the service at the same simulated moment: 00:05 (`12:05 am`), 12:05 (`12:05 pm`), 09:50 (`9:50 am`) and 22:15 (`10:15 pm`). Another holds the first positions read 15 real seconds on a landing at 21:50:10, so the clock first runs past 22:00, and the note still reads `9:50 pm`.

## Validation

- [x] The note reads `Starting from <h>:<mm> am|pm island time @ 60x`, with no leading zero on the hour, naming the minute of the landing's `from`.
- [x] Landings at 00:05, 12:05, 09:50 and 22:15 UTC read `12:05 am`, `12:05 pm`, `9:50 am` and `10:15 pm`, and the clock still reads 24-hour UTC.
- [x] A landing at 21:50:10 whose note shows after the clock has run past 22:00 reads `Starting from 9:50 pm island time @ 60x`.
- [x] The landing browser tests pass locally and in CI.
- [x] No pinned digest moved.

## Notes

- The form follows the owner's own lowercase `am/pm` and the page's habit of a space before a unit (`±5 s`, `±1 min`), with no periods.
- The tests move only the page's clock (Playwright's `clock.set_system_time`) and rewrite each feed read's `from` back to the service's real time, adding `at` set to the page's `from`, so the service answers exactly the moment the page asked for. The slow load holds the first positions read in the test's route, so the service answers it 15 real seconds late, a quarter of a simulated hour on, as a slow network would.

## Follow-ups

None.
