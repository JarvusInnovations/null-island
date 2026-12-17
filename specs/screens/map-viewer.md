# Screen: map viewer

## Route

`/` on the service, and the same page under a profile prefix at `/p/<profile>/` ([endpoints](../api/endpoints.md#the-profile-prefix)). The page's own files, the pinned libraries and glyphs, and the provisional buildings are served under `/viewer/` only, without a prefix ([Assets](#assets)).

The page passes `at`, `speed`, `profile` and `seed` from its own query string to the realtime feeds, as described in [endpoints](../api/endpoints.md#time-parameters). When `speed` is given, the viewer adds `from`, set to the real time the page loaded. A page whose address names neither `at` nor `speed` plays at the landing speed, 60 times, and reads the feeds as if its address said `speed=60`: `speed=60&from=<the real time the page loaded>`, while its own address stays as it was loaded ([Landing](#landing)). It also sends `non_revenue=1` on the VehiclePositions reads, and on no other, unless the reader hides deadheads, which the page's URL keeps as `deadheads=0` ([the viewer](../behaviors/non-revenue.md#the-viewer)). It sends no other feed parameter. The page's own address and every link it shows never carry `non_revenue`, the feeds list's links included ([Feeds](#feeds)). The camera position is kept in the URL hash as `#zoom/lat/lon/bearing/pitch`.

The page also reads `resume`, a speed in the same form as `speed`, which the feeds never see. It names the speed that **Resume** plays at on a page that shows a fixed moment ([Time controls](#time-controls)). It counts only when `speed` is absent or `0`, and a value that is not a speed above 0 and at most 1000 is ignored. Without it, a fixed moment resumes at 1 time.

The profile ([choosing the profile](../api/endpoints.md#choosing-the-profile)):

- Under `/p/<profile>/` the page reads the feeds under the same prefix, so it shows that profile.
- On `/` with no `profile` in the URL, the `null-island-profile` cookie chooses the profile if the browser has one, as for any request from a page the service serves, and otherwise the default does. The viewer never sets or changes the cookie.
- The status line shows the profile and seed that produced the vehicles on screen, read from the feed's `Null-Island-Profile` and `Null-Island-Seed` headers, so a profile chosen by the cookie is never hidden.
- There is no control to choose a profile while `baseline` is the only one.

## Data Requirements

The viewer reads only public endpoints of the same service, the same ones any client could use:

| Data | From |
|---|---|
| Base map | `/world/map.geojson` |
| Stations, stops and line colours | `/viewer/schedule-tables.zip` (`stops.txt`, `routes.txt`), the schedule's own tables ([Assets](#assets)) |
| Line and route alignments | `/world/alignments.geojson` |
| Trip shapes, headsigns and trip to shape lookups | `/viewer/schedule-tables.zip` (`trips.txt`, `shapes.txt`) |
| Vehicles | `/gtfs-rt/vehicle-positions` in protobuf, the public feed |
| Delays, cancelled trips, skipped stops and detours | `/gtfs-rt/trip-updates` in protobuf, with its `TripModifications`, `Shape` and `Stop` entities ([Disruptions](#disruptions)) |
| Alerts | `/gtfs-rt/alerts` in protobuf ([Disruptions](#disruptions)) |
| Provisional buildings | `/viewer/buildings.geojson` ([Buildings](#buildings)) |
| The sizes of the files in the feeds list | A `HEAD` of each, once, when the list first opens ([Feeds](#feeds)) |

The viewer reads the schedule's tables in the browser: the files above, plus `feed_info.txt` for the feed's first and last dates ([Time controls](#time-controls)). It reads them from `/viewer/schedule-tables.zip`, which holds exactly those five files of `/gtfs/schedule.zip`, each with the same bytes ([Assets](#assets)). It never reads `stop_times.txt`, which drawing does not need. That file is 325 kB of the published zip's 349 kB, so a phone would spend most of the schedule's download on it. It decodes all three realtime feeds with protobuf.js and the official `gtfs-realtime.proto`, so the viewer proves the same bytes any client gets. It decodes a detour's `encoded_polyline` itself, by Google's polyline algorithm at precision 5, as the [detours spec](../behaviors/disruption.md#detours) writes it.

It makes no request to any other host: no third-party basemap, tile server, font service or analytics. Map glyphs and every script it loads are served by the service.

### Assets

| Path | What |
|---|---|
| `/` | The page |
| `/viewer/<file>` | The page's own script and style sheet, from the `null_island` package |
| `/viewer/vendor/<file>` | Pinned third-party files: MapLibre GL JS and its style sheet, the deck.gl core, layers and MapLibre modules, protobuf.js, fflate (to unzip), `gtfs-realtime.proto`, and the glyphs for the map labels |
| `/viewer/buildings.geojson` | The provisional buildings ([Buildings](#buildings)) |
| `/viewer/schedule-tables.zip` | The schedule's tables the map draws from: `stops.txt`, `routes.txt`, `trips.txt`, `shapes.txt` and `feed_info.txt` of `/gtfs/schedule.zip`, each with the same bytes, in that order, zipped the way the published zip is. It is built when the service starts, from the same texts as the published zip, so the same world gives the same bytes. It is not a feed: a consumer reads `/gtfs/schedule.zip`, which it leaves unchanged. |

- Every third-party file is pinned to an exact version and a SHA-384 hash in one manifest in the package. The page loads each script and style sheet with that hash as its subresource integrity.
- Third-party files are not committed. `null-island viewer-assets` downloads them from the URLs in the manifest into `dist/viewer/vendor/` under the repo root, checks every hash, and writes nothing that fails. The container image runs it when it is built, so the running service makes no network call ([architecture](../architecture.md#container-and-hosting)).
- The service loads the vendor files at startup and serves only those whose hash matches. Without them `/` still answers, and the page says the viewer's libraries are not installed and how to install them. The feeds are not affected.
- Unknown paths under `/viewer/` answer `404` like any unknown path.
- The page is always revalidated, and every file it loads from `/viewer/` is addressed by its content, `/viewer/<file>?v=<version>`, and cached forever ([caching](../api/endpoints.md#caching)). The page links its scripts and style sheets with their versions. The script fetches four kinds of file itself: `gtfs-realtime.proto`, `buildings.geojson`, `schedule-tables.zip` and the glyphs. It reads their versioned addresses from a JSON block in the page, `<script type="application/json" id="viewer-assets">`, and falls back to the plain addresses without it.
- The page asks for its data while its scripts download, not after they have run. Its scripts are deferred, and a short inline script after them asks at once for `/world/map.geojson`, `/world/alignments.geojson`, the buildings, the schedule tables and `gtfs-realtime.proto`, at the addresses the script reads, with the same limits as any request. The script takes each answer once, so each file is downloaded once, and a **Retry** reads afresh. The page also preloads the glyphs the default view's labels use (`<link rel="preload" as="fetch" crossorigin="anonymous">`, `Noto Sans Medium`, 0 to 255) for the map library. The other glyphs load when a label that needs them comes into view.

## Display Rules

### Map

- Rendered with MapLibre GL JS as vector data. No raster tiles and no images generated on the server.
- The target look sits between a flat toy map and a full city-sim: a tilted camera (default pitch 50 degrees) with extruded buildings, plain fills, few colours.
- Water is the background. Islands are land, districts are tinted by `landuse`, parks are green, lakes and straits are water.
- Roads are drawn by `highway` class, primary widest. Grid streets appear from about zoom 14. A causeway (`embankment=yes`) is drawn as any road of its class: roads lie over the lakes, so it shows as a road across the water, with its name along it.
- Buildings are extruded to their height ([base-map.md](../world/base-map.md)), in one plain colour under MapLibre's default light, with no shadows. A building with parts is drawn by its parts alone, each from its `min_height` to its `height`. A building or part with a `building:colour` is drawn in that colour; Null Island City Hall uses a warm pale stone for its block, a deeper stone for the upper tower and a muted blue-green for the cap, so it stands apart from the grey provisional boxes. World buildings are one extrusion layer, drawn after the provisional set. Where the base map has no building, the viewer draws the provisional set ([Buildings](#buildings)).
- A stadium's grounds are drawn by their tags, so a second venue needs no change to the viewer ([base-map.md](../world/base-map.md#stadiums)):
  - Any `leisure=pitch` is a flat grass-green fill at street level. A `sport=soccer` pitch with four corners gets white markings from about zoom 16.5, worked out in the browser from its outline: the touchlines and goal lines, the halfway line, the centre circle (9.15 m) and the two penalty areas (16.5 m deep, 40.3 m wide). Below that zoom they would blur into the fill, so they are not drawn.
  - The open centre of a `building=stadium` outline, its inner ring, is a darker grass-green fill around the pitch, so the floor of the bowl reads as turf and not as the district.
  - Any `highway=pedestrian` area (`area=yes`) is a flat pale paving fill at street level, a warm grey apart from the roads' white and from every district's colour.
  - The stadium site itself (`leisure=stadium`) is not filled, so the district's colour shows around the plaza.
  - Each `entrance` of a building is a small dark disc with a white ring, from zoom 15. From about zoom 16.5 its `ref` is a label beside it: `Gate A` for `entrance=main`, the bare `ref` for any other door. The discs and their labels are drawn over the buildings, as the other labels are, since an entrance sits on its building's outline where an extruded wall would hide it.
  - A named `leisure=stadium` site takes its `name` as a label from zoom 13, where park names appear: at its centre, or just beside the venue where a station's label leaves no room there. Hovering over the label, or tapping it, shows the name and its `capacity` ([Details on hover or tap](#details-on-hover-or-tap)).
  - Order, from the ground up: districts, parks and lakes, the bowl floor, the pitch, its markings, the plaza, then the roads, the network and the stops, the vehicles, the extruded buildings, and the entrances and labels on top. The plaza never overlaps a road ([M9](../world/validation.md#map)), so no road is hidden.
- Parking is drawn by its tags, so any other lot draws too ([base-map.md](../world/base-map.md#parking)):
  - Any `amenity=parking` area is a flat paved fill at street level in an asphalt grey a little darker than the plaza, apart from the roads' white, the plaza's warm grey and every district's colour, with a slightly darker edge.
  - From about zoom 16 faint white stall rows are drawn inside it, worked out in the browser from its outline: rows run east to west, each two 5.5 m stalls deep back to back, between 7 m aisles, kept 7 m in from the edge. From about zoom 17 each row is divided into 2.7 m stalls. Below those zooms the lines would run together, so they are not drawn.
  - From about zoom 15 a label at its centre gives a large `P` over the lot's `ref`, or its `name` when it has no `ref`.
  - An entrance that belongs to a parking area, whose slug is the area's slug or that slug, a hyphen and more, is a small blue disc with a white ring and a white `P` from zoom 15, the blue of a parking sign, not the dark disc of a building's door. It sits on its road, so it is drawn with the stops, under the vehicles, and takes no label of its own: its lot's label names it.
  - Order: the parking fill and its stall rows lie over the districts and the venue's grounds and under the roads, the network, the vehicles and the buildings. A lot never overlaps a road ([M14](../world/validation.md#map)), so no road is hidden.
- A depot's ground is drawn by its tags, so a new depot needs no change to the viewer ([base-map.md](../world/base-map.md#depots)):
  - A `depot` site is a flat fill at street level, a light warm grey for a bus garage (`depot=bus`) and a light grey-brown for a yard (`landuse=railway`), with a thin darker edge, over the district and under the roads.
  - A garage's apron is a parking area, a feature with `amenity=parking` whose slug begins with its depot's slug and a hyphen, and takes the same asphalt fill as any lot. Its bays are mapped, so no stall rows are worked out for it and it takes no `P` label: each `amenity=parking_space` is outlined in white from about zoom 16, so the rows of bus bays read close in, and the depot's label names it.
  - Each `service=yard` track is a thin dark grey line on a wider ballast-brown bed from zoom 14, under the network's lines, so the fan of a yard reads beside its line. A track with `tunnel=yes` runs underground and is not drawn.
  - Each `barrier=gate` is a small dark disc with a white ring from zoom 15, as an entrance is.
  - Depot buildings are extruded like any building, in their `building:colour`.
  - A named `depot` site takes its `name` as a label from zoom 13, as a stadium does, beside the site when its centre has no room.
- An airport is drawn by its tags, so a second airport draws too ([base-map.md](../world/base-map.md#airports)):
  - Any `aeroway=apron` is a flat fill of pale concrete at street level, cooler and lighter than parking's asphalt and the plaza's warm grey, with a slightly darker edge.
  - Any `aeroway=taxiway` is asphalt a little lighter than a runway's, its line widened in the browser to its `width`, with a round joint at each bend. From about zoom 15 a thin yellow centreline runs along its line.
  - Any `aeroway=runway` is dark asphalt, its line widened in the browser to its `width`, square at the ends. Its markings are worked out in the browser from its line, its `width` and its `ref`, the way a pitch's are, and drawn from about zoom 14.5: white threshold bars across each end, 30 m long, as many as ICAO's table gives for its width (12 for 45 m), half each side of the centreline, a dashed centreline (30 m dashes, 20 m gaps), and a pair of aiming point bars 400 m in from each threshold. Each end carries its runway number, painted on the runway beyond the threshold bars and facing an aircraft landing there, from the `ref`: the number whose heading matches the heading along the runway from that end, so `14` at the north-west end of runway 14/32. Below those zooms the markings would run together, so they are not drawn.
  - The terminal and the tower are its building parts, drawn as any building's parts are.
  - Each `aeroway=gate` is a small yellow disc with a dark ring from zoom 15, drawn over the buildings as entrances are, since a gate stands on the terminal's outline. From about zoom 16.5 its `ref` is a label 13 m out from the terminal, on the apron, so it never sits on the pier. A yellow stand line runs 50 m out from each gate, the way an aircraft parks, worked out in the browser from the outward side of the outline's edge the gate stands on, and drawn with the taxiway centrelines.
  - A named `aeroway=aerodrome` site takes a label from zoom 12: its `name` over its `iata` code, at the middle of its site. Hovering over it, or tapping it, shows the name, the code, the passengers a year and a day and the number of gates ([Details on hover or tap](#details-on-hover-or-tap)). The site itself is not filled.
  - A few parked aircraft are drawn as decoration, so the apron reads as an apron: a generic narrow-body, about 38 m long, extruded a few metres, nose in at each gate whose `ref` ends in 0, 3 or 6, along its stand line. They are the viewer's own drawing, not features of the map, and in no feed. Aircraft are not vehicles of the simulation.
  - Order: the apron, the taxiways, their centrelines, the runways and their markings lie over the districts and under the parking, the roads, the network, the vehicles and the buildings. None of them overlaps a road ([M9](../world/validation.md#map)), so no road is hidden. The aircraft are extruded with the buildings. The gates and their labels are on top with the entrances.
- Vehicles not in service (on a deadhead or laid over at a terminal) are drawn ghosted, their mode's marker in their mode's grey, translucent, read from VehiclePositions with the non-revenue flag. They are shown by default, and a checkbox in the legend, **Deadheads**, hides them, kept in the URL as `deadheads=0` ([the viewer](../behaviors/non-revenue.md#the-viewer)).
- Rail lines and the bridge are drawn at street level. Subway lines are drawn as thinner, lighter, dashed lines to show they run underground. Bus routes are drawn as thin solid lines.
- Lines use `route_color`. Stations are drawn at every zoom; bus stops from about zoom 15.
- Labels appear and go at once, with no fade. With MapLibre's 300 ms label fade, its placement kept alternating the gate labels' copies in two neighbouring tiles at zoom 16, below the gate labels' layer's 16.5, so at the runway's 32 end the map never went idle and kept drawing about 10 frames a second.
- Labels come from `name`: islands, districts, water, stations, then airports, parks, stadiums, parking, streets and bus stops at higher zoom. Buildings take no label: the City Hall station's label already names Null Island City Hall's corner, and a second label beside it would repeat it. A stadium and an airport are labelled by their sites, not their buildings.
- A fixed note says the city is fictional and the map is not for navigation, says the buildings are provisional while they are, and gives the project's license and a link to the repo.
- A legend lists every line and route with its colour, ref and name, grouped by mode, and shows the vehicle marker of each mode. Under them, the **Deadheads** checkbox with the three ghosted markers and a line saying what they are. On a narrow screen it starts folded.

### Buildings

The base map has two buildings so far, Null Island City Hall and Nil-Nil Stadium, and how the rest enter it is an open question in [base-map.md](../world/base-map.md#open-questions). Until they do, the service generates a provisional set so the tilted view has something to extrude, and serves it at `/viewer/buildings.geojson`. These buildings are not part of the world: they are never written to `world/`, never in a feed, and the note on the page says they are provisional.

- They are a pure function of the base map and the alignments: the same world gives byte-identical GeoJSON.
- They fill the downtown grid out to Radius Road: up to four boxes per 200 m cell of the grid's lattice, set back from the lattice's lines. The lattice is the lines of the grid streets, every `road/grid-x...` and `road/grid-y...` feature, a stretch past a park or a yard included, carried on 200 m at a time until it covers Radius Road. A cell that holds any base-map building gets no boxes. A box is kept only if it lies on land, inside Radius Road, in one district, and touches no road, park, lake, rail or bus alignment, venue site, parking area, depot site, or other box, keeps 8 m from every road, surface alignment and yard track, and 30 m from every surface rail station. Subway alignments may pass under them. Cells cut by the ring, a park, a yard or a district line keep only the boxes that fit.
- Since the grid reached the ring on 2026-12-14 there are 1,510 boxes, up from 914. Every box is numbered from the lattice's south-west corner, so the boxes of the old square took new numbers and new heights then.
- Heights are whole metres from 9 to 75, taller near City Hall, picked per box from a hash of its id. The cap keeps Null Island City Hall's tower the tallest thing downtown, at least twice the height of any box.
- Each is a `Polygon` feature with `id` `building/provisional-<column>-<row>-<n>`, `building=yes`, `height` and `provisional=true`, so they use the same style as real buildings.

### Vehicles

- Each vehicle in the feed is one marker in its line's colour with a white outline, pointed along its bearing, sized so a bus, a subway train and a rail train are told apart by shape or size. A vehicle with no trip is ghosted, and moves in straight lines between its reported positions, by the rules in [the viewer](../behaviors/non-revenue.md#the-viewer). The rules below are for vehicles on a trip.
- Motion is smooth between feed updates. The viewer polls VehiclePositions once per update step of real time (5 seconds at speed 1, scaled by `1 / speed`, but not more often than once per second), on a fixed cadence from the page load. A poll waits for the previous response. When a response comes back after the next poll was due, the viewer skips the polls it missed and waits for the next one on the cadence; it does not send the missed ones back to back.
- **The rule for smooth motion:** the viewer draws every vehicle at one drawn time, which runs about one update interval behind the newest update, so there is always a newer position to move toward. It never draws a vehicle where the feed has not been, and never ahead of the newest update.
- **Each update starts each vehicle from where it is drawn.** When an update arrives, each vehicle slides along its trip's shape from its drawn distance at that instant to its new position, at constant speed in drawn time, and reaches it when the drawn time reaches the update's `header.timestamp`. So a vehicle never jumps when an update arrives, and never moves backward along its shape.
- **The drawn time is paced by the updates, not by a constant.** It runs at the page's speed and is steered toward the newest update's `header.timestamp`, less one update interval, as that is estimated from the times updates actually arrive. The estimate follows the earliest arrivals: it drops at once to an update that comes in later than the estimate, and rises by a tenth of the difference per update that comes in earlier, so the usual spread of response times does not leave the vehicles waiting. Each update re-plans the drawn time to close its error over about two update intervals, running between half and twice the page's speed. It never runs backward and never passes the newest update's timestamp.
- **The bound.** A vehicle is never drawn moving faster than twice the fastest the feed has had it travel between two consecutive updates, times the page's speed. Each slide's pace is an average of the feed's own paces, and the drawn time runs at most twice the page's speed. At 60 times a rail train running at 50 km/h is drawn at no more than about 1.7 km per real second, 33 m in a 20 ms frame.
- When updates arrive unevenly:
  - **Early:** the slide in progress turns toward the newer position from where the vehicle is drawn. Nothing is cut short.
  - **Late:** the drawn time reaches the newest update's timestamp and stops there, so each vehicle reaches its newest position and waits. When the update comes, each vehicle starts again from there, and the drawn time runs faster until it is about one interval behind again.
  - **Missed** (a failed or skipped poll): as late. The next update is two or more intervals ahead, and the vehicles catch up along their shapes within the bound.
  - **A long gap:** when the newest update is more than four update intervals ahead of the drawn time (240 simulated seconds at 60 times, 20 at 1 time), as after a hidden tab, a machine that slept or a network that stopped, the viewer draws every vehicle at its newest position at once and the drawn time moves to the newest update's timestamp. Sliding across that much would show nothing true.
- Positions are placed on the shape by projecting the reported point onto the trip's shape, searching forward from the previous distance so a loop or a doubled-back shape does not make the vehicle jump.
- **A trip's shape is the path the feed puts it on.** It is the trip's scheduled shape from `shapes.txt`, or, for a detoured trip, the modified shape of its detour: the `Shape` entity that the `TripModifications` entity selecting the vehicle's `trip_id` and `start_date` names ([Disruptions](#disruptions)). The modified shape is the scheduled shape up to the point where the trip leaves it, the detour path, then the scheduled shape from the point where it rejoins, so a detoured bus slides along the street it is reported on, and every rule above holds on it unchanged.
- **A vehicle off every path the viewer knows is drawn where it is reported, never on a path it is not on.** When a vehicle's reported position is more than 3 m from the shape its trip would be drawn on, the viewer cannot place it on that shape honestly. Positions in the feed lie on their shapes; 3 m allows for the rounding of a detour's encoded polyline (about 1 m) and no more. This happens when a detoured bus is reported on its detour but the detour's `Shape` has not been read, because the trip updates read failed, stalled past its limit or was refused. Such a vehicle:
  - is drawn at the last position the feed reported for it at or before the drawn time, pointed along the feed's `bearing` (else the way it last moved), with no slide between updates: it moves in a step at each update, as the feed does;
  - is never drawn ahead of its newest update and never anywhere the feed did not put it;
  - is counted in the status line, in the error colour: `1 vehicle drawn where reported: its path is not known` (`2 vehicles ...`), beside the line that names the trip updates read that failed ([Reading the feeds](#reading-the-feeds));
  - takes up its shape again at the first update that puts it within 3 m of a shape the viewer knows (the detour once read, or its scheduled shape where it rejoins), drawn there at once, as a vehicle on a new trip is, and slides from there by the rules above.
  The rules for smooth motion, the bound and the motion check apply to every vehicle on a shape. A vehicle drawn where reported is outside them by design: it is exact at each update and does not move between them.
- **A trip whose shape changes between updates** (a detour read for the first time, or one taken out) takes the new shape at the next update. Where it is drawn on a part the two shapes share, such as before the point where a detour leaves the route, it carries on from that point along the new shape, so nothing jumps. Anywhere else it is drawn at its new position at once, as a vehicle on a new trip is. In the feeds a detour's `TripModifications` entity is in the trip updates feed from 00:00:00 on its first service date, before any detoured trip runs, and stays while a detoured trip can be on the road, so only a failed read of the trip updates feed can make a vehicle change shape while it is on the detour.
- **A trip is finished before the next begins.** The feed reports a vehicle that has reached the last stop of its trip on its next trip, at that trip's first stop, which is the same place ([vehicles in service](../feeds/gtfs-realtime.md#vehicles-in-service)). So when a vehicle's trip changed between updates and its new position lies on the rest of its previous trip's shape (within 1 m), it slides along the previous trip's shape to that point, like any other update. It is drawn on its new trip only once it has been drawn at that point, however many updates that takes. An update that arrives while it is still running in changes the position waiting on its new trip and never cuts the run short. Once it is in, it slides along the new trip's shape from its first stop toward the newest position: held at the terminal while the feed holds it there, then moving along the new trip. At 60 times one update is 60 simulated seconds, enough for a train to cover most of a trip's last stretch, so drawing the new position early would take the vehicle off the line well short of the terminal.
- A vehicle whose new trip starts anywhere else is drawn at its new position without animation. A vehicle new to the feed appears; one gone from the feed is removed. A vehicle that leaves the feed at the end of its trip was last drawn where the feed last reported it, which at a high speed can be short of the terminal: the viewer does not draw it where the feed never put it.
- A response with the same `header.timestamp` as the latest one, or an earlier one, is not a new update and changes nothing.
- With `at` fixed and no `speed`, the feed never changes: the viewer reads it once and draws every vehicle where the feed puts it. A moment the time controls pause on or step to is shown the same way ([Time controls](#time-controls)).
- When the feed has no vehicles, the panel says no vehicles are in service at that time. When a positions read fails, the panel says so and the viewer keeps polling ([Loading and failures](#loading-and-failures)).

### Reading the feeds

Each poll reads VehiclePositions, and with it, with the same query (`at`, `speed`, `from`, `profile`, `seed`), so that all three describe one moment:

- **Trip updates**, when the poll's moment is at least 30 simulated seconds after the moment of the last trip updates read and at least 5 seconds of real time have passed since it was sent, on the first poll, and on every poll while a vehicle card is pinned, so its delay is current. So every sixth poll reads them at 1 time and every fifth from 10 times up. The trip updates feed is the largest of the three (about 60 to 130 kB under `realistic`, against about 10 to 15 kB of positions), and decoding it and computing it cost the browser and the service far more than positions. What the viewer shows from it changes slowly: the trips cancelled at the moment shown, and its `TripModifications` and `Shape` entities, which change only between service dates. The cancelled trips counts are as of the last read.
- **Alerts**, when the moment shown is before the moment of the last alerts read, or on a later UTC date, and on the first poll. The alerts feed at `t` holds every alert in force at any moment from `t` to the end of that date ([service alerts](../behaviors/disruption.md#service-alerts)), and the viewer filters it by the drawn time, so one read a simulated day is enough while time runs forward.
- A fixed moment (a page loaded paused, Pause and each step) reads trip updates with the positions every time, and alerts by the rule above. A fixed moment's responses are cached by the browser ([caching](../api/endpoints.md#caching)).
- The first poll draws the vehicles once its trip updates and alerts have been read or have failed, so a detoured bus is drawn on its detour from the first frame and the alerts badge is right from the start. After that the positions never wait for the other two: a trip updates or alerts response is used when it arrives, and the next positions update draws with it.
- A failed or refused trip updates or alerts read changes no vehicle. The viewer keeps what it last read, says in the status line which feed it could not read (`Trip updates not read: delays and detours may be out of date`, `Alerts not read`), and reads it again at the next poll. The line clears with the next good read.

### Disruptions

The viewer shows what the trip updates and alerts feeds say, at the drawn time, and changes nothing ([disruption.md](../behaviors/disruption.md)). Under `baseline` the feeds have no disruptions and nothing below is drawn.

- **A detour is drawn while it is in force at the drawn time**: while its `TripModifications` entity's attached alert (`service_alert_id`) is in force, or, without one, while the drawn time's UTC date is among its `service_dates`.
  - The detour path is a dashed line in the route's colour, with a white casing, wider than the route line, above the route lines and under the stops and vehicles. It is the part of the modified shape that is not on the scheduled shape.
  - The closed stretch is the part of the scheduled shape that the modified shape does not drive. It is covered by a wide pale grey line with dark grey dashes, so the route's colour no longer shows there.
  - The viewer finds both by walking the modified shape and the trip's scheduled shape from each end while they agree within 3 m at the same distance along them. It needs no stop times.
- **A temporary stop** of a detour in force, a `Stop` entity that a `replacement_stops` entry of its `TripModifications` names, is drawn at its `stop_lat` and `stop_lon` as a white disc with an amber ring and a bold amber `T`, at every zoom, so it is never taken for a stop of the schedule, which has a grey ring and no letter. Its details on hover or tap give its `stop_name`, `Temporary stop while the detour is in force`, and the header of the detour's alert. Its detour's entry in the alerts list names it (`Temporary stop: West 5th Avenue at Equator Street`). It is drawn only while its detour is.
- **A stop not served at the drawn time** is marked by a red ring and a red cross on its stop or station, at every zoom, so a closed bus stop shows before the other bus stops are drawn. A stop is not served when an alert in force with effect `NO_SERVICE` or `DETOUR` informs it by `stop_id` (a platform marks its station), or when it is the first or last stop not served of a detour in force (its `start_stop_selector` and `end_stop_selector`). Its details say which routes do not stop there and why, from the alert's header.
- **The alerts control** is a button labelled **Alerts** between **Legend** and **Feeds**, with a count badge: the number of entries in its list at the drawn time. With no entry the badge is hidden and its space kept, so the button never changes width. It has `aria-expanded`, `aria-controls` and an accessible name that says the count (`Alerts, 3 in force`). It opens a list in the panel, as the legend opens, with one entry per alert in force at the drawn time, in feed order:
  - the colour chip and ref of each informed route, and the header,
  - the effect and the cause in plain words (`Detour · Construction`),
  - the active period that holds the drawn time, in the clock's form (`Wed 2026-12-16 00:00 to Wed 2026-12-23 01:00 UTC`, or `Thu 2026-12-17 09:30 to 15:30 UTC` within a day),
  - the description,
  - for an informed route with cancelled trips, its cancellations line (below),
  - a **Show on map** toggle button (`aria-pressed`).
  With no entry the list says `No alerts in force at this time.` An alert is in force at `d` when one of its active periods holds it: `start <= d < end`, a missing `start` or `end` being open.
- **Show on map** highlights what the alert informs: each informed route's alignment drawn wider with a light halo, each informed stop with a ring, and the detour whose alert it is, with its path and closed stretch drawn wider. It fits the camera to those things, keeping the pitch and bearing. Pressing it again, or another alert's button, takes the highlight away or moves it. Only one alert is highlighted at a time, and the highlight goes when the alert is no longer in force.
- **Cancelled trips** are shown in the alerts list, never as vehicles. A trip is cancelled at `d` when the trip updates feed lists it with `schedule_relationship CANCELED` and its scheduled start (`start_date` and `start_time`) is at or before `d`. The feed lists a cancelled trip only until its scheduled last arrival, so such a trip would be running now. The trips it lists that start within the next hour are counted apart. Each route's line reads `Route 3: 1 trip cancelled now, 3 more in the next hour`. It sits in the entry of an alert in force that informs the route, else in an entry of its own, headed `Cancelled trips`, which counts in the badge. The counts are as of the last trip updates read ([Reading the feeds](#reading-the-feeds)).
- The list and the badge follow the drawn time: stepping, pausing or playing across an alert's start or end changes them, and they are checked at most every 200 ms of real time, outside the frame's drawing.

### Feeds

The feeds list gives a reader the links to the data the map is drawn from, so they can read the same feeds in their own tools.

- **The Feeds button** is the last of the panel's row, after **Alerts**, with `aria-expanded` and `aria-controls`. It opens the list in the panel, under the row, as the legend opens, and the list scrolls inside the panel. Pressing it again closes the list. Opening it closes the time form, the legend and the alerts list, and opening any of those closes it. Whether it is open is not kept in the URL, as the legend's and the alerts list's are not. Nothing is drawn on the map for it, and the map at rest shows only the button.
- At the top of the list, `Realtime links:` and a choice of two radio buttons, **this time**, chosen when the page loads, and **now**. It changes the links shown, not the map.
- Three groups, in this order, each headed by its name and a short line on what kind of files it holds:

  | Group | Its line | Feed | What it is | Path | Second button |
  |---|---|---|---|---|---|
  | Realtime | `GTFS Realtime · new every 5 s` | Vehicle positions | `Where each vehicle is and which trip it runs.` | `/gtfs-rt/vehicle-positions` | **JSON** |
  | | | Trip updates | `Predicted arrivals, delays, cancellations and detours.` | `/gtfs-rt/trip-updates` | **JSON** |
  | | | Alerts | `Service alerts in force.` | `/gtfs-rt/alerts` | **JSON** |
  | Schedule | `Zip files · change with each build` | GTFS Schedule | `Stops, routes, trips and timetables.` | `/gtfs/schedule.zip` | **Get** |
  | | | TODS operations | `Deadheads, depots, runs, the fleet and a week of vehicle assignments.` | `/gtfs/tods.zip` | **Get** |
  | Map files | `GeoJSON` | Base map | `Land, water, districts, roads and places.` | `/world/map.geojson` | **Get** |
  | | | Line alignments | `The path of each line and route.` | `/world/alignments.geojson` | **Get** |
  | | | Street model | `Every street segment and intersection, with ids.` | `/world/streets.geojson` | **Get** |

- Each feed shows its name, its line, its link as a path with its query, without the host, and two buttons. **Copy** copies the link with the page's origin in front. **JSON** opens the realtime link with `format=json` added, in a new tab. **Get** downloads the file (a link with `download`), so the page is never left. Each button's accessible name names its feed: `Copy the Vehicle positions link`, `Vehicle positions as JSON`, `Get Base map`.
- **Sizes.** When the list first opens, the page asks each of the five files for its headers, one `HEAD` each, once for the life of the page, and shows the `Content-Length` beside the file's name, in kB (`350 kB`), or MB with one decimal from 1,000 kB. When the answer was compressed (`Content-Encoding: gzip`, as the GeoJSON files are to a browser) it says so (`36 kB gzipped`), since that is what is downloaded. A failed, refused or stalled answer shows no size. No size is written into the page, so none goes stale.
- A footnote under the groups says that other profiles are under `/p/<profile>/` (`/p/baseline/` runs exactly on schedule), that `/version` describes the running build, with a link to it, and links to the endpoints documentation, [`specs/api/endpoints.md`](../api/endpoints.md) in the repository the **Source** link names.

**The links.** Each link is a fixed request that gives the same answer to anyone who opens it, by the [endpoints](../api/endpoints.md) rules:

- **The profile and seed** are carried only when the page's own URL names them, in the form it names them. Under `/p/<profile>/` every link, files included, starts with the same prefix, a base URL a consumer can keep ([the profile prefix](../api/endpoints.md#the-profile-prefix)). A `profile` or `seed` in the page's query is carried into each realtime link and the `/version` link as the same query parameter, after `at`. A profile chosen by the cookie is not written into any link, since the cookie is the reader's own; the status line names it.
- **This time:** each realtime link carries `at=<moment>`, ISO 8601 UTC to the second, as the address bar writes it. Paused, the moment is the paused moment. Playing, it is the drawn time on the clock, rounded down to the feed's update step of 5 seconds, at the moment the link is shown, copied or opened. Before the first moment is shown, it is the page's own `at` rounded down to the step, or no time when the page has none. A link never carries `speed` or `from`: it names the moment the reader saw, which any reader can open at any time and get the same bytes, where a running clock would name another moment for each reader. `speed` without `from` is a `400`, so `speed=0` is never written either. TODS operations carries `date=<the UTC date of the moment>`.
- **Now:** no realtime link carries a time, so each answers the current moment, and TODS operations carries no `date`, so it starts on today's date.
- GTFS Schedule and the map files carry no parameters. `non_revenue`, `deadheads`, `resume` and every other parameter of the page are never in a link.
- Realtime links put their parameters in the order `at`, `profile`, `seed`, then `format=json` for **JSON**.
- While the list is open and playing, the links shown follow the clock: the moment is checked once a second, outside the frame's drawing, and a link is rewritten only when it changes. **Copy** and **JSON** take the moment at the press, so they are never a second behind. The check stops when the list closes.
- One moment is taken for the whole list each time its links are written, by the check or at a press, so a row's path, its **Copy** link and its **JSON** link, and every row, always name the same moment.

**Copy.** In a secure context it uses the clipboard API. When that is missing or refuses, the link shown becomes the full link and is selected, and the viewer tries the browser's copy command. The button then reads `Copied`, or `Selected` when the copy command failed too, for 2 seconds, keeping its width, and a polite live region in the list says `Vehicle positions link copied` or `Vehicle positions link selected: copy it`. It never fails silently.

**Cost.** Opening the list starts no work on the map and adds nothing to the frame. Building it, its five `HEAD` requests and the once-a-second check run outside the map's drawing; a paused map stays idle with the list open.

### Details on hover or tap

Hovering over a vehicle, station, bus stop, stadium name or airport name with a mouse, or tapping it, shows a read-only label. It changes nothing in the world or the feed. Clicking or tapping pins it as a card, at the bottom right, or across the bottom on a narrow screen, clear of the time controls, until its close button (at least 40 pixels square on a touch screen), a tap on empty map, or a tap on something else. A pinned vehicle card follows its vehicle: it is rewritten after each update and each trip updates read, and closes when the vehicle leaves the feed.

- A vehicle not in service: its label, its mode, `Not in service`, its speed from the feed and its vehicle id ([the viewer](../behaviors/non-revenue.md#the-viewer)).
- A vehicle: its label (its fleet number, `1042`), its line or route (ref and name), its trip's headsign, whether it is stopped at or in transit to which stop (by name, from the feed's `current_status` and `stop_id`), its delay, and its vehicle and trip ids.
  - **The delay** is the trip update's `delay` for the vehicle's trip and `start_date`, from the last trip updates read: `on time` at 0, `40 s late` under a minute, `2 min late` from a minute (rounded to the nearest minute), and `early` the same way. For a detoured trip it is the delay of the `modified_trip` update, against the detour's timetable. Without a trip update for the trip it is left out.
  - A detoured trip says `Detoured` and the header of its detour's alert. Its next stop is the first stop of its `modified_trip` update, which may be a replacement or temporary stop, by name (`Next stop: Temporary stop: West 5th Avenue at Equator Street`). VehiclePositions cannot name a temporary stop: a vehicle on the detour is reported in transit to the stop where it rejoins its route. Every other alert in force that informs the trip's route, or the trip, adds its header.
  - Stops its trip update marks `SKIPPED` are listed by name (`Skips Bridgehead`).
  - There is no tint or ring for a late vehicle on the map: the marker colour is the route's, and the card carries the delay.
- A station: its name, its id and the lines that call there (from its platforms in `stops.txt`).
- A bus stop: its name and its id.
- A stadium, by its name label: its name and its seated capacity (`Stadium, 32,000 seats`).
- An airport, by its name label: its name, `Airport, code NIL`, its passengers (`About 4,000,000 passengers a year, 11,000 a day`) and its gates (`16 gates`), counted from the `aeroway=gate` points inside its site. Nothing else on the map is inspected this way.

### Clock

A small clock shows the simulated date, weekday and time (UTC) of the vehicles as drawn, and the speed. That time is island time: Null Island, at latitude 0 and longitude 0, keeps UTC all year, so island time and UTC are one clock, and the page shows no other. It shows the drawn time ([the rule for smooth motion](#vehicles)), so the clock always matches the positions on screen. It updates with the animation. Beside it is the number of vehicles in service, and, while any are drawn, the number not in service.

The status line says `paused` while the time stands still, and the speed while it runs, so it never claims the map is moving when it is not. After it, in the error colour, it names a trip updates or alerts read that failed ([Reading the feeds](#reading-the-feeds)), and `Reconnecting` while the positions cannot be read ([Loading and failures](#loading-and-failures)).

Until the first moment is shown the clock line is not shown, and the loading line stands in its place.

### Loading and failures

A person on a slow phone must always be able to tell whether the map is loading, running, paused or stuck. The page never waits on anything without saying what it waits on, and nothing it waits on can hold it forever.

**The loading line.** From the first paint, before any script has run, the panel shows a loading line: a small spinning ring and plain words naming what the page is waiting on. The ring is a CSS animation of `transform` alone, so the browser keeps it turning while the page's script is busy parsing or drawing. With `prefers-reduced-motion` it turns more slowly. The words follow the steps of loading, in order:

| Step | The line says |
|---|---|
| The page's scripts | `Loading the map viewer` |
| The base map (`map.geojson` and `alignments.geojson`), the buildings, the schedule and the feed format (`gtfs-realtime.proto`), read together | `Loading the base map, the buildings, the schedule and the feed format`, naming only those still on their way |
| MapLibre building the map from them, while the first read of the feeds goes out beside it | `Drawing the map` |
| The first read of the feeds ([Reading the feeds](#reading-the-feeds)), when it is still on its way once the map is drawn | `Waiting for the first vehicle positions` |
| While playing, the drawn time waiting for the second update before it can move ([the rule for smooth motion](#vehicles)) | `Starting the clock` |

The first read of the feeds is sent as soon as the files are in, so it travels while the map is drawn rather than after. What it brings is decoded and drawn once the map is, so decoding takes no time from drawing: the vehicles, the detours and the alerts appear together. The map is set to its default camera before its first frame, so it is laid out once, at the view it shows. When it is in before the map is drawn, the line goes from `Drawing the map` to the next step, and `Waiting for the first vehicle positions` is not shown.

The line goes away when the clock is running, that is when the drawn time has moved past the first update's moment, or, on a page that is paused, when the paused moment is shown. At 1 time the clock starts about one update interval (5 seconds) after the first vehicles are drawn: the drawn time runs one interval behind the newest update, so it can move only once a second update has come.

**Nothing waits forever.** Every request the page makes gives up when it stalls: when no answer has begun within 20 seconds, or when an answer that has begun brings no new bytes for 20 seconds. A slow answer that keeps arriving is never cut off. A positions, trip updates or alerts read gives up after 10 seconds in the same way, so one lost request cannot stop the polling. Drawing the map has 60 seconds from the moment its files are in.

**A failed step says so.** When a step of loading fails, is refused or stalls, the loading line gives way to a message in the error colour that names what failed in plain words, and a **Retry** button:

- `Could not load the schedule: no answer for 20 seconds.`, `Could not load the base map and the buildings: the service answered 503.`, `Could not load the schedule: the connection failed.` One message names every file that failed. **Retry** reads again only those files and keeps what has arrived.
- `The map did not finish drawing.` **Retry** reloads the page. If the map finishes after the message shows, the message goes and loading carries on.
- `Could not read the first vehicle positions: ...`, with the service's own message when it gave one. While playing, the viewer also keeps polling on its cadence, and the first good read clears the message. **Retry** reads at once.
- `The map stopped drawing. Reload to draw it again.`, when the browser takes the map's drawing context away (WebGL context lost) and does not give it back within 3 seconds. **Retry** reloads the page.
- `The viewer failed to start: ...` for anything else. **Retry** reloads the page.

**Once running.** A positions read that fails or stalls after the clock has run does not stop the page:

- The status line shows a small spinning ring and `Reconnecting` after the speed. The viewer keeps polling on its cadence, and the first good read clears it, with no action by the person.
- While it shows, the drawn time runs on to the newest update read and stops there, never past it, so the clock stops with the vehicles ([late and missed updates](#vehicles)). When the feed comes back, the vehicles catch up along their shapes within the bound, or, after more than four update intervals, are drawn at their newest positions at once ([a long gap](#vehicles)), and the clock runs on from there.
- A read the service refuses (`400`, such as a moment past the end of the feed's calendar) shows the service's message in the error colour, as before, and the viewer keeps polling.
- A failed trip updates or alerts read is named in the status line as [Reading the feeds](#reading-the-feeds) says.

**Coming back to the page.** While the page is hidden (another tab, the phone asleep) the viewer stops polling and gives up the read in flight, since a browser may hold or drop it. When the page is shown again, comes back from the back-forward cache or the browser comes back online, it reads at once and restarts the cadence. The first update is under the [long gap](#vehicles) rule, so every vehicle is drawn at its newest position and the clock runs on. A step of loading that failed or was waiting for **Retry** is tried again at once.

**Play and pause while loading.** Until the first moment is shown, **Step back**, **Step forward** and **Copy link** are disabled, and **Pause** is disabled only until the page's script has run. After that a press of **Pause**, or of Space, is kept: the button shows its new state at once, the status line says what it will do (`paused` or the speed), and it takes effect when the first moment is shown. A page loaded playing and paused while loading shows the first update's moment, rounded down to the step, paused. A page loaded paused and resumed while loading plays from its moment once it is shown. A press is never lost.

**What the page exposes for its tests.** `window.__viewer.loading` is the loading line's words while it shows, else `null`; `window.__viewer.problem` is the failure message while it shows, else `null`; `window.__viewer.reconnecting` is `true` while `Reconnecting` shows; `window.__viewer.running` turns `true` when the loading line goes away for good. A test may shorten the limits above by setting `window.__viewerLimits` (`stall`, `poll`, `map` and `context`, in milliseconds) before the script runs, and the landing note's time by `note` ([The landing note](#the-landing-note)).

## Actions

- Pan, zoom, rotate and tilt the camera, by mouse, touch and keyboard.
- Choose the time the map shows. A small time form sets a date, a time of day and a speed (paused, 1, 10, 60 or 300 times), and loads the page with them in the URL: `?at=<date>T<time>:00Z` and, unless paused, `&speed=<n>`, keeping the page's path and its `profile` and `seed`. A **Now** button loads the page at the current moment at the form's speed: with no time parameters when that is the landing speed ([Landing](#landing)), else `?speed=<n>`, `speed=0` for `Paused`. So `Now` at 1x is the real time, read live, since the feed's `at` defaults to `from`. The form starts filled with the time being shown and the speed playing, so a plain landing shows `60x`, and with `Paused` as the speed while the time controls hold the map still. Besides the camera, the alerts list and the feeds list, the time form and the time controls are the only controls, and they only change which moment is read from the feed ([Display only](../principles.md#display-only)).
- Pause, resume, step and copy a link to the moment shown ([Time controls](#time-controls)).
- Hover or tap for details ([Details on hover or tap](#details-on-hover-or-tap)).
- Open the alerts list and show an alert on the map ([Disruptions](#disruptions)). Showing an alert moves the camera only.
- Open the feeds list, choose whether its realtime links name the moment shown or now, and copy, open or download a feed ([Feeds](#feeds)). It reads; it changes nothing on the map.
- Nothing else. There are no controls that change the world, the schedule or the vehicles.

## Landing

A visitor who opens the page with neither `at` nor `speed` in its address lands on the current moment, playing at 60 times, so the vehicles visibly move. At 1 time a bus covers a few metres a second and the map looks still (the owner, 2026-12-17: "let's have the site default to 60x time when you land").

- The clock starts from the real time the page loaded: the feeds are read with `speed=60&from=<that time>`, and `at` defaults to `from` ([endpoints](../api/endpoints.md#time-parameters)). The status line and the time form say `60x`. Steps are one minute, as at any 60 times. `resume` on such a page is ignored, as on any page that plays.
- An address that names `speed`, `speed=0` and `speed=1` among them, plays or stops at that speed as it always has. An address with `at` and no `speed` is a fixed moment, paused, as it always has been ([Pause and resume](#pause-and-resume)): every link **Copy link** has given names its moment that way, and it must open the same frame for everyone.
- With `prefers-reduced-motion: reduce` the landing speed is 1 time, read with no time parameters, as every landing was before 2026-12-17. Sixty times is motion such a visitor asked not to be shown, and the map at 1 time still says what is running now. The time form then shows `1x`.
- The viewer keeps no speed of its own: no cookie, no storage. The address alone says the speed, and the landing speed is what an address with neither `at` nor `speed` means.
- The clock runs ahead of the real time, one simulated hour each real minute. The feeds answer any moment in the calendar range ([endpoints](../api/endpoints.md#time-parameters)), which runs to 2099, and no rule keeps the map at or before the real time: the clock always names the moment it shows. Past midnight UTC the date on the clock turns and the alerts are read again, by [Reading the feeds](#reading-the-feeds).
- Cost. A landing reads positions once a second, trip updates every 5 seconds and alerts once each simulated day (each 24 real minutes): about 72 requests a minute, against about 14 at 1 time (12 positions reads and 2 trip updates reads). Each landing's feed addresses carry its own `from`, so a shared cache cannot answer one landing from another's.

### The landing note

When a landing at 60 times starts, a short note says so and offers the real time.

- It shows once, when the clock first runs on a page whose address names neither `at` nor `speed` and that plays at 60 times. It never shows on a page whose address names `at` or `speed`, on a landing at 1 time, or when the speed changes later.
- Its words: `Starting from 8:30 pm island time @ 60x`, the moment the landing started from, which is its `from`, the real time the page loaded, in island time ([Clock](#clock)), to the minute, and the speed. The clock may have run on by the time the note shows, on a slow first load by many minutes, and the note still names the start.
- That time is on a 12-hour clock, written from the UTC hour and minute and never by the visitor's locale, so it reads the same for everyone: the hour with no leading zero, a colon, two digits of minutes, a space and a lowercase `am` or `pm`, so `12:05 am` just after midnight and `12:05 pm` just after noon, while the clock, the status line, the time form, the address and every link keep 24-hour UTC (the owner, 2026-12-17: "show the time there in 12hr am/pm").
- **Switch to real time** loads the page with `?speed=1`, keeping the path, `profile`, `seed`, `deadheads=0` and the camera, the page **Now** gives with `1x` chosen ([Actions](#actions)), and so closes the note.
- A close button, named `Close this note`, and Escape close it at once.
- It closes by itself 8 seconds after it shows, fading out over 0.4 seconds. The 8 seconds stop while the pointer is over it or the focus is inside it, and run on from where they stopped when both leave, so a keyboard user reaches its buttons before it goes. With `prefers-reduced-motion: reduce` it appears and goes without a fade.
- It never takes the focus. It is a `role="status"` region, so a screen reader announces it politely.
- It sits at the bottom, just right of the panel and above the fixed note, clear of the panel's clock and its buttons, the alerts badge, the map's zoom and compass buttons and the fixed note, at 1280 by 800 and at 390 by 800. On a narrow screen it spans the width above the fixed note. It uses the panel's font, colours, corner radius and shadow.
- It is one timer and no work in the frame. A test may shorten its 8 seconds by setting `window.__viewerLimits.note`, in milliseconds.

## Time controls

A bar in the panel, always shown under the status line, holds four buttons: **Step back**, **Pause**, **Step forward** and **Copy link**, in that order, with the step size beside the step buttons (`±5 s`, `±1 min`). Each button has an icon and an accessible name. **Pause** is a toggle button: `aria-pressed` is `true` while the time stands still, and its icon is then a play triangle.

### Pause and resume

- **Pause** stops the drawn time where it is, rounded down to the feed's update step of 5 seconds, and the polling stops. That moment is the paused moment. The viewer reads the feed once at it, as a fixed moment (`at=<moment>`, no `speed`), and every vehicle settles onto the feed's position there in the short slide a step uses. Nothing moves after that. The rounding is what lets a link name the frame: the feed answers every second of a step with the same positions, and the drawn positions between updates are the viewer's own, which no link can bring back.
- **Resume** plays on from the paused moment at the speed set before pausing: the speed the page was loaded at, else `resume` from the URL, else 1. The drawn time starts at the paused moment with every vehicle where it stands, and the feed is read from `at=<moment>&speed=<speed>&from=<the real time Resume was pressed>`. The next update slides each vehicle on by [the rule for smooth motion](#vehicles), so nothing jumps.
- A page loaded on a fixed moment (`?at=…` with no `speed`, or `speed=0`) starts paused at the feed's moment, which is `at` rounded down to the step.

### Steps

- One step is the simulated time between two feed updates at the resume speed: `max(5, poll interval in seconds × speed)` simulated seconds, rounded to a whole number of 5 second feed steps, at least one. The poll interval is 5 seconds divided by the speed, but at least 1 second, so a step is the larger of 5 seconds and the speed in seconds. A step then moves the map exactly as far as one update moves it while playing, which is the frame a person saw tick by.

  | Resume speed | One step |
  |---|---|
  | 1 time, or a page loaded paused with no `resume` | 5 s |
  | 10 times | 10 s |
  | 60 times | 1 min |
  | 300 times | 5 min |

- Step forward and step back move the paused moment by one step and show the feed at exactly that moment, read as a fixed moment. Stepping while playing pauses first, then steps from the paused moment.
- Every vehicle that keeps its trip slides along its trip's shape, forward or back, from where it is drawn to its position at the new moment, in 250 milliseconds of real time; the clock runs through the same moments with it. A vehicle whose new position is on the rest of the shape it is drawn on (a train running into its terminal) slides along that shape and then takes its new trip; stepping back, a vehicle drawn at the start of its trip whose earlier position is on the earlier trip's shape slides back along that shape. Any other vehicle that changes trip is drawn at its new position at once; one new to the feed appears and one gone is removed. A step is one update interval, under the [long gap](#vehicles) of four, so it always slides. The slide is a fixed straight line in real time, so a test reads it at exact fractions.
- Holding a step button, or a step key, steps again after 400 milliseconds and then every 250 milliseconds while held.
- Each step reads the feed once. A step sent while the previous one is still being read cancels it, and a response that arrives after a newer step is ignored.
- The step buttons stop at the feed's calendar range ([endpoints](../api/endpoints.md#time-parameters)): from 00:00:00Z on `feed_start_date` up to the last step before 00:00:00Z on the day after `feed_end_date`, read from `feed_info.txt`. A button that would leave it is disabled. If the service still refuses a moment, the map stays on the moment shown and the status line gives the service's message.

### The address bar

The URL stays the session: a reload, and a copy of the address bar, always says what is on screen.

- While paused, after Pause and after every step, the viewer rewrites the address with `history.replaceState`, never a reload and never a new history entry: `?at=<moment>&resume=<speed>`, keeping `profile`, `seed`, the path and the camera hash. `<moment>` is ISO 8601 UTC to the second, `2027-03-01T08:03:15Z`, with its colons unescaped. With no `speed`, the URL names a fixed moment ([endpoints](../api/endpoints.md#time-parameters)). `resume` is written only when Resume would play at another speed than 1.
- After Resume the address becomes `?at=<paused moment>&speed=<speed>`, the same URL the time form writes, so a reload plays from the moment Resume was pressed.
- A reload while paused shows the same frame, paused, and Resume then plays at the same speed as before the reload.
- Until a time control is pressed the address is left as it was loaded, so `?at=…&speed=60` and `?at=…` work as they always have, and a plain landing stays `/`: the landing speed is the speed a page with no time parameters plays at, so it is never written into the address. Pausing it writes `?at=<moment>&resume=60` by the first rule, since a page with `at` and no `resume` resumes at 1 time.

### Copy link

- **Copy link** is enabled only while paused. It copies the full address of the paused moment, the same text the address bar holds: opening it draws the same clock and every vehicle at the same position.
- In a secure context it uses the clipboard API. When that is missing or refuses, as on plain `http` from another host, a read-only field with the link appears under the bar with its text selected, the viewer tries the browser's copy command, and the status line says either `Link copied` or `Copy the selected link`. It never fails silently.
- `Link copied` shows for 2 seconds over the status line, in the same box, so nothing below it moves.

### Keyboard

- Space pauses and resumes, unless the focus is in a form field or on another button or link, where Space keeps its usual meaning.
- Comma steps back and full stop steps forward, as in common video players, unless the focus is in a form field. The arrow keys stay with the map, which pans with them; they step only while the focus is on a button in the time bar.
- A hint under the bar names the keys on a screen with a mouse or trackpad. It is hidden on touch screens, where the buttons are the controls.

### Layout

The bar is one row that fits a 390 pixel wide phone screen beside the map controls. Its buttons are at least 40 pixels tall, with a visible focus ring. The legend keeps its toggle in view.

The **Time**, **Legend**, **Alerts** and **Feeds** buttons are one row in the 300 pixel panel and at 390 pixels, at least 40 pixels tall on a touch screen, with the same focus ring. Their side padding is 8 pixels, 2 less than other buttons', so the four fit. The alerts list and the feeds list scroll inside the panel, which never runs off the screen, and each **Show on map** button and each feed's buttons are reached with Tab.

## Navigation

The viewer is a single page. A link to the project repo sits beside the fictional-map note.

## Performance target

The target is 60 frames per second while animating a few hundred vehicles (the test load is 500) over the full base map, on a mid-range laptop and a mid-range phone. This is a target to validate, not a measured fact. If it cannot be met on the reference devices, this spec changes before the viewer ships.

### Vehicle layer

Vehicles are drawn with a deck.gl `IconLayer` interleaved in the MapLibre map (`MapboxOverlay` with `interleaved: true`), below the buildings. Each frame the viewer interpolates every vehicle along its shape on the CPU, by the rule for smooth motion above, and updates only the position and angle attributes. The drawn positions are worked out again whenever an update or a fixed moment is taken, before anything reads them, so no reader (the layer, picking, the page's own checks) ever sees a vehicle at a position these rules did not give. In particular a vehicle is never read at the array's empty value, longitude 0 and latitude 0, the middle of the island. It does not rebuild a MapLibre GeoJSON source per frame, and it does not use a path layer timed on the GPU. It gives the layer new positions only in a frame where something it draws has changed (a position, an angle, a colour, a size or the markers' scale), so the layer asks the map for a frame only then. A map that is paused, or whose vehicles wait for an update, draws nothing until the camera, a label or a vehicle moves, and goes idle. Before 2026-12-15 the layer was given new positions every frame and the map drew continuously, paused or not: about 8 frames a second at the default view in software WebGL with no vehicle moving.

### What the motion prototype measured

The [motion prototype](../../prototypes/motion/README.md) ([plan](../../plans/motion-prototype.md)) drew the real base map and alignments, placeholder downtown buildings and 50 to 2000 simulated vehicles, with three vehicle layers, over a fixed 60 second camera path at pitch 50. It ran headless on a server with no GPU, where WebGL is drawn in software.

Measured, on that server only:

- With the target look (1280 x 800, antialiased, extruded buildings) every layer ran at 1 to 3 frames per second at every vehicle count. The cost was drawing the map in software, not the vehicles.
- With a cheaper look (640 x 400, no antialiasing, no buildings), the deck.gl icon layer and a MapLibre symbol layer reached about the same frame rate up to 500 vehicles (about 19 frames per second at 500). A deck.gl `TripsLayer` interpolating on the GPU was the slowest from 200 vehicles up (7.4 frames per second at 500).
- The deck.gl icon layer used about 3 ms of main thread per frame, flat from 100 to 2000 vehicles. The MapLibre symbol layer used 5 to 9 ms, plus worker time, and from 1000 vehicles fewer new positions reached the screen than frames were drawn.
- The rule for smooth motion held in every run: no vehicle was drawn off its shape or past its latest update.

The layer choice rests on the second and third points: the same frame rate as the MapLibre layer where the two could be told apart, less main-thread work, and new positions in every frame. The GPU path layer was slower, not faster.

Measured with the prototype on 2026-12-12, 500 vehicles, no dropped frames on either device: 60 frames per second on a phone (a Google Pixel 10a, device pixel ratio 2.625) and 120 on a laptop (Apple M4 Max, plugged in). The target is met on both. The rows are in the [prototype's results](../../prototypes/motion/README.md#device-results). Neither is a mid-range laptop, and the reference devices are still an open question below. Not yet measured, to be validated by the [map viewer plan](../../plans/map-viewer.md): the viewer itself on those devices, a mid-range laptop, and the cost of labels.

## Principles

**Inherited**
- [Display only](../principles.md#display-only): camera controls and the choice of time only. The details label, the alerts list and the feeds list read; they never write.
- [One source of truth](../principles.md#one-source-of-truth): the viewer reads the same public feeds as any client, never a private channel.
- [Legible over realistic](../principles.md#legible-over-realistic): plain looks, so the data stays readable.
- [Deterministic](../principles.md#deterministic): the URL says which moment is shown, so two people with the same URL see the same vehicles, detours and alerts. While paused the address bar is kept in step with the frame, so a copied address is the frame.

**Local**
- **Confirmed over current.** A vehicle is drawn one update late rather than drawn where it might be. A viewer used to check feed data must never show a position the feed did not report or pass through.

## Open questions

1. The reference devices for "mid-range laptop" and "mid-range phone". Until they are named, a result from any laptop or phone is recorded with its device name in the [prototype's results](../../prototypes/motion/README.md#device-results).
2. How the viewer offers a choice of profile once there is more than one, and whether choosing one sets the `null-island-profile` cookie or changes the URL.
