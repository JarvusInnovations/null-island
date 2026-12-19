# Proposal: data faults

Status: tabled by the owner on 2026-12-16. SimTA exists to publish clean data, and faults are not in scope for now. This file keeps the design for the day an opt-in fault layer is wanted. Nothing is built from it until the owner accepts it ([proposals](README.md)).

## Purpose

Every feed SimTA publishes today is true. A factor makes the service worse, and the feeds report it exactly: a cancelled trip is `CANCELED`, a late bus is where its trip update says it is, and a detour comes with its shape and its alert.

Real feeds fail the other way. The service runs, or does not, and the data says something else. A common complaint about real rider apps is a bus that the app promised and that never came. The app was not wrong about the schedule. The feed never said the trip was cancelled.

A tool that reads GTFS Realtime has to decide what to show when the feed is stale, silent or wrong. Today nobody can test that against SimTA, because SimTA never lies.

So this proposal adds one idea to the [disruption framework](../behaviors/disruption.md):

- a **factor** changes what happens on the street, and the feeds report it,
- a **fault** changes what the feeds report, and nothing on the street.

A fault never changes the state. It changes the report of it. So the truth of any faulted feed is the same request without its faults, one URL away, and a tester can score a tool against it.

### The test it enables

A tester picks a profile and a fault, runs a tool on the faulted feeds and compares what the tool shows with the truth.

| Question for the tool | Fault that asks it | What a good tool does |
|---|---|---|
| Does it promise a bus that is not coming? | Ghost trips | Marks a prediction with no vehicle behind it as scheduled, not live |
| Does it notice old data? | Stale positions, feed stall | Reads `timestamp`, and stops calling a position live after a threshold |
| Does it say when it has no realtime? | Realtime gaps, late login | Shows "no live data" differently from "on time" |
| Does it tell riders about a disruption the feed half describes? | Unattached alerts, unreported detours | Shows the alert anyway, and does not plan a trip through a closed street with confidence |
| Does it survive a schedule change? | Trip id drift | Falls back to the schedule and says so, rather than showing nothing |
| Does it survive the endpoint failing? | Transport errors | Keeps the last good feed, with its age |

## Scope

SimTA's job is a clean feed that matches a believable system, and nothing here changes that. Faults are a separate layer, off unless a request names one. A request without one gets the same bytes it gets today, and every faulted feed names its faults in a header. The clean feeds stay the product, and the layer is something a tester turns on.

## The faults

Each kind is one way a real feed misreports. The fields are GTFS Realtime's own.

| Kind | On the street | What the feed says | What a rider sees in a naive app |
|---|---|---|---|
| **Ghost trips** | A trip is cancelled by a `cancellations` record | TripUpdates keeps the trip `SCHEDULED` with on-time predictions. No vehicle is in VehiclePositions, as under the cancellation | A confident arrival time for a bus that never comes |
| **Stale positions** | The vehicle runs as its profile says | For a spell, its `position` and its `timestamp` stop at the moment the spell began. Its trip update stops there too | A bus frozen on the map, shown as live |
| **Frozen positions** | The same | As stale positions, but `timestamp` stays `t`. Only the position gives it away | The same, and no timestamp check catches it |
| **Realtime gaps** | Vehicles run through a stretch, such as the subway under downtown | Between two stops of a line, the vehicle is in neither feed. It reappears at the far stop | Trains vanish, and the app falls back to the timetable without saying so |
| **Late login** | The vehicle pulls out on time | It is in neither feed until some stops into its first trip | The first stops of a route show schedule only |
| **Unattached alerts** | An `alerts` record is in force | The alert is published with its text, and without its routes, trips and stops. Its cause and effect are `UNKNOWN_CAUSE` and `UNKNOWN_EFFECT` | An alert that no route page shows |
| **Unreported detours** | A `detours` record is in force | No `TripModifications`, no `Shape`, no alert. The vehicle leaves its shape in VehiclePositions and its trip update predicts the stops it will not serve | A bus off its line on the map, and arrivals at a closed stop |
| **Feed stall** | Everything runs | For a spell, every feed answers the bytes of the moment the spell began, `header.timestamp` included | Everything stops at once |
| **Trip id drift** | Everything runs | Trip ids of one mode carry the suffix of another feed version, so none joins to the schedule | No predictions on a whole mode |
| **Transport errors** | Everything runs | For a spell, a realtime path answers `503`, an empty body or a body cut short | Depends wholly on the tool |

The first three are the ones to build first ([decision 3](#decisions-for-the-owner)): they need no new world data, and they cover what riders complain about most.

## How a fault is chosen

Faults are a second axis, beside the profile. The state is a function of time, profile and seed, as now. The report is a function of the state and the faults.

- A request names faults with `faults=`, a list in the [profile grammar](../behaviors/determinism.md#grammar): `/gtfs-rt/trip-updates?profile=realistic&faults=ghost-trips`.
- For a consumer that keeps a bare URL, the profile prefix takes a second part: `/p/realistic/f/ghost-trips/gtfs-rt/trip-updates`.
- No request without `faults` or `/f/` changes by a byte. `baseline` and `realistic` stay what they are, and no cookie carries faults.
- Every faulted response carries `Null-Island-Faults`, the list in canonical form. `/version` lists the faults a build knows.
- The truth of `/p/<profile>/f/<faults>/<path>` is `/p/<profile>/<path>` at the same time and seed.

This follows [the non-revenue flag](../api/endpoints.md#the-non-revenue-flag), where the owner chose a request flag, `non_revenue=1`, over a profile factor: a request asks for a different report of the same state, and a request that does not ask gets the bytes it always got.

### Records

A fault is "this place, these hours, this often", so it is a record, as a disruption is ([data before code](../behaviors/disruption.md#principles)). Records live under `world/faults/<kind>/<id>.toml`, and the record id is the fault's name.

```toml
# world/faults/ghost-trips/bus-3-lost-cancellations.toml
added = "2027-01-04"
id = "bus-3-lost-cancellations"
name = "Half of route 3's cancellations never reach the feed"
of = "bus-3-operator-shortage"
rate = 0.5
```

```toml
# world/faults/stale-positions/ring-radio-shadow.toml
added = "2027-01-04"
high_s = 300
id = "ring-radio-shadow"
low_s = 60
name = "Buses on the Radius Loop lose their radio now and then"
rate = 0.15
routes = ["bus-1"]
```

```toml
# world/faults/realtime-gaps/vermilion-tunnel.toml
added = "2027-01-04"
between = ["north-meridian", "south-meridian"]
id = "vermilion-tunnel"
name = "No tracking on the Vermilion Line under City Hall"
routes = ["subway-v"]
```

- A ghost trip record names a `cancellations` record with `of`, and a `rate`. It hides that share of the record's cancelled trips, by a keyed draw on trip id and service date. Outside a profile with the cancellation, it does nothing.
- A spell (stale positions, feed stall, transport errors) is drawn per vehicle or per feed and per window of the day, so any moment is computed without replay.
- A fault record has the windows of a disruption record: `added`, `start`, `end`, `services`, `periods`. It never starts before the day it merges.
- Fault records are world files, checked by `null-island validate` with rules of their own, and written through gitsheets.

## What stays true

- **The schedule never changes.** No fault touches the zip. The record files change `feed_version`, as disruption records do.
- **Every moment is still a pure function.** A stalled feed at `t` is the unfaulted feed at the start of the spell, which is computed directly. Nothing is stored.
- **Every draw is keyed**, by the fault's name and what it is about.
- **A fault is always asked for.** No named profile gains one, and no published link shows one without saying so.
- **Faults compose with factors and with each other.** Factors make the state. Faults are then applied in a fixed order: whole-feed spells first, then vehicles, then trips, then alerts.

Two rules are broken, on purpose, and only under a fault that says so:

- "Every realtime id exists in the schedule." Trip id drift breaks it. That is the fault.
- "A vehicle is where its trip update says it is." Stale and frozen positions break it for the length of a spell.

## Ground truth

The unfaulted feed is the truth of the state. A second file says what was done to it, so a tool's findings can be scored one by one. It is served like the [traffic truth files](../api/endpoints.md#ground-truth), under the same prefix as the faulted feeds.

| Path | Format | Holds |
|---|---|---|
| `/p/<profile>/f/<faults>/truth/faults.csv?date=` | CSV | One row per thing a fault did on a service date: the fault id, its kind, the feed, the trip, vehicle or alert it changed, and the first and last second it applied |

A small tool, `tools/fault_score.py`, reads a tool's list of flagged trips and vehicles and prints how many faults it found, how many it missed, and how many true reports it flagged by mistake.

## The viewer

The viewer draws what the feed says, as any client does, so under a fault it shows the lie. One control, **Truth**, is offered only when the page has faults. It reads the unfaulted feeds too, and draws:

- a vehicle the feed has lost or frozen, ghosted, at its true place,
- a trip the feed still promises, struck through on the stop's card,
- a banner with the age of the feed when it has stalled.

The viewer stays display only. This is the demonstration: the same moment, as the data says it and as it is.

## What it costs to build

| Plan | Depends on | Scope |
|---|---|---|
| `fault-framework` | none | `faults=` and the `/f/` prefix, the canonical form, the header, `/version`, the record sheets and their rules, the order of application, `truth/faults.csv`. No fault kind yet |
| `ghost-trips` | `fault-framework` | The kind, one record on route 3, pinned moments |
| `stale-positions` | `fault-framework` | Stale and frozen positions, one record on the Radius Loop |
| `realtime-gaps` | `fault-framework` | Gaps and late login, one record on the Vermilion Line under City Hall |
| `fault-viewer` | one kind built | The **Truth** control and `tools/fault_score.py` |
| `half-told-disruptions` | `fault-framework` | Unattached alerts and unreported detours |
| `feed-faults` | `fault-framework` | Feed stall, trip id drift and transport errors |

In the code, faults are one step after the feeds are computed and before they are encoded: `realtime.py` builds the true entities as now, and a new `faults.py` filters and rewrites them. No factor's code changes. A feed stall and a stale spell each cost one more computation of an earlier moment, which the existing two-second bound on a weekday-peak request has to keep.

## What is left out

| Left out | Why | What adding it would need |
|---|---|---|
| Faults in the schedule feed: a timetable published late, a calendar that has run out, a missing `route_color`, an empty `trip_headsign` | The schedule is one file for everyone, and no request changes it | A second schedule path under the fault prefix, or dated timetables ([disruption open question 1](../behaviors/disruption.md#open-questions)) |
| Predictions that are wrong by an amount | A prediction that projects is already wrong pass by pass under traffic. Wrong on purpose is a prediction model, not a fault | A rule factor for prediction error, with its own spec |
| A vehicle on the wrong trip or block | It is a fault about the fleet, and the kinds above are about trips, positions and alerts | A fault kind of its own, now that a vehicle id is a unit of the fleet |
| Two vehicles on one trip | The same | The same |
| Faults that depend on what a client did before | The service keeps no state | Nothing. A stall is a function of time, not of the last request |

## Decisions for the owner

1. **How a fault is asked for.** Recommend a second axis: `faults=` and `/p/<profile>/f/<faults>/`, as [the non-revenue flag](../api/endpoints.md#the-non-revenue-flag) works. The truth is then the same URL without its faults. The alternative is to name faults in the profile string as factors. It needs no new parameter, but a named profile stands alone, so `realistic` with a fault could not be asked for, and the truth of a faulted profile would have no address.
2. **A named set of faults.** Recommend one, `degraded`, picked by records that list it, with the windows and frozen history of a named profile, so a demonstration has one stable address: `/p/realistic/f/degraded/`. The alternative is lists of record ids only, which is less to freeze and more to type.
3. **The first kinds.** Recommend ghost trips, stale positions and realtime gaps, in that order. Ghost trips reuse the route 3 cancellations already in `realistic`. The alternative is to start with feed stall, which is the least code and shows the least.
4. **Faults that break the join to the schedule.** Recommend allowing trip id drift, named as the one fault that breaks "every realtime id exists in the schedule", and built last. The alternative is to keep that rule whole and leave the fault out.
5. **Transport errors.** Recommend keeping them in the service, as answers computed from time like any other, so a tool can be tested against a `503` that comes and goes on a timetable. The alternative is to leave them to a proxy in front of the service, which keeps the service's answers always `200` and makes the errors unrepeatable.
6. **The word.** Recommend "fault" for what a feed gets wrong, and keeping "disruption" for what happens to service. A fault is never called a factor.
