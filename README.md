# Null Island

Null Island is a small made-up island city with its city hall at latitude 0, longitude 0. Its transit agency, **SimTA** (the Sim Transit Authority), runs a subway, a rail network and buses, and will publish real GTFS Schedule and GTFS Realtime feeds.

It exists so transit data tools can be built, tested and demonstrated against a system a person can fully understand: small enough to hold in your head, big enough to be a real feed.

![Sketch map of Null Island: a round main island with a downtown grid, two subway lines crossing at City Hall, two rail lines, eight bus routes, and Epsilon Isle to the southwest](docs/images/sketch-map.png)

## Status

Just started. Nothing is published yet: no feed, no service, no map viewer. The seed world is in [`world/`](world/) and the design is written down as [specs](specs/NO-SUCH-FILE.md), with the work ahead in [plans](plans/README.md). Station, line and place names are provisional.

## The seed network

| Mode | Lines or routes | Stations or stops |
|---|---|---|
| Subway | 2 (Vermilion, Cerulean), crossing at City Hall | 14 stations |
| Rail | 2 (Headway Line, Epsilon Line) from a shared downtown terminal; the Epsilon Line crosses a 1 km bridge to Epsilon Isle | 9 stations |
| Bus | 8, including a ring route, shore routes, a downtown circulator and a shuttle on Epsilon Isle | 99 stops |

About 90 route km. Local time is UTC.

## Principles

- **One world for everyone.** The island is a static map, designed and extended by pull request.
- **One source of truth.** The base map and the transit system are defined as data in this repo. Feeds and maps are generated from it, never edited by hand.
- **Deterministic.** The state of the system at any moment is a function of time, scenario and seed, so any moment can be reproduced.
- **Perfect first.** The system starts out running exactly on schedule. Disruptions are layered on as named, seeded scenarios.
- **OpenStreetMap vocabulary.** Map features are tagged the way OSM tags them, so an OSM export is possible later. Nothing from here is ever uploaded to OpenStreetMap.
- **Display only.** The map shows the city. Nobody plays it.

The full statements are in [specs/principles.md](specs/principles.md).

## Editing the world

The world is in [`world/`](world/). The base map is [`world/map.geojson`](world/map.geojson) and the path of each line and route is [`world/alignments.geojson`](world/alignments.geojson). Everything else about the transit system is [gitsheets](https://github.com/JarvusInnovations/gitsheets) records, one small TOML file each, declared by the sheet configs in [`.gitsheets/`](.gitsheets/):

| What | Where |
|---|---|
| Stations, bus stops | `world/transit/stations/<id>.toml`, `world/transit/stops/bus-NNNN.toml` |
| Subway and rail lines, bus routes | `world/transit/lines/<id>.toml`, `world/transit/routes/bus-N.toml` |
| The stops of a line or route, in order | `world/transit/line-stations/<line>/<sequence>.toml`, `world/transit/route-stops/<route>/<sequence>.toml` |
| Service days, periods, mode speeds, headways | `world/service/services/`, `periods/`, `modes/`, `headways/<service>/<period>.toml` |

The layout is specified in [specs/world/format.md](specs/world/format.md). The commands below need Node.js for `npx`.

**Move a stop by hand.** Edit `lat` and `lon` in `world/transit/stops/bus-0042.toml`, then let gitsheets check it and put it in canonical form, and commit it as usual:

    npx -y gitsheets check stops world/transit/stops/bus-0042.toml --fix

**Change a headway through gitsheets.** This validates the record, writes it and commits it on your branch in one step. gitsheets writes the commit, not your files, so refresh them afterwards:

    npx -y gitsheets upsert headways '{"service":"weekday","period":"am-peak","bus":12}' --patch \
      --message "feat(world): run weekday peak buses every 12 minutes"
    git checkout HEAD -- world/

**Run the checks** before you push. The validator checks every rule in [specs/world/validation.md](specs/world/validation.md). It reads the working tree, so it sees uncommitted edits too. It prints one line per problem, with the rule code and the id or path, and exits 1 on any:

    python3 -m venv .venv
    .venv/bin/pip install -e '.[dev]'
    .venv/bin/null-island validate
    .venv/bin/pytest

CI runs these and the other checks in [specs/architecture.md](specs/architecture.md#continuous-integration) on every pull request ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)).

**Build the GTFS Schedule feed.** This checks the world first, then writes `dist/gtfs/schedule.zip`, the same bytes every time for the same world. `tools/gtfs-validator/run.sh` runs the pinned MobilityData validator on it (with Docker, or with the validator's jar and Java) and applies the gate: no errors except the one notice accepted by name in [`tools/gtfs-validator/allowed-notices.txt`](tools/gtfs-validator/allowed-notices.txt), because the island is at 0, 0 on purpose. The feed is generated output and is never committed. See [specs/feeds/gtfs-schedule.md](specs/feeds/gtfs-schedule.md).

    .venv/bin/null-island gtfs
    tools/gtfs-validator/run.sh

If you moved something on the map, redraw the images and commit them. That needs the `render` extra: `.venv/bin/pip install -e '.[render]'`, then `.venv/bin/python tools/sketch/render.py`. See [tools/sketch](tools/sketch/README.md).

## How this repo works

This project is spec-driven. `specs/` says what should be true, and `plans/` tracks work in flight. The `specops` skill in `.agents/skills/specops` carries the method.

## License

Apache License 2.0. See [LICENSE](LICENSE).

A project of [Jarvus Innovations](https://jarv.us).
