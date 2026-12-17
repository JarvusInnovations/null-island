"""Headless check of the map viewer against the real service (specs/architecture.md, CI check 9).

Not part of the default test run. It needs the `browser` extra, Playwright's Chromium and the viewer's
pinned files:

    pip install -e '.[dev,browser]'
    python -m playwright install chromium
    null-island viewer-assets
    pytest tests/test_viewer_browser.py --viewer

It starts `null-island serve` on a free port, opens the page in headless Chromium with WebGL drawn in
software, and checks what specs/screens/map-viewer.md says the page shows. Frame rates here say nothing
about a laptop or a phone; the test only prints the median frame time as a floor for this machine.
"""
import base64
import json
import math
import os
import random
import re
import socket
import statistics
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif("not config.getoption('--viewer')",
                                reason="needs --viewer, the browser extra, Chromium and null-island viewer-assets")

REPO = Path(__file__).resolve().parents[1]
WEEKDAY_0800 = "2027-03-01T08:00:00Z"   # a Monday
WEEKDAY_0300 = "2027-03-01T03:00:00Z"
SOFTWARE_GL = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]
NETWORK_LAYERS = ["route-subway", "route-rail", "route-bus", "stations", "bus-stops", "buildings",
                  "label-station"]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    vendor = REPO / "dist" / "viewer" / "vendor"
    assert vendor.is_dir(), "run null-island viewer-assets first"
    port = free_port()
    exe = os.path.join(os.path.dirname(sys.executable), "null-island")
    cmd = [exe] if os.path.exists(exe) else [sys.executable, "-m", "null_island.cli"]
    log = open(tmp_path_factory.mktemp("serve") / "serve.log", "w")
    proc = subprocess.Popen([*cmd, "serve", "--root", str(REPO), "--port", str(port)], stdout=log, stderr=log)
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 120
    while True:
        assert proc.poll() is None, "the service exited"
        try:
            with urllib.request.urlopen(f"{url}/healthz", timeout=5) as r:
                if r.status == 200:
                    break
        except OSError:
            pass
        assert time.monotonic() < deadline, "the service did not start"
        time.sleep(0.2)
    yield url
    proc.terminate()
    proc.wait(timeout=30)
    log.close()


@pytest.fixture(scope="module")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch(headless=True, args=SOFTWARE_GL)
        yield b
        b.close()


class Page:
    """One page load, with its console errors and every URL it requested."""

    def __init__(self, browser, url, width=1024, height=700, limits=None, loaded=None, routes=(), **options):
        self.page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1, **options)
        if limits:
            self.page.add_init_script(f"window.__viewerLimits = {json.dumps(limits)};")
        if loaded:
            self.load_at(loaded)
        for pattern, handler in routes:   # after load_at, so each runs first and falls back to it
            self.page.route(pattern, handler)
        self.errors, self.requests = [], []
        self.page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("request", lambda r: self.requests.append(r.url))
        self.methods = []
        self.page.on("request", lambda r: self.methods.append((r.method, r.url)))
        self.page.goto(url)
        self.page.wait_for_function("window.__viewer && (window.__viewer.ready || window.__viewer.errors.length)",
                                    timeout=120000)

    def load_at(self, loaded):
        """Open the page as if the real time were `loaded`, an ISO instant, from where the page's clock runs on.

        Only the page's clock is moved. Each feed read is sent on to the service with its `from` moved back to the
        service's own real time, and a read with no `at` gets `at` set to its `from`, so the service answers the
        simulated moment the page asked for, at the same speed.
        """
        from urllib.parse import parse_qsl, urlencode, urlsplit
        fake = datetime.fromisoformat(loaded.replace("Z", "+00:00"))
        self.page.clock.set_system_time(fake)
        offset = time.time() - fake.timestamp()

        def shift(route):
            u = urlsplit(route.request.url)
            q = dict(parse_qsl(u.query, keep_blank_values=True))
            if "from" in q:
                frm = datetime.fromisoformat(q["from"].replace("Z", "+00:00")).timestamp()
                q.setdefault("at", q["from"])
                q["from"] = datetime.fromtimestamp(frm + offset, timezone.utc).isoformat().replace("+00:00", "Z")
            route.continue_(url=u._replace(query=urlencode(q)).geturl())

        self.page.route("**/gtfs-rt/**", shift)

    def updates(self, n):
        self.page.wait_for_function(f"window.__viewer.updates >= {n} || window.__viewer.errors.length",
                                    timeout=120000)

    def js(self, expr):
        return self.page.evaluate(expr)

    def clean(self, base):
        assert self.errors == [] and self.js("window.__viewer.errors") == []
        others = [u for u in self.requests if not u.startswith(base + "/") and not u.startswith(("data:", "blob:"))]
        assert others == [], f"requests to other hosts: {others}"
        # Every file the page loads from /viewer/ is addressed by its content (specs/api/endpoints.md#caching).
        unversioned = [u for u in self.requests if u.startswith(base + "/viewer/") and "?v=" not in u]
        assert unversioned == [], f"/viewer/ requests without a version: {unversioned}"

    def close(self):
        self.page.close()


def feed_count(base, at, prefix="", non_revenue=False):
    flag = "&non_revenue=1" if non_revenue else ""
    with urllib.request.urlopen(f"{base}{prefix}/gtfs-rt/vehicle-positions?at={at}&format=json{flag}", timeout=30) as r:
        return len(json.load(r).get("entity", []))


def test_weekday_morning_draws_every_vehicle_in_the_feed(base, browser):
    # The page reads the feed with the non-revenue flag by default, so it draws every vehicle in that feed, and counts
    # those in service, the public feed's, apart.
    expected = feed_count(base, WEEKDAY_0800, non_revenue=True)
    assert expected > 0
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        # A few frames drawn since the update, counted by the page rather than waited out.
        p.page.evaluate("() => new Promise((done) => { let n = 0; const f = () => (++n >= 3 ? done() : requestAnimationFrame(f));"
                        " requestAnimationFrame(f); })")
        drawn = p.js("window.__viewer.state.fleet.list.length")
        assert drawn == expected == p.js("window.__viewer.feedCount")
        assert p.js("window.__viewer.state.fleet.inService") == feed_count(base, WEEKDAY_0800)
        layers = p.js("window.__viewer.state.map.getStyle().layers.map((l) => l.id)")
        assert set(NETWORK_LAYERS) <= set(layers)
        assert p.js("window.__viewer.state.map.queryRenderedFeatures({layers: ['stations']}).length") > 0
        assert p.js("window.__viewer.state.map.queryRenderedFeatures({layers: ['route-bus']}).length") > 0
        check = p.js("window.__viewer.state.fleet.check(performance.now())")
        assert check["vehicles"] == expected and check["maxOffShapeM"] < 0.5
        assert p.js("window.__viewer.producedBy.profile") == "realistic"
        assert "Mon 2027-03-01 08:00:00 UTC" == p.js("document.getElementById('clock').textContent")
        assert "profile realistic" in p.js("document.getElementById('status').textContent")
        assert p.js("!document.getElementById('note-buildings').hidden")
        # Hovering over a vehicle shows its details; tapping a station shows the station.
        x, y = p.js("(() => { const f = window.__viewer.state.fleet; const m = window.__viewer.state.map;"
                    " const pt = m.project([f.positions[0], f.positions[1]]); return [pt.x, pt.y]; })()")
        p.page.mouse.move(x, y)
        p.page.wait_for_timeout(300)
        details = p.js("document.getElementById('details').hidden ? '' : document.getElementById('details').textContent")
        assert "trip" in details and "vehicle" in details
        # A station on screen with no vehicle drawn within 20 px of it.
        name, x, y = p.js("""(() => {
          const st = window.__viewer.state, m = st.map, f = st.fleet;
          const vs = f.list.map((v, i) => m.project([f.positions[i * 2], f.positions[i * 2 + 1]]));
          for (const s of st.schedule.stops.values()) {
            if (s.type !== '1') continue;
            const pt = m.project([s.lon, s.lat]);
            if (pt.x < 300 || pt.y < 20 || pt.x > innerWidth - 20 || pt.y > innerHeight - 60) continue;
            if (vs.every((q) => Math.hypot(q.x - pt.x, q.y - pt.y) > 20)) return [s.name, pt.x, pt.y];
          }
        })()""")
        p.page.mouse.click(x, y)
        p.page.wait_for_timeout(300)
        assert name in p.js("document.getElementById('details').textContent")
        p.clean(base)
    finally:
        p.close()


def test_city_hall_is_drawn_by_its_parts_beside_the_station_label(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}#17/-0.0005/0.0009/-25/60")
    try:
        p.updates(1)
        jump(p, 17, pitch=60, at=(0.0009, -0.0005), bearing=-25)   # the same camera, drawn and its labels placed
        drawn = p.js("[...new Set(window.__viewer.state.map.queryRenderedFeatures({layers: ['buildings-world']})"
                     ".map((f) => f.properties.id))]")
        assert "building/city-hall" not in drawn, "a building with parts is drawn by its parts alone"
        assert len([i for i in drawn if i.startswith("building-part/city-hall-")]) >= 20
        assert "building-part/city-hall-tower-dome" in drawn
        colours = p.js("window.__viewer.state.map.queryRenderedFeatures({layers: ['buildings-world']})"
                       ".map((f) => f.properties['building:colour'])")
        assert len(set(colours)) >= 3
        labels = p.js("window.__viewer.state.map.queryRenderedFeatures({layers: ['label-station']})"
                      ".map((f) => f.properties.name)")
        assert "City Hall" in labels
        p.clean(base)
    finally:
        p.close()


# The stadium's grounds (specs/screens/map-viewer.md#map), read from the world as served, never hardcoded.
GROUNDS_LAYERS = ["grounds-floor", "grounds-pitch", "grounds-pitch-markings", "grounds-plaza", "entrances",
                  "label-entrance", "label-stadium"]
STADIUM_AT = (0.02347, -0.00143)


def served_world(base):
    with urllib.request.urlopen(f"{base}/world/map.geojson", timeout=30) as r:
        return json.load(r)


def lot_entrances(world):
    """The ids of entrances that belong to a parking area: their slug is the area's slug, or that and a hyphen."""
    lots = [f["id"].partition("/")[2] for f in world["features"] if f["properties"].get("amenity") == "parking"]
    return sorted(f["id"] for f in world["features"] if f["id"].startswith("entrance/")
                  and any(f["id"].partition("/")[2] == lot or f["id"].partition("/")[2].startswith(f"{lot}-") for lot in lots))


def stadium_site(base):
    return next(f for f in served_world(base)["features"] if f["properties"].get("leisure") == "stadium")


def rendered(p, layer, prop="id"):
    """The distinct values of a property among a layer's features drawn on screen."""
    return sorted(set(p.js(f"window.__viewer.state.map.queryRenderedFeatures({{layers: ['{layer}']}})"
                           f".map((f) => f.properties['{prop}'])")))


def jump(p, zoom, pitch=0, at=STADIUM_AT, bearing=0):
    """Move the camera and wait until the map has drawn and placed its labels there. Returns the seconds it took."""
    started = time.monotonic()
    # A map that never goes idle there fails here, after 60 s, with what it was still doing, rather than holding the
    # whole run until CI stops it.
    idle = p.page.evaluate("""([lon, lat, zoom, pitch, bearing]) => new Promise((done) => {
        const map = window.__viewer.state.map;
        let frames = 0;
        const count = () => { frames++; };
        const idle = () => { clearTimeout(timer); map.off('render', count); done(true); };
        map.on('render', count);
        const timer = setTimeout(async () => {
            // From here the stall check decides, and no late idle ends the move while it hides layers.
            map.off('idle', idle);
            map.off('render', count);
            const sources = Object.keys(map.getStyle().sources).filter((id) => !map.isSourceLoaded(id));
            // What MapLibre itself says keeps it from idling, over the next few frames.
            const why = [];
            const look = () => {
                const st = map.style, tms = st.tileManagers || st.sourceCaches || {};
                why.push({ styleDirty: map._styleDirty, sourcesDirty: map._sourcesDirty, placementDirty: map._placementDirty,
                    repaint: map._repaint, styleLoaded: st.loaded(), styleSet: Boolean(st._loaded), changed: st._changed,
                    updatedSources: Object.keys(st._updatedSources || {}), images: st.imageManager.isLoaded(),
                    transitions: st.hasTransitions(), notLoaded: Object.keys(tms).filter((k) => !tms[k].loaded()),
                    layersInTransition: Object.keys(st._layers).filter((k) => st._layers[k].hasTransition && st._layers[k].hasTransition()),
                    placementStale: st.placement ? st.placement.stale : null, fadeDone: st.pauseablePlacement ? st.pauseablePlacement.isDone() : null });
            };
            for (let k = 0; k < 4; k++) { look(); await new Promise((ok) => map.once('render', ok)); }
            look();
            // Which layer keeps it drawing: hide each in turn and see whether the map then settles.
            const settles = () => new Promise((ok) => { const t = setTimeout(() => ok(false), 4000); map.once('idle', () => { clearTimeout(t); ok(true); }); map.triggerRepaint(); });
            const culprits = [];
            for (const l of map.getStyle().layers) {
                if (l.type === 'background' || map.getLayoutProperty(l.id, 'visibility') === 'none') continue;
                map.setLayoutProperty(l.id, 'visibility', 'none');
                if (await settles()) culprits.push(l.id);
                map.setLayoutProperty(l.id, 'visibility', 'visible');
                if (culprits.length >= 3) break;
            }
            done({ frames, loaded: map.loaded(), tiles: map.areTilesLoaded(), moving: map.isMoving(), sources, culprits, why });
        }, 60000);
        map.once('idle', idle);
        map.jumpTo({ center: [lon, lat], zoom, pitch, bearing });
        map.triggerRepaint();
    })""", [at[0], at[1], zoom, pitch, bearing])
    assert idle is True, f"the map did not go idle at zoom {zoom}, {at}, bearing {bearing}: {idle}"
    p.page.wait_for_timeout(400)
    return time.monotonic() - started


def test_the_stadium_grounds_are_drawn_by_their_tags(base, browser):
    world = served_world(base)
    # The stadium's own grounds, by its slug: the camera at the stadium does not reach the university's.
    ours = lambda f, k: f["id"].startswith(f"{k}/eastport-stadium")
    of_kind = lambda k: sorted(f["id"] for f in world["features"] if ours(f, k))
    gates = sorted(f["properties"]["ref"] for f in world["features"] if ours(f, "entrance"))
    stadium_buildings = sorted(f["id"] for f in world["features"] if f["properties"].get("building") == "stadium")
    assert of_kind("pitch") and of_kind("plaza") and len(gates) >= 4, "the stadium's grounds are served whole"
    site = stadium_site(base)
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        jump(p, 17)
        assert rendered(p, "grounds-pitch") == of_kind("pitch")
        assert rendered(p, "grounds-plaza") == of_kind("plaza")
        assert rendered(p, "grounds-floor") == stadium_buildings
        assert p.js("window.__viewer.state.map.queryRenderedFeatures({layers: ['grounds-pitch-markings']}).length") >= 5
        assert rendered(p, "entrances") == of_kind("entrance")
        # Close in, every gate is labelled from its ref.
        assert rendered(p, "label-entrance", "ref") == gates
        # The stadium's name comes from its site's tags, and hovering over it gives the seats.
        assert rendered(p, "label-stadium", "name") == [site["properties"]["name"]]
        x, y = p.js("""(() => { const map = window.__viewer.state.map;
            const f = map.queryRenderedFeatures({layers: ['label-stadium']})[0];
            const at = map.project(f.geometry.coordinates); return [at.x, at.y]; })()""")
        p.page.mouse.move(x, y)
        p.page.wait_for_timeout(300)
        card = p.js("document.getElementById('details-body').innerText")
        assert site["properties"]["name"] in card
        assert f"Stadium, {site['properties']['capacity']:,} seats" in card
        p.clean(base)
    finally:
        p.close()


def test_gates_are_labelled_only_close_in_and_the_stadium_at_landmark_zooms(base, browser):
    site = stadium_site(base)
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        jump(p, 16)
        assert len(rendered(p, "entrances")) >= 4, "the gates are marked"
        assert rendered(p, "label-entrance", "ref") == [], "no gate labels below zoom 16.5"
        # A line layer's features stay queryable just under its minzoom, so ask whether it is drawn.
        assert p.js("(() => { const m = window.__viewer.state.map; return m.getLayer('grounds-pitch-markings').isHidden(m.getZoom()); })()")
        jump(p, 14.5)
        assert rendered(p, "entrances") == []
        assert rendered(p, "grounds-pitch") != []
        # Downtown and Eastport together, tilted: the stadium is named, and so is Easting beside it.
        jump(p, 13.6, pitch=30, at=(0.0115, -0.0012))
        assert rendered(p, "label-stadium", "name") == [site["properties"]["name"]]
        assert "Easting" in rendered(p, "label-station", "name")
        jump(p, 12.5, at=(0.0115, -0.0012))
        assert rendered(p, "label-stadium", "name") == [], "below zoom 13 the stadium takes no label"
        p.clean(base)
    finally:
        p.close()


def test_the_grounds_sit_under_the_roads_and_buildings_and_labels_on_top(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        order = p.js("window.__viewer.state.map.getStyle().layers.map((l) => l.id)")
        at = order.index
        assert at("lake") < at("grounds-floor") < at("grounds-pitch") < at("grounds-pitch-markings") < at("grounds-plaza")
        assert at("grounds-plaza") < at("road-casing") < at("route-bus") < at("stations")
        # Vehicles are drawn just under the first extrusion layer; entrances and labels over the buildings.
        assert at("stations") < at("buildings") < at("buildings-world") < at("entrances") < at("label-road")
        assert at("buildings-world") < at("label-entrance") and at("label-stadium") < at("label-station")
        assert p.js("window.__viewer.state.vehicles.overlay._deck.props.layers.map((l) => l.props.beforeId)") == ["buildings"] * 2
        p.clean(base)
    finally:
        p.close()


def test_the_grounds_change_no_pixel_outside_the_stadium_site(base, browser):
    """Drawing the grounds moves nothing else: hiding their layers changes only pixels inside the site."""
    site = stadium_site(base)
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}", width=900, height=700)
    try:
        p.updates(1)
        jump(p, 16.4)
        p.js("document.getElementById('panel').style.visibility = 'hidden'")
        p.page.wait_for_timeout(300)
        shots = [p.page.screenshot()]
        p.page.evaluate("""(layers) => new Promise((done) => {
            const map = window.__viewer.state.map;
            map.once('idle', () => done());
            for (const id of layers) map.setLayoutProperty(id, 'visibility', 'none');
        })""", GROUNDS_LAYERS)
        p.page.wait_for_timeout(400)
        shots.append(p.page.screenshot())
        changed = p.page.evaluate("""async (pngs) => {
            const load = async (b64) => {
                const img = new Image(); img.src = 'data:image/png;base64,' + b64; await img.decode();
                const c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
                const g = c.getContext('2d'); g.drawImage(img, 0, 0); return g.getImageData(0, 0, c.width, c.height);
            };
            const [x, y] = [await load(pngs[0]), await load(pngs[1])];
            let box = null;
            for (let i = 0; i < x.data.length; i += 4) {
                const d = Math.abs(x.data[i] - y.data[i]) + Math.abs(x.data[i + 1] - y.data[i + 1]) + Math.abs(x.data[i + 2] - y.data[i + 2]);
                if (d < 6) continue;
                const px = (i / 4) % x.width, py = Math.floor(i / 4 / x.width);
                box = box ? [Math.min(box[0], px), Math.min(box[1], py), Math.max(box[2], px), Math.max(box[3], py)] : [px, py, px, py];
            }
            return box;
        }""", [base64.b64encode(s).decode() for s in shots])
        assert changed, "the grounds draw something"
        pts = p.page.evaluate("(ring) => ring.map((c) => { const q = window.__viewer.state.map.project(c); return [q.x, q.y]; })",
                              site["geometry"]["coordinates"][0])
        xs, ys = [q[0] for q in pts], [q[1] for q in pts]
        margin = 3   # antialiasing at the plaza's edge
        assert min(xs) - margin <= changed[0] and changed[2] <= max(xs) + margin, (changed, min(xs), max(xs))
        assert min(ys) - margin <= changed[1] and changed[3] <= max(ys) + margin, (changed, min(ys), max(ys))
    finally:
        p.close()


# Parking (specs/screens/map-viewer.md#map), read from the world as served, never hardcoded.
PARKING_LAYERS = ["parking", "parking-rows", "parking-stalls", "parking-entrances", "parking-entrances-p", "label-parking"]
LOTS_AT = (0.0258, -0.0026)


def depot_slugs(world):
    return [f["id"].partition("/")[2] for f in world["features"] if f["properties"].get("depot")]


def is_apron(f, depots):
    """A depot's apron: a parking area whose slug begins with its depot's slug and a hyphen (base-map.md#depots)."""
    return any(f["id"].partition("/")[2].startswith(f"{d}-") for d in depots)


def lots(base):
    """The parking lots: every parking area but a depot's apron, which draws its mapped bays instead."""
    world = served_world(base)
    depots = depot_slugs(world)
    return sorted((f for f in world["features"] if f["properties"].get("amenity") == "parking" and not is_apron(f, depots)),
                  key=lambda f: f["id"])


def test_a_depot_is_drawn_by_its_tags_with_its_apron_bays_and_no_worked_out_stall_rows(base, browser):
    world = served_world(base)
    by_id = {f["id"]: f for f in world["features"]}
    apron = by_id["parking/waypoint-garage-apron"]
    ring = apron["geometry"]["coordinates"][0]
    centre = (sum(c[0] for c in ring[:-1]) / (len(ring) - 1), sum(c[1] for c in ring[:-1]) / (len(ring) - 1))
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        jump(p, 15.2, at=centre)
        assert "depot/waypoint-garage" in rendered(p, "depot-site")
        assert apron["id"] in rendered(p, "parking"), "an apron takes the parking fill"
        assert "Waypoint Garage" in rendered(p, "label-depot", "name")
        assert all("Waypoint Garage" not in (x or "") for x in rendered(p, "label-parking", "label")), "no P label"
        jump(p, 17.5, at=centre)
        assert any(i.startswith("parking-space/waypoint-garage-") for i in rendered(p, "depot-bays"))
        assert apron["id"] not in rendered(p, "parking-rows") + rendered(p, "parking-stalls"), "its bays are mapped"
        p.clean(base)
    finally:
        p.close()


def drawn_at(p, layer, lon, lat):
    """The ids of a layer's features drawn within 3 px of a point on the map."""
    return sorted(set(p.page.evaluate("""([layer, lon, lat]) => {
        const map = window.__viewer.state.map;
        const q = map.project([lon, lat]);
        return map.queryRenderedFeatures([[q.x - 3, q.y - 3], [q.x + 3, q.y + 3]], { layers: [layer] })
            .map((f) => f.properties.id);
    }""", [layer, lon, lat])))


def test_the_roads_out_of_downtown_and_antipode_yard_are_drawn_by_their_tags(base, browser):
    """The five roads out of downtown are drawn as primary roads where they cross the gap to the ring, and the subway
    yard as a yard, with its surface tracks and its name but not its lead, which runs in a tunnel
    (specs/world/streets.md#roads-out-of-downtown, specs/screens/map-viewer.md#map)."""
    middles = {"equator-street-east": (0.0182, 0), "equator-street-west": (-0.0182, 0),
               "meridian-avenue-north": (0, 0.0182), "meridian-avenue-south": (0, -0.0182),
               "northeast-boulevard": (0.01497, 0.01497)}
    world = served_world(base)
    yard = next(f for f in world["features"] if f["id"] == "depot/antipode-yard")
    ring = yard["geometry"]["coordinates"][0]
    centre = (sum(c[0] for c in ring[:-1]) / (len(ring) - 1), sum(c[1] for c in ring[:-1]) / (len(ring) - 1))
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        for slug, at in middles.items():
            jump(p, 15, at=at)
            assert drawn_at(p, "road", *at) == [f"road/{slug}"], slug
        jump(p, 15.5, at=centre)
        assert "depot/antipode-yard" in rendered(p, "depot-site")
        tracks = rendered(p, "depot-tracks")
        assert sum(1 for t in tracks if t.startswith("track/antipode-yard-")) >= 14
        assert "track/antipode-yard-lead" not in tracks, "a track in a tunnel is not drawn"
        assert "Antipode Yard" in rendered(p, "label-depot", "name")
        p.clean(base)
    finally:
        p.close()


def test_the_grid_out_to_the_ring_its_squares_and_its_buildings_are_drawn(base, browser):
    """The streets carried out to Radius Road and the new ones are drawn as grid streets, the four squares as parks,
    and placeholder buildings stand in the new blocks, at the default pitch too (specs/world/streets.md
    #the-grid-to-the-ring, specs/screens/map-viewer.md#buildings)."""
    step = 200 / 111_320
    streets_at = {"road/grid-x+3": (round(3 * step, 5), round(-10.5 * step, 5)),   # East 3rd Avenue, south of the grid
                  "road/grid-x-10": (round(-10 * step, 5), round(0.5 * step, 5)),   # West 10th Avenue, new
                  "road/grid-y+11": (round(0.5 * step, 5), round(11 * step, 5)),   # North 11th Street, new
                  "road/grid-y-6": (round(9.5 * step, 5), round(-6 * step, 5))}   # South 6th Street, carried east
    world = served_world(base)
    squares = {f["id"]: f for f in world["features"] if f["id"] in (
        "park/graticule-park", "park/scale-bar-square", "park/isoline-square", "park/compass-green")}
    assert len(squares) == 4
    with urllib.request.urlopen(f"{base}/viewer/buildings.geojson", timeout=60) as r:
        boxes = json.load(r)["features"]
    edge = 8 * step
    band = [b for b in boxes if any(abs(c) > edge for c in b["geometry"]["coordinates"][0][0])]
    assert len(band) > 500
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        for ident, at in streets_at.items():
            jump(p, 15, at=at)
            assert drawn_at(p, "road-grid", *at) == [ident], ident
        for ident, f in squares.items():
            ring = f["geometry"]["coordinates"][0]
            centre = ((ring[0][0] + ring[2][0]) / 2, (ring[0][1] + ring[2][1]) / 2)
            jump(p, 15, at=centre)
            assert ident in drawn_at(p, "park", *centre), ident
        some = band[len(band) // 2]
        c = some["geometry"]["coordinates"][0]
        centre = ((c[0][0] + c[2][0]) / 2, (c[0][1] + c[2][1]) / 2)
        jump(p, 15.5, at=centre)
        assert some["id"] in drawn_at(p, "buildings", *centre)
        jump(p, 14, pitch=50, at=(round(-9 * step, 5), round(-9 * step, 5)))   # a ring corner, tilted
        assert any(i.startswith("building/provisional-") for i in rendered(p, "buildings"))
        p.clean(base)
    finally:
        p.close()


def test_parking_is_drawn_by_its_tags_with_stall_rows_close_in(base, browser):
    world, parking = served_world(base), lots(base)
    assert len(parking) >= 2, "the stadium's lots are served"
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        jump(p, 15.6, at=LOTS_AT)
        # The stadium's lots are on screen here; the airport's are drawn below, at their own centres.
        stadium = [f for f in parking if f["id"].startswith("parking/eastport-lot-")]
        doors = [e for e in lot_entrances(world) if e.startswith("entrance/eastport-lot-")]
        # Waypoint Garage's apron, across Equator Street East from the lots, takes the same fill.
        assert rendered(p, "parking") == sorted([f["id"] for f in stadium] + ["parking/waypoint-garage-apron"])
        assert rendered(p, "label-parking", "label") == sorted(f["properties"].get("ref") or f["properties"]["name"] for f in stadium)
        assert rendered(p, "parking-entrances") == doors
        assert set(lot_entrances(world)).isdisjoint(rendered(p, "entrances"))
        hidden = "(id) => { const m = window.__viewer.state.map; return m.getLayer(id).isHidden(m.getZoom()); }"
        assert p.page.evaluate(hidden, "parking-rows") and p.page.evaluate(hidden, "parking-stalls"), "no rows below zoom 16"
        for f in parking:
            ring = f["geometry"]["coordinates"][0]
            centre = (sum(c[0] for c in ring[:-1]) / (len(ring) - 1), sum(c[1] for c in ring[:-1]) / (len(ring) - 1))
            jump(p, 16.5, at=centre)
            assert f["id"] in rendered(p, "parking-rows"), f["id"]
            assert p.page.evaluate(hidden, "parking-stalls"), "no stalls below zoom 17"
            jump(p, 17.5, at=centre)
            assert f["id"] in rendered(p, "parking-stalls"), f["id"]
        p.clean(base)
    finally:
        p.close()


def test_parking_lies_over_the_ground_and_under_the_roads_vehicles_and_buildings(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        order = p.js("window.__viewer.state.map.getStyle().layers.map((l) => l.id)")
        at = order.index
        assert at("district") < at("grounds-plaza") < at("parking") < at("parking-rows") < at("parking-stalls") < at("road-casing")
        assert at("bus-stops") < at("parking-entrances") < at("parking-entrances-p") < at("buildings")
        assert at("buildings-world") < at("label-parking")
        p.clean(base)
    finally:
        p.close()


def test_parking_changes_no_pixel_outside_the_lots_and_their_entrances(base, browser):
    """Drawing parking moves nothing else: hiding its layers changes only pixels on the parking areas (the lots and a
    depot's apron, which takes the same fill) and at the lots' entrances."""
    world = served_world(base)
    parking = [f for f in world["features"] if f["properties"].get("amenity") == "parking"]
    entrances = [f for f in world["features"] if f["id"] in lot_entrances(world)]
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}", width=900, height=700)
    try:
        p.updates(1)
        jump(p, 15.6, at=LOTS_AT)
        p.js("document.getElementById('panel').style.visibility = 'hidden'")
        p.page.wait_for_timeout(300)
        shots = [p.page.screenshot()]
        p.page.evaluate("""(layers) => new Promise((done) => {
            const map = window.__viewer.state.map;
            map.once('idle', () => done());
            for (const id of layers) map.setLayoutProperty(id, 'visibility', 'none');
        })""", PARKING_LAYERS)
        p.page.wait_for_timeout(400)
        shots.append(p.page.screenshot())
        margin = 3   # antialiasing at a lot's edge
        boxes = []
        for f in parking:
            pts = p.page.evaluate("(ring) => ring.map((c) => { const q = window.__viewer.state.map.project(c); return [q.x, q.y]; })",
                                  f["geometry"]["coordinates"][0])
            xs, ys = [q[0] for q in pts], [q[1] for q in pts]
            boxes.append([min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin])
        for f in entrances:
            x, y = p.page.evaluate("(c) => { const q = window.__viewer.state.map.project(c); return [q.x, q.y]; }",
                                   f["geometry"]["coordinates"])
            boxes.append([x - 12, y - 12, x + 12, y + 12])
        changed, outside = p.page.evaluate("""async ([pngs, boxes]) => {
            const load = async (b64) => {
                const img = new Image(); img.src = 'data:image/png;base64,' + b64; await img.decode();
                const c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
                const g = c.getContext('2d'); g.drawImage(img, 0, 0); return g.getImageData(0, 0, c.width, c.height);
            };
            const [x, y] = [await load(pngs[0]), await load(pngs[1])];
            let changed = 0; const outside = [];
            for (let i = 0; i < x.data.length; i += 4) {
                const d = Math.abs(x.data[i] - y.data[i]) + Math.abs(x.data[i + 1] - y.data[i + 1]) + Math.abs(x.data[i + 2] - y.data[i + 2]);
                if (d < 6) continue;
                changed++;
                const px = (i / 4) % x.width, py = Math.floor(i / 4 / x.width);
                if (!boxes.some((b) => b[0] <= px && px <= b[2] && b[1] <= py && py <= b[3]) && outside.length < 10) outside.push([px, py]);
            }
            return [changed, outside];
        }""", [[base64.b64encode(s).decode() for s in shots], boxes])
        assert changed > 0, "parking draws something"
        assert outside == [], outside
    finally:
        p.close()


# The airport (specs/screens/map-viewer.md#map), read from the world as served, never hardcoded.
AIRPORT_LAYERS = ["aeroway-apron", "aeroway-taxiway", "aeroway-taxiway-line", "aeroway-runway", "aeroway-runway-markings",
                  "aeroway-runway-centreline", "aeroway-runway-numbers", "aeroway-aircraft", "aeroway-gates", "label-gate",
                  "label-airport"]


def airport(world):
    """The airport site and its aeroways, by their tags."""
    site = next(f for f in world["features"] if f["properties"].get("aeroway") == "aerodrome")
    by = lambda tag: sorted((f for f in world["features"] if f["properties"].get("aeroway") == tag), key=lambda f: f["id"])  # noqa: E731
    return site, by


def centre_of(ring):
    return (sum(c[0] for c in ring[:-1]) / (len(ring) - 1), sum(c[1] for c in ring[:-1]) / (len(ring) - 1))


def test_the_airport_is_drawn_by_its_tags(base, browser):
    world = served_world(base)
    site, by = airport(world)
    runway, = by("runway")
    gates = by("gate")
    assert len(gates) == 16 and len(by("taxiway")) >= 2 and by("apron"), "the airport is served whole"
    started = time.monotonic()   # the test is among the slowest on CI: it prints where its time goes
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        loaded = time.monotonic()
        at = centre_of(site["geometry"]["coordinates"][0])
        moves = []
        moves.append(jump(p, 14.6, at=at, bearing=45))
        assert rendered(p, "aeroway-apron") == [f["id"] for f in by("apron")]
        assert rendered(p, "aeroway-runway") == [runway["id"]]
        assert rendered(p, "aeroway-taxiway") == [f["id"] for f in by("taxiway")]
        assert rendered(p, "aeroway-runway-markings") == [runway["id"]]
        assert rendered(p, "aeroway-runway-centreline") == [runway["id"]]
        assert rendered(p, "aeroway-aircraft") != [], "a few parked aircraft"
        hidden = "(id) => { const m = window.__viewer.state.map; return m.getLayer(id).isHidden(m.getZoom()); }"
        assert p.page.evaluate(hidden, "aeroway-taxiway-line") and p.page.evaluate(hidden, "aeroway-gates")
        # Each runway number at its own end, facing an aircraft landing there.
        (a, b) = runway["geometry"]["coordinates"]
        for end, number in ((a, "14"), (b, "32")):
            moves.append(jump(p, 16, at=end, bearing=45))
            assert rendered(p, "aeroway-runway-numbers", "number") == [number]
        # Close in at the north-west pier: its gates, their refs, the taxiway centrelines.
        pier = [f for f in gates if f["properties"]["ref"].startswith("A")]
        moves.append(jump(p, 16.8, at=centre_of([g["geometry"]["coordinates"] for g in pier] + [pier[0]["geometry"]["coordinates"]]), bearing=45))
        assert rendered(p, "aeroway-gates") == sorted(f["id"] for f in pier)
        assert rendered(p, "label-gate", "ref") == sorted(f["properties"]["ref"] for f in pier)
        assert rendered(p, "aeroway-taxiway-line") != []
        moves.append(jump(p, 11.5, at=at))
        assert rendered(p, "label-airport", "name") == [], "below zoom 12 the airport takes no label"
        # Last, as the stadium's test does, so no camera move follows with the pointer resting on the map.
        moves.append(jump(p, 14.6, at=at, bearing=45))
        # The label names the airport and gives its code; hovering over it gives the passengers and the gates.
        assert rendered(p, "label-airport", "name") == [site["properties"]["name"]]
        assert rendered(p, "label-airport", "iata") == ["NIL"]
        x, y = p.js("""(() => { const map = window.__viewer.state.map;
            const f = map.queryRenderedFeatures({layers: ['label-airport']})[0];
            const at = map.project(f.geometry.coordinates); return [at.x, at.y]; })()""")
        # A loaded machine can draw the hover late: move again until the card shows, for up to 10 s.
        hovering = time.monotonic()
        for pointer in range(1, 21):
            p.page.mouse.move(x + 1, y)
            p.page.mouse.move(x, y)
            p.page.wait_for_timeout(500)
            if p.js("!document.getElementById('details').hidden"):
                break
        print(f"\nairport: page {loaded - started:.1f} s, camera {hovering - loaded:.1f} s "
              f"({', '.join(f'{m:.1f}' for m in moves)} s for each move), card after {pointer} pointer moves in "
              f"{time.monotonic() - hovering:.1f} s")
        card = p.js("document.getElementById('details-body').innerText")
        assert site["properties"]["name"] in card and "Airport, code NIL" in card
        assert "About 4,000,000 passengers a year, 11,000 a day" in card and "16 gates" in card
        p.clean(base)
    finally:
        p.close()


def test_the_data_is_asked_for_beside_the_scripts_and_read_once(base, browser):
    """The page asks for its data as soon as it is parsed, after its deferred scripts; the script reads each answer
    once; the default view's glyphs are preloaded (specs/screens/map-viewer.md#assets)."""
    page = urllib.request.urlopen(f"{base}/", timeout=30).read().decode()
    early = json.loads(re.search(r"window.__viewerEarly = \{\}; (\[[^\]]*\])", page).group(1))
    assert [u.split("?")[0] for u in early] == ["/world/map.geojson", "/world/alignments.geojson",
                                                "/viewer/buildings.geojson", "/viewer/schedule-tables.zip",
                                                "/viewer/vendor/gtfs-realtime.proto"]
    assert page.index("window.__viewerEarly") > page.rindex("<script src="), "asked for after the scripts"
    assert all(tag.endswith(" defer>") for tag in re.findall(r"<script src=[^>]*>", page)), "the scripts are deferred"
    glyphs = re.findall(r'<link rel="preload" href="([^"]+)" as="fetch" crossorigin="anonymous">', page)
    assert [u.split("?")[0] for u in glyphs] == ["/viewer/vendor/fonts/Noto%20Sans%20Medium/0-255.pbf"]
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        p.page.evaluate("new Promise((done) => { const m = window.__viewer.state.map; m.once('idle', done); m.triggerRepaint(); })")
        paths = [u[len(base):] for u in p.requests if u.startswith(base + "/")]
        for url in early:
            assert paths.count(url) == 1, (url, paths)
        assert p.js("Object.keys(window.__viewerEarly)") == [], "every early answer was taken"
        p.clean(base)
    finally:
        p.close()


FRAMES_IN = """(ms) => new Promise((done) => {
    const map = window.__viewer.state.map; let n = 0; const count = () => { n++; };
    map.on('render', count); setTimeout(() => { map.off('render', count); done(n); }, ms);
})"""


def test_a_paused_map_stops_drawing(base, browser):
    """Paused, with nothing moving, the map draws no frame: at the default view, and at the runway's 32 end, where on
    CI it drew about 10 frames a second for a minute. The vehicle layer asked for a frame every frame, and the label
    fade let placement run on for ever there."""
    site, by = airport(served_world(base))
    runway, = by("runway")
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        p.page.wait_for_function("window.__viewer.running", timeout=120000)
        p.page.evaluate("new Promise((done) => { const m = window.__viewer.state.map; m.once('idle', done); m.triggerRepaint(); })")
        assert p.page.evaluate(FRAMES_IN, 2000) == 0, "paused at the default view"
        # The airport test's moves. With labels fading, the last of them kept drawing in about one load in five locally,
        # and every time on CI: placement alternated the gate labels' copies in two tiles below their layer's minzoom.
        jump(p, 14.6, at=centre_of(site["geometry"]["coordinates"][0]), bearing=45)
        for end in runway["geometry"]["coordinates"]:
            jump(p, 16, at=end, bearing=45)
        assert p.page.evaluate(FRAMES_IN, 2000) == 0, "paused at the runway's 32 end"
        # Played, the vehicles move and the map draws them.
        p.page.click("#play-pause")
        p.page.wait_for_function("window.__viewer.time.playing && window.__viewer.updates >= 3", timeout=120000)
        assert p.page.evaluate(FRAMES_IN, 2000) > 0, "playing"
        p.clean(base)
    finally:
        p.close()


def test_the_airport_lies_under_the_parking_roads_vehicles_and_buildings(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        at = p.js("window.__viewer.state.map.getStyle().layers.map((l) => l.id)").index
        assert at("district") < at("aeroway-apron") < at("aeroway-taxiway") < at("aeroway-taxiway-line") < at("aeroway-runway")
        assert at("aeroway-runway") < at("aeroway-runway-markings") < at("aeroway-runway-centreline") < at("aeroway-runway-numbers")
        assert at("aeroway-runway-numbers") < at("parking") < at("road-casing") < at("route-bus") < at("buildings")
        assert at("buildings-world") < at("aeroway-gates") < at("label-road") < at("label-gate")
        p.clean(base)
    finally:
        p.close()


def test_the_airport_changes_no_pixel_outside_its_site(base, browser):
    """Drawing the airport moves nothing else: hiding its layers changes only pixels inside its site."""
    world = served_world(base)
    site, _ = airport(world)
    ring = site["geometry"]["coordinates"][0]
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}", width=900, height=700)
    try:
        p.updates(1)
        jump(p, 14.2, at=centre_of(ring))
        p.js("document.getElementById('panel').style.visibility = 'hidden'")
        p.page.wait_for_timeout(300)
        shots = [p.page.screenshot()]
        p.page.evaluate("""(layers) => new Promise((done) => {
            const map = window.__viewer.state.map;
            map.once('idle', () => done());
            for (const id of layers) map.setLayoutProperty(id, 'visibility', 'none');
        })""", AIRPORT_LAYERS)
        p.page.wait_for_timeout(400)
        shots.append(p.page.screenshot())
        pts = p.page.evaluate("(ring) => ring.map((c) => { const q = window.__viewer.state.map.project(c); return [q.x, q.y]; })", ring)
        changed, outside = p.page.evaluate("""async ([pngs, poly]) => {
            const load = async (b64) => {
                const img = new Image(); img.src = 'data:image/png;base64,' + b64; await img.decode();
                const c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
                const g = c.getContext('2d'); g.drawImage(img, 0, 0); return g.getImageData(0, 0, c.width, c.height);
            };
            // Inside the site's outline on screen, or within 3 pixels of it (antialiasing at its edge).
            const near = (px, py) => {
                let c = false;
                for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
                    const [xi, yi] = poly[i], [xj, yj] = poly[j];
                    if ((yi > py) !== (yj > py) && px < ((xj - xi) * (py - yi)) / (yj - yi) + xi) c = !c;
                    const dx = xj - xi, dy = yj - yi, l2 = dx * dx + dy * dy || 1;
                    const t = Math.max(0, Math.min(1, ((px - xi) * dx + (py - yi) * dy) / l2));
                    if (Math.hypot(xi + t * dx - px, yi + t * dy - py) <= 3) return true;
                }
                return c;
            };
            const [x, y] = [await load(pngs[0]), await load(pngs[1])];
            let changed = 0; const outside = [];
            for (let i = 0; i < x.data.length; i += 4) {
                const d = Math.abs(x.data[i] - y.data[i]) + Math.abs(x.data[i + 1] - y.data[i + 1]) + Math.abs(x.data[i + 2] - y.data[i + 2]);
                if (d < 6) continue;
                changed++;
                const px = (i / 4) % x.width, py = Math.floor(i / 4 / x.width);
                if (!near(px, py) && outside.length < 10) outside.push([px, py]);
            }
            return [changed, outside];
        }""", [[base64.b64encode(s).decode() for s in shots], pts])
        assert changed > 0, "the airport draws something"
        assert outside == [], outside
    finally:
        p.close()


# The four 4th streets, inside the old ring and outside it (specs/world/streets.md, decision 6 of the traffic design).
FOURTH_STREETS = [("West 4th Avenue", -0.00719, 0), ("West 4th Avenue", -0.00719, 0.0108),
                  ("East 4th Avenue", 0.00719, 0), ("East 4th Avenue", 0.00719, -0.0108),
                  ("North 4th Street", 0, 0.00719), ("North 4th Street", 0.0108, 0.00719),
                  ("South 4th Street", 0, -0.00719), ("South 4th Street", -0.0108, -0.00719)]


def test_the_4th_streets_are_drawn_secondary_end_to_end_with_their_names(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0300}#16/0/0/0/0")
    try:
        labelled = set()
        for name, lon, lat in FOURTH_STREETS:
            got = p.page.evaluate("""([lon, lat]) => new Promise((done) => {
                const map = window.__viewer.state.map;
                map.once('idle', () => {
                    const at = map.project([lon, lat]);
                    const box = [[at.x - 30, at.y - 30], [at.x + 30, at.y + 30]];
                    const names = (layers) => [...new Set(map.queryRenderedFeatures(box, { layers })
                        .map((f) => `${f.properties.name}|${f.properties.highway}`))];
                    done({ road: names(['road']), grid: names(['road-grid']),
                           labels: [...new Set(map.queryRenderedFeatures({ layers: ['label-road'] }).map((f) => f.properties.name))] });
                });
                map.jumpTo({ center: [lon, lat], zoom: 16, bearing: 0, pitch: 0 });
            })""", [lon, lat])
            assert f"{name}|secondary" in got["road"], (name, lon, lat, got)
            assert not any(g.startswith(f"{name}|") for g in got["grid"]), (name, lon, lat, got)
            labelled |= set(got["labels"])
        # A line label is placed where it fits, so each street is named in at least one of its two views.
        assert {name for name, _, _ in FOURTH_STREETS} <= labelled, labelled
        p.clean(base)
    finally:
        p.close()


def test_vehicles_move_between_updates_at_a_multiple(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}&speed=60")
    try:
        p.updates(3)
        before = p.js("window.__viewer.state.fleet.check(performance.now()) && window.__viewer.state.fleet.snapshot()")
        p.page.wait_for_timeout(400)
        after = p.js("window.__viewer.state.fleet.check(performance.now()) && window.__viewer.state.fleet.snapshot()")
        same = {v["id"]: v for v in before}
        moved = [v for v in after if v["id"] in same and abs(v["s"] - same[v["id"]]["s"]) > 0.5]
        assert len(moved) > len(after) // 3, f"only {len(moved)} of {len(after)} vehicles moved"
        check = p.js("window.__viewer.state.fleet.check(performance.now())")
        assert check["aheadOfLatestUpdate"] == 0 and check["behindPreviousDrawn"] == 0
        assert check["fasterThanBound"] == 0
        assert check["maxOffShapeM"] < 0.5
        frames = p.js("window.__viewer.frameMs.slice(5)")
        print(f"\nmedian frame time on this machine (software WebGL, a floor only): "
              f"{statistics.median(frames):.0f} ms over {len(frames)} frames")
        p.clean(base)
    finally:
        p.close()


def test_the_motion_rule_holds_through_a_detour(base, browser):
    # Route 7 bus #2 runs its detour on East 6th Avenue from 10:01:33 to 10:09:01 on 2026-12-17. The viewer slides
    # it along its detour's modified shape, read from the trip updates feed, so it is drawn on the street it is
    # reported on. The motion rule holds: every vehicle on its shape, never ahead of its newest update, never back,
    # never too fast, and no jump as the bus leaves its route and rejoins it.
    modified = modified_shape(base, DETOUR_MOMENT)
    p = Page(browser, f"{base}/?at=2026-12-17T10:01:00Z&speed=20")
    try:
        p.updates(3)
        p.js("window.__viewer.state.fleet.check(performance.now())")
        p.js(SAMPLER)
        seen, off, worst = 0, 0.0, None
        for _ in range(12):
            p.page.wait_for_timeout(500)
            check = p.js("window.__viewer.state.fleet.check(performance.now())")
            assert check["aheadOfLatestUpdate"] == 0 and check["behindPreviousDrawn"] == 0
            assert check["fasterThanBound"] == 0 and check["maxOffShapeM"] < 0.5
            # What is drawn for the bus, and why: its reported position, its shape, whether it is off every known path,
            # and the viewer's trip updates state, so a failure on a busy machine names its cause.
            bus = p.js("""(() => { const st = window.__viewer.state, f = st.fleet, D = st.disruptions;
              return f.snapshot().map((x, i) => ({ ...x, v: f.list[i] })).filter((x) => x.id === '%s'
                && x.trip === 'route/bus-7/weekday/0/094500').map((x) => ({ lon: x.lon, lat: x.lat, s: x.s,
                  free: Boolean(x.v.free), detourShape: x.v.shape !== st.schedule.shapes.get(x.v.trip.shape),
                  reported: [x.v.vp.position.longitude, x.v.vp.position.latitude], feedT: x.v.feedT, tCur: f.tCur,
                  tuTrouble: D.trouble['trip-updates'], tuAt: D.tuAt, updates: f.updates })); })()""" % DETOUR_BUS)
            seen += len(bus)
            for b in bus:
                d = distance_to_line(modified, b["lon"], b["lat"])
                if d > off:
                    off, worst = d, b
        assert seen == 12
        assert off < 2, f"the detoured bus was drawn {off:.1f} m off its detour: {worst}"
        w = p.js("window.__jumps")
        assert w["jumps"] == [] and w["ahead"] == 0 and w["behind"] == 0 and w["fast"] == 0, w
        p.clean(base)
    finally:
        p.close()


R1_INBOUND = "line/rail-r1/weekday/1/074000"   # Headway Heights to Origin Terminal, via Farebox Lane
R1_VEHICLE = "rail/202"                          # the unit of its block, line/rail-r1/weekday/2, on 2027-03-01,
                                                 # which turns around onto the 08:00 outbound
FAREBOX_LANE_M = 4428.8                          # Farebox Lane's shape_dist_traveled on that trip

# One update of a second Fleet, from the feed at a fixed moment, as the page would take it at real time `now`.
REPLAY = """async ([at, now]) => {
  const st = window.__viewer.state;
  const r = await fetch(`/gtfs-rt/vehicle-positions?at=${at}`);
  const feed = FeedMessage.toObject(FeedMessage.decode(new Uint8Array(await r.arrayBuffer())),
                                    { longs: Number, enums: String, defaults: false });
  if (!window.__replay) window.__replay = new Fleet(st.schedule);
  window.__replay.ingest(feed, now);
}"""

# One vehicle as drawn at real time `now`, with its distance from the Headway Line.
DRAWN = """([id, now]) => {
  const f = window.__replay || window.__viewer.state.fleet;
  f.interpolate(now);
  const i = f.list.findIndex((v) => v.id === id);
  if (i < 0) return null;
  const v = f.list[i], lon = f.positions[i * 2], lat = f.positions[i * 2 + 1];
  const sch = window.__viewer.state.schedule;
  const line = sch.shapes.get(sch.trips.get('%s').shape);
  return { trip: v.trip ? v.trip.id : null, s: v.drawnS, len: v.shape.length, off: distanceToShape(line, lon, lat), lon, lat };
}""" % R1_INBOUND


def test_a_train_runs_all_the_way_into_origin_terminal_at_a_multiple(base, browser):
    """At 60 times a train coming in from Farebox Lane is drawn on the line all the way into Origin
    Terminal, then held there on its next trip (specs/screens/map-viewer.md, a vehicle that finishes a trip)."""
    p = Page(browser, f"{base}/?at=2027-03-01T07:40:00Z&speed=60")
    try:
        p.updates(2)
        samples, deadline = [], time.monotonic() + 30
        while time.monotonic() < deadline:
            samples.append(p.page.evaluate(DRAWN, [R1_VEHICLE, p.js("performance.now()")]))
            if len([s for s in samples if s and s["trip"] != R1_INBOUND]) > 20:
                break
            p.page.wait_for_timeout(100)
        assert all(s is not None for s in samples), "the train left the drawing while it was in the feed"
        inbound = [s for s in samples if s["trip"] == R1_INBOUND]
        after = [s for s in samples if s["trip"] != R1_INBOUND]
        assert inbound and inbound[0]["s"] < FAREBOX_LANE_M, "the page loaded too late to see the train leave Farebox Lane"
        assert after, "the train never reached Origin Terminal"
        assert max(s["off"] for s in samples) < 1, "the train was drawn off the line"
        assert all(b["s"] >= a["s"] - 1e-6 for a, b in zip(inbound, inbound[1:])), "the train went backwards"
        # Sampled every 100 ms, about 6 simulated seconds: the last sample on the inbound trip is near the end.
        short = inbound[-1]["len"] - inbound[-1]["s"]
        assert short < 200, f"the train was last drawn {short:.0f} m short of Origin Terminal"
        held = after[0]
        assert all(math.hypot(s["lon"] - held["lon"], s["lat"] - held["lat"]) * 111320 < 1 for s in after)
        p.clean(base)
    finally:
        p.close()


def test_a_train_finishes_its_trip_before_it_takes_the_next(base, browser):
    """The same arrival replayed one update a simulated minute, as at 60 times, read at exact fractions of
    each interval: the train reaches the end of the inbound shape before it is drawn on the outbound one."""
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}&speed=60")
    try:
        p.updates(1)
        seen, now = [], 0
        for minute in range(46, 56):
            now += 1000
            p.page.evaluate(REPLAY, [f"2027-03-01T07:{minute:02d}:00Z", now])
            for f in (0, 0.25, 0.5, 0.75, 1):
                d = p.page.evaluate(DRAWN, [R1_VEHICLE, now + 1000 * f])
                assert d is not None, f"the train is not drawn at 07:{minute}"
                assert d["off"] < 1, f"the train is drawn {d['off']:.1f} m off the line"
                seen.append(d)
        inbound = [d for d in seen if d["trip"] == R1_INBOUND]
        outbound = [d for d in seen if d["trip"] != R1_INBOUND]
        assert inbound and outbound
        assert inbound[0]["s"] < FAREBOX_LANE_M
        assert all(b["s"] >= a["s"] - 1e-6 for a, b in zip(inbound, inbound[1:]))
        assert inbound[-1]["len"] - inbound[-1]["s"] < 1, "the train did not reach the end of its trip"
        end = inbound[-1]
        assert all(d["s"] < 1 and math.hypot(d["lon"] - end["lon"], d["lat"] - end["lat"]) * 111320 < 1
                   for d in outbound), "the train is not held at Origin Terminal"
        p.clean(base)
    finally:
        p.close()


# Drive a fresh Fleet with real feed snapshots arriving at given real times, and sample the drawing every
# `stepMs` of real time. Each event is [at, arrivalMs]. Returns what the motion rule is checked against.
#
# The bound is computed from the feed alone, not from the Fleet: for each vehicle, the fastest it travels
# along its shape between two consecutive snapshots (into the terminal on its old trip's shape when its trip
# changes in place), times twice the page's speed (specs/screens/map-viewer.md, the bound).
DRIVE = """async ([events, stepMs, tailMs, withDetours]) => {
  const sch = window.__viewer.state.schedule;
  const feeds = [];
  for (const [at, arrival] of events) {
    const r = await fetch(`/gtfs-rt/vehicle-positions?at=${at}`);
    const feed = FeedMessage.toObject(FeedMessage.decode(new Uint8Array(await r.arrayBuffer())),
                                      { longs: Number, enums: String, defaults: false });
    feeds.push([feed, arrival]);
  }
  // The feed's own pace, per vehicle.
  const vmax = new Map(), feedAt = new Map();
  for (const [feed] of feeds) {
    const t = Number(feed.header.timestamp);
    for (const e of feed.entity || []) {
      const vp = e.vehicle, trip = sch.trips.get(vp.trip.tripId), shape = sch.shapes.get(trip.shape);
      const id = vp.vehicle.id, lon = vp.position.longitude, lat = vp.position.latitude;
      const p = feedAt.get(id);
      let s = projectForward(shape, lon, lat, 0);
      if (p && p.trip === trip) s = projectForward(shape, lon, lat, p.s);
      if (p) {
        let along = null;
        if (p.trip === trip) along = s - p.s;
        else if (onRestOfShape(p.shape, lon, lat, p.s)) along = projectForward(p.shape, lon, lat, p.s) - p.s;
        if (along !== null) vmax.set(id, Math.max(vmax.get(id) || 0, along / (t - p.t)));
      }
      feedAt.set(id, { trip, shape, s, t });
    }
  }
  const f = new Fleet(sch, SPEED, withDetours ? window.__viewer.state.disruptions : null);
  const out = { samples: 0, overBound: [], backward: [], maxOffM: 0, changes: [], drawnTimes: [], timeBackward: 0 };
  let k = 0, prev = new Map(), prevD = -Infinity;
  const end = feeds[feeds.length - 1][1] + tailMs;
  for (let now = feeds[0][1]; now <= end; now += stepMs) {
    while (k < feeds.length && feeds[k][1] <= now) { f.ingest(feeds[k][0], feeds[k][1]); k++; }
    f.interpolate(now);
    const D = f.drawnTime(now);
    if (D < prevD - 1e-9) out.timeBackward++;
    prevD = D;
    out.drawnTimes.push([now, D]);
    const cur = new Map();
    f.list.forEach((v, i) => {
      const lon = f.positions[i * 2], lat = f.positions[i * 2 + 1];
      const d = { trip: v.trip.id, shape: v.shape, s: v.drawnS, lon, lat, mode: v.route ? v.route.mode : 'bus' };
      out.maxOffM = Math.max(out.maxOffM, distanceToShape(v.shape, lon, lat));
      const p = prev.get(v.id);
      if (p) {
        const moved = Math.hypot(lon - p.lon, lat - p.lat) * 111320;
        const bound = 2 * SPEED * (vmax.get(v.id) || 0) * stepMs / 1000 + 0.5;
        if (moved > bound) out.overBound.push({ id: v.id, now, moved, bound, from: p.trip, to: d.trip });
        if (p.trip === d.trip && v.drawnS < p.s - 1e-6) out.backward.push({ id: v.id, now, from: p.s, to: v.drawnS });
        if (p.trip !== d.trip) out.changes.push({ id: v.id, now, from: p.trip, to: d.trip, mode: d.mode, moved,
                                                  short: p.shape.length - p.s });
      }
      cur.set(v.id, d);
    });
    prev = cur;
    out.samples++;
  }
  out.final = f.list.map((v, i) => ({ id: v.id, trip: v.trip.id, lon: f.positions[i * 2], lat: f.positions[i * 2 + 1],
                                      feedLon: v.vp.position.longitude, feedLat: v.vp.position.latitude }));
  out.overBoundCount = out.overBound.length;
  out.overBound = out.overBound.slice(0, 10);
  out.backwardCount = out.backward.length;
  out.backward = out.backward.slice(0, 10);
  return out;
}"""

UNEVEN_S = [0.3, 1.4, 0.6, 1.9, 0.2, 1.6]   # arrival spacings, repeated; one second on average, as at 60 times


def minute(m):
    return f"2027-03-01T{7 + m // 60:02d}:{m % 60:02d}:00Z"


def epoch(m):
    return int(datetime.fromisoformat(minute(m).replace("Z", "+00:00")).timestamp())


def arrivals(minutes, spacings_s):
    events, now = [], 1000.0
    for i, m in enumerate(minutes):
        events.append([minute(m), now])
        now += 1000 * spacings_s[i % len(spacings_s)]
    return events


def assert_motion_rule(out):
    assert out["overBoundCount"] == 0, f"{out['overBoundCount']} jumps beyond the bound, e.g. {out['overBound']}"
    assert out["backwardCount"] == 0, f"{out['backwardCount']} moves backward, e.g. {out['backward']}"
    assert out["timeBackward"] == 0, "the drawn time ran backward"
    assert out["maxOffM"] < 0.5


def test_vehicles_never_jump_when_updates_arrive_unevenly(base, browser):
    """Real snapshots a simulated minute apart, as at 60 times, arriving 0.2 to 1.9 s apart, sampled every
    20 ms: no vehicle moves further than the bound between samples or backward along its shape, and every
    vehicle that changes trip in place, among them two Headway Line trains into Origin Terminal and buses at
    their terminals, is drawn at the end of its old trip before it is drawn on the next."""
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}&speed=60")
    try:
        p.updates(1)
        out = p.page.evaluate(DRIVE, [arrivals(range(44, 67), UNEVEN_S), 20, 3000])
        assert_motion_rule(out)
        changes = out["changes"]
        into_origin = [c for c in changes if "/rail-r1/weekday/1/" in c["from"]]
        buses = [c for c in changes if c["mode"] == "bus"]
        assert len(into_origin) >= 2 and len(buses) >= 1, changes
        late = [c for c in changes if c["short"] > 3 or c["moved"] > 3]
        assert late == [], f"drawn on the next trip before the end of the last: {late}"
        p.clean(base)
    finally:
        p.close()


def test_a_missed_update_slides_and_never_jumps(base, browser):
    """Updates a second apart with three missing: the vehicles reach the last update and wait, then catch up
    within the bound when the next arrives (specs/screens/map-viewer.md, missed)."""
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}&speed=60")
    try:
        p.updates(1)
        events = [[minute(m), 1000.0 * (m - 49)] for m in range(50, 64) if m not in (54, 58, 59)]
        out = p.page.evaluate(DRIVE, [events, 20, 4000])
        assert_motion_rule(out)
        t53 = epoch(53)   # the last update before the first missed one
        waiting = [d for now, d in out["drawnTimes"] if 4000 <= now < 6000]
        assert max(waiting) <= t53 + 1e-6, "the drawn time passed the newest update"
        assert waiting[-1] == pytest.approx(t53), "the vehicles did not reach the last update while waiting"
        # Caught up by the end: about one interval behind the newest update again.
        assert out["drawnTimes"][-1][1] >= epoch(63) - 90
        p.clean(base)
    finally:
        p.close()


def test_a_long_gap_draws_every_vehicle_at_once(base, browser):
    """A tab hidden for 30 s at 60 times: the next update is 18 minutes ahead, more than four intervals, so
    every vehicle is drawn at its newest position at once (specs/screens/map-viewer.md, a long gap)."""
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}&speed=60")
    try:
        p.updates(1)
        events = [[minute(50), 1000.0], [minute(51), 2000.0], [minute(52), 3000.0], [minute(70), 33000.0]]
        out = p.page.evaluate(DRIVE, [events, 20, 0])
        t52, t70 = epoch(52), epoch(70)
        assert max(d for now, d in out["drawnTimes"] if now < 33000) <= t52 + 1e-6
        assert out["drawnTimes"][-1][1] == pytest.approx(t70)
        assert out["timeBackward"] == 0
        off = [v for v in out["final"]
               if math.hypot(v["lon"] - v["feedLon"], v["lat"] - v["feedLat"]) * 111320 > 1]
        assert off == [], f"not drawn at the newest position after a long gap: {off[:5]}"
        p.clean(base)
    finally:
        p.close()


# Counts, in the page, each frame where a vehicle is drawn further from the last frame than it could travel,
# by the measure of the reported bug (over 150 m at over 3,000 m per real second), and what Fleet.check finds.
SAMPLER = """() => {
  const st = window.__viewer.state;
  const w = window.__jumps = { frames: 0, jumps: [], rail: 0, ahead: 0, behind: 0, fast: 0 };
  let last = new Map();
  const frame = () => {
    const f = st.fleet, now = performance.now();
    const c = f.check(now);
    w.ahead += c.aheadOfLatestUpdate; w.behind += c.behindPreviousDrawn; w.fast += c.fasterThanBound;
    const cur = new Map();
    f.list.forEach((v, i) => {
      const lon = f.positions[i * 2], lat = f.positions[i * 2 + 1];
      const p = last.get(v.id);
      if (p) {
        const d = Math.hypot(lon - p[0], lat - p[1]) * 111320, dt = (now - p[2]) / 1000;
        if (d > 150 && d / dt > 3000) w.jumps.push({ id: v.id, d, dt, mode: v.route ? v.route.mode : 'bus' });
      }
      if (v.route && v.route.mode === 'rail') w.rail++;
      cur.set(v.id, [lon, lat, now]);
    });
    last = cur;
    w.frames++;
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
}"""


def test_no_vehicle_jumps_when_feed_responses_take_uneven_times(base, browser):
    """The page at 60 times with each feed response held a seeded random 0.1 to 0.9 s, as over a real network:
    no vehicle jumps in 30 s, and Fleet.check finds nothing ahead, behind or too fast."""
    rng = random.Random(29)
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}&speed=60")
    try:
        def slow(route):
            time.sleep(rng.uniform(0.1, 0.9))
            route.continue_()
        p.page.route("**/gtfs-rt/vehicle-positions*", slow)
        p.updates(2)
        p.js(SAMPLER)
        p.page.wait_for_timeout(30000)
        w = p.js("window.__jumps")
        rail_jumps = [j for j in w["jumps"] if j["mode"] == "rail"]
        print(f"\n{w['frames']} frames sampled, {p.js('window.__viewer.updates')} updates, "
              f"{len(w['jumps'])} jumps ({len(rail_jumps)} rail)")
        assert w["frames"] > 30 and w["rail"] > 0
        assert rail_jumps == [], rail_jumps[:10]
        assert w["jumps"] == [], w["jumps"][:10]
        assert w["ahead"] == 0 and w["behind"] == 0 and w["fast"] == 0, w
        p.clean(base)
    finally:
        p.close()


def test_no_vehicle_jumps_through_cancellations_and_a_skipped_stop(base, browser):
    """Realistic on 2026-12-15 from 12:10 at 60 times for 30 s: route 3 trips are cancelled, so their buses
    stay parked, and Epsilon Line trains pass Bridgehead without stopping. No vehicle jumps, and Fleet.check
    finds nothing ahead, behind or too fast (specs/behaviors/disruption.md#cancellations)."""
    p = Page(browser, f"{base}/?at=2026-12-15T12:10:00Z&speed=60")
    try:
        p.updates(2)
        p.js(SAMPLER)
        p.page.wait_for_timeout(30000)
        w = p.js("window.__jumps")
        assert w["frames"] > 30 and w["rail"] > 0
        assert w["jumps"] == [], w["jumps"][:10]
        assert w["ahead"] == 0 and w["behind"] == 0 and w["fast"] == 0, w
        p.clean(base)
    finally:
        p.close()


# Disruptions in the viewer (specs/screens/map-viewer.md#disruptions), under `realistic`, the default profile.

DETOUR_MOMENT = "2026-12-17T10:05:00Z"        # route 7 detoured, route 3 trips cancelled, Bridgehead closed
CANCEL_MOMENT = "2026-12-15T12:20:00Z"        # route 3 trips cancelled, Bridgehead closed
EVENING_MOMENT = "2026-12-14T22:00:00Z"       # after the slow zone's evening window: no alert in force
SLOW_ZONE_MOMENT = "2026-12-14T17:00:00Z"     # a weekday peak inside the R1 slow zone
DETOUR_ID = "bus-7-east-4th-closure/0"
DETOUR_ALERT = "bus-7-east-4th-closure-alert"
DETOUR_BUS, DETOUR_TRIP = "bus/1030", "route/bus-7/weekday/0/094500"   # the unit of route/bus-7/weekday/2 on 2026-12-17
TEMP_BUS = "bus/1028"                         # the unit of route/bus-7/weekday/3 on 2027-01-06


def test_the_vehicles_named_here_are_the_units_of_their_blocks():
    """The unit ids above, from the fleet's assignment (specs/behaviors/non-revenue.md#fleet-numbers-in-the-realtime-feeds)."""
    from null_island import fleet, schedule, world
    w = world.load(REPO)
    f = fleet.build(w, schedule.build(w))
    assert f.assign("20270301")["line/rail-r1/weekday/2"] == R1_VEHICLE
    assert f.assign("20261217")["route/bus-7/weekday/2"] == DETOUR_BUS
    assert f.assign("20270106")["route/bus-7/weekday/3"] == TEMP_BUS


def feed_json(base, kind, at, prefix=""):
    with urllib.request.urlopen(f"{base}{prefix}/gtfs-rt/{kind}?at={at}&format=json", timeout=30) as r:
        return json.load(r)


def decode_polyline(text, precision=5):
    """Google's polyline algorithm, written apart from the viewer's, to check it: [(lon, lat), ...]."""
    out, i, lat, lon, factor = [], 0, 0, 0, 10 ** precision
    while i < len(text):
        deltas = []
        for _ in range(2):
            shift = result = 0
            while True:
                b = ord(text[i]) - 63
                i += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            deltas.append(~(result >> 1) if result & 1 else result >> 1)
        lat += deltas[0]
        lon += deltas[1]
        out.append((lon / factor, lat / factor))
    return out


def modified_shape(base, at):
    """The route 7 detour's modified shape, from the Shape entity of the trip updates feed at `at`."""
    shapes = [e["shape"] for e in feed_json(base, "trip-updates", at).get("entity", []) if "shape" in e]
    assert len(shapes) == 1, shapes
    return decode_polyline(shapes[0]["encoded_polyline"])


def distance_to_line(points, lon, lat):
    """Metres from (lon, lat) to a polyline, by the distance rule (planar, 111,320 m per degree)."""
    best = math.inf
    px, py = lon * 111320, lat * 111320
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        ax, ay, bx, by = x0 * 111320, y0 * 111320, x1 * 111320, y1 * 111320
        dx, dy = bx - ax, by - ay
        len2 = dx * dx + dy * dy
        t = 0 if len2 == 0 else min(1, max(0, ((px - ax) * dx + (py - ay) * dy) / len2))
        best = min(best, math.hypot(ax + dx * t - px, ay + dy * t - py))
    return best


def badge(p):
    """The alerts badge: its count, whether it shows, and the control's accessible name."""
    return p.js("""(() => { const c = document.getElementById('alerts-count'), b = document.getElementById('alerts-toggle');
                  return { n: window.__viewer.alerts.count, text: c.textContent, shown: getComputedStyle(c).visibility === 'visible',
                           label: b.getAttribute('aria-label'), width: b.getBoundingClientRect().width }; })()""")


def ready(p):
    """Wait until the first poll has drawn, with its trip updates and alerts read."""
    p.updates(1)
    p.page.wait_for_function("window.__viewer.alerts && window.__viewer.drawn !== undefined", timeout=60000)


# A fresh Fleet driven with real snapshots of the positions feed arriving at given real times, with or without
# the page's disruptions (so with or without detour shapes), sampled every `stepMs`. For one vehicle it measures
# how far the drawn position is from the feed's: at each update, when the drawn time reaches it, from that
# update's reported position; between updates, from the detour's modified shape, the street the feed has it on.
# `toggle` takes the disruptions away for the updates whose indexes it lists: a detour read late, or taken out.
DETOUR_DRIVE = """async ([events, speed, stepMs, withDetours, vehicle, trip, shapePts, toggle]) => {
  const st = window.__viewer.state;
  const feeds = [];
  for (const [at, arrival] of events) {
    const r = await fetch(`/gtfs-rt/vehicle-positions?at=${at}`);
    feeds.push([FeedMessage.toObject(FeedMessage.decode(new Uint8Array(await r.arrayBuffer())),
                                     { longs: Number, enums: String, defaults: false }), arrival]);
  }
  const street = makeShape(shapePts);
  const f = new Fleet(st.schedule, speed, withDetours ? st.disruptions : null);
  const out = { atUpdate: 0, between: 0, samples: 0, onTrip: 0, ahead: 0, behind: 0, fast: 0, offShape: 0, offPath: 0, jumps: [] };
  const pos = () => { const i = f.list.findIndex((v) => v.id === vehicle); return i < 0 ? null
    : { trip: f.list[i].trip.id, lon: f.positions[i * 2], lat: f.positions[i * 2 + 1], vp: f.list[i].vp }; };
  let k = 0, last = null;
  const end = feeds[feeds.length - 1][1] + 2000;
  for (let now = feeds[0][1]; now <= end; now += stepMs) {
    while (k < feeds.length && feeds[k][1] <= now) {
      if (toggle) f.paths = toggle.includes(k) ? null : st.disruptions;
      f.ingest(feeds[k][0], feeds[k][1]);
      // Where the vehicle is drawn when the drawn time reaches this update, against where the feed reports it.
      f.interpolate(feeds[k][1] + 1e9);
      const at = pos();
      if (at && at.trip === trip) {
        const d = Math.hypot(at.lon - at.vp.position.longitude, at.lat - at.vp.position.latitude) * 111320;
        out.atUpdate = Math.max(out.atUpdate, d);
      }
      k++;
    }
    const c = f.check(now);
    out.ahead += c.aheadOfLatestUpdate; out.behind += c.behindPreviousDrawn; out.fast += c.fasterThanBound;
    out.offShape = Math.max(out.offShape, c.maxOffShapeM);
    out.offPath = Math.max(out.offPath, c.offPath);
    const at = pos();
    if (at && at.trip === trip) {
      out.onTrip++;
      out.between = Math.max(out.between, distanceToShape(street, at.lon, at.lat));
      if (last && last.trip === trip) {
        const moved = Math.hypot(at.lon - last.lon, at.lat - last.lat) * 111320;
        // A bus at 15 m/s, drawn at most twice as fast as the feed moves it, at the page's speed.
        if (moved > 2 * 15 * speed * stepMs / 1000) out.jumps.push({ now, moved });
      }
    }
    last = at;
    out.samples++;
  }
  return out;
}"""


def detour_events(first_s, last_s, every_s):
    """Snapshots of 2026-12-17 every `every_s` simulated seconds, one a real second apart, as the page polls."""
    events, now = [], 1000.0
    for t in range(first_s, last_s + 1, every_s):
        events.append([f"2026-12-17T{t // 3600:02d}:{t // 60 % 60:02d}:{t % 60:02d}Z", now])
        now += 1000
    return events


@pytest.mark.parametrize("speed, every_s", [(10, 10), (60, 60)])
def test_a_detoured_bus_is_drawn_where_the_feed_puts_it(base, browser, speed, every_s):
    """Route 7 bus #2 through its detour, 09:59 to 10:11, as the page draws it at 10 and at 60 times. Drawn on its
    scheduled shape it is about 400 m from its feed position on East 6th Avenue; drawn on its detour's modified
    shape it is within the polyline's rounding (specs/screens/map-viewer.md#vehicles, a trip's shape)."""
    street = modified_shape(base, DETOUR_MOMENT)
    events = detour_events(9 * 3600 + 59 * 60, 10 * 3600 + 11 * 60, every_s)
    p = Page(browser, f"{base}/?at={DETOUR_MOMENT}")
    try:
        ready(p)
        args = [events, speed, 20, True, DETOUR_BUS, DETOUR_TRIP, street, None]
        after = p.page.evaluate(DETOUR_DRIVE, args)
        before = p.page.evaluate(DETOUR_DRIVE, args[:3] + [False] + args[4:])
        print(f"\n{speed}x: drawn against feed position at updates {before['atUpdate']:.1f} m before, "
              f"{after['atUpdate']:.2f} m after; from the detour street between updates {before['between']:.1f} m "
              f"before, {after['between']:.2f} m after; {after['samples']} samples")
        # Without the detour's shape the bus is off every path the viewer knows. It used to be projected onto its
        # scheduled shape, about 400 m from where the feed puts it; it is drawn where reported instead.
        # Within 3 m of its route, as where the detour turns off, it stays on its route, so never more than 3 m out.
        assert before["offPath"] == 1 and before["atUpdate"] < 3 and before["between"] < 1.5, before
        assert after["offPath"] == 0
        assert after["onTrip"] > 100
        assert after["atUpdate"] < 1.5 and after["between"] < 1.5
        assert after["jumps"] == [], after["jumps"][:5]
        assert after["ahead"] == 0 and after["behind"] == 0 and after["fast"] == 0 and after["offShape"] < 0.5, after
        p.clean(base)
    finally:
        p.close()


def test_a_detour_read_late_or_taken_out_never_makes_a_bus_jump(base, browser):
    """The detour's shape missing from the first three updates (read late: the bus is still before the point where
    it leaves its route) and from the last three (taken out: it has rejoined): the bus carries on from where it is
    drawn, with no jump, and is on its detour in between (specs/screens/map-viewer.md#vehicles)."""
    street = modified_shape(base, DETOUR_MOMENT)
    events = detour_events(9 * 3600 + 59 * 60, 10 * 3600 + 13 * 60, 60)
    n = len(events)
    p = Page(browser, f"{base}/?at={DETOUR_MOMENT}")
    try:
        ready(p)
        out = p.page.evaluate(DETOUR_DRIVE, [events, 60, 20, True, DETOUR_BUS, DETOUR_TRIP, street, [0, 1, 2, n - 3, n - 2, n - 1]])
        assert out["onTrip"] > 100 and out["jumps"] == [], out["jumps"][:5]
        assert out["between"] < 1.5, out
        assert out["ahead"] == 0 and out["behind"] == 0 and out["fast"] == 0 and out["offShape"] < 0.5, out
        p.clean(base)
    finally:
        p.close()


def test_the_detour_is_drawn_from_its_first_service_date(base, browser):
    """Across midnight into 2026-12-16, the detour's first service date: paused at 23:59 there is no detour line
    and no closed stretch; a step to 00:00 draws them and marks its stops not served; a step back takes them away.
    Played at 60 times across the edge, the route 7 bus still on its 2026-12-15 trip stays on its scheduled shape
    and nothing jumps."""
    p = Page(browser, f"{base}/?at=2026-12-15T23:59:00Z&resume=60")
    try:
        ready(p)
        settle(p)
        assert p.js("window.__viewer.drawn.detours") == []
        assert p.js("window.__viewer.drawn.closed") == 0
        p.page.click("#step-forward")
        settle(p)
        p.page.wait_for_function(f"window.__viewer.drawn.detours.includes('{DETOUR_ID}')", timeout=10000)
        assert {"stop/bus-0090", "stop/bus-0091"} <= set(p.js("window.__viewer.drawn.notServed"))
        assert p.js("window.__viewer.drawn.closed") == 1
        p.page.click("#step-back")
        settle(p)
        p.page.wait_for_function("window.__viewer.drawn.detours.length === 0", timeout=10000)
        p.clean(base)
    finally:
        p.close()
    # Played at 60 times across the edge, replayed one update a simulated minute with the detours of 2026-12-16
    # read: nothing jumps, and the route 7 bus still on its 2026-12-15 trip stays on its scheduled shape.
    p = Page(browser, f"{base}/?at=2026-12-16T00:01:00Z&speed=60")
    try:
        ready(p)
        assert p.js("window.__viewer.drawn.detours") == [DETOUR_ID]
        events = [[f"2026-12-{15 + (m >= 3):02d}T{(23 if m < 3 else 0):02d}:{(57 + m) % 60:02d}:00Z", 1000.0 * (m + 1)]
                  for m in range(9)]
        out = p.page.evaluate(DRIVE, [events, 20, 2000, True])
        assert_motion_rule(out)
        late = p.js("window.__viewer.state.fleet.list.filter((v) => v.trip && v.trip.id.startsWith('route/bus-7/'))"
                    ".map((v) => [v.vp.trip.startDate, v.shape === window.__viewer.state.schedule.shapes.get(v.trip.shape)])")
        assert late and all(on_sched for date, on_sched in late if date == "20261215"), late
        p.clean(base)
    finally:
        p.close()


def epoch_of(at):
    return int(datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp())


@pytest.mark.parametrize("at, prefix, expected", [
    (DETOUR_MOMENT, "", ["bus-3-operator-shortage-alert", DETOUR_ALERT, "r2-bridgehead-closure-alert"]),
    (CANCEL_MOMENT, "", ["bus-3-operator-shortage-alert", "r2-bridgehead-closure-alert"]),
    (EVENING_MOMENT, "", []),
    (SLOW_ZONE_MOMENT, "", ["r1-slow-zone-alert"]),
    (DETOUR_MOMENT, "/p/baseline", []),
])
def test_the_alerts_badge_counts_the_alerts_in_force(base, browser, at, prefix, expected):
    """The badge counts the alerts in force at the drawn time, from their active periods, not every alert the
    feed lists: at 22:00 the slow zone alert is in the feed for the next peak but not in force."""
    listed = [e["id"] for e in feed_json(base, "alerts", at, prefix).get("entity", [])]
    p = Page(browser, f"{base}{prefix}/?at={at}")
    try:
        ready(p)
        b = badge(p)
        assert p.js("window.__viewer.alerts.ids") == expected
        assert b["n"] == len(expected) and b["shown"] == bool(expected)
        assert b["label"] == (f"Alerts, {len(expected)} in force" if expected else "Alerts, none in force")
        if prefix:
            assert listed == [] and p.js("window.__viewer.drawn.detours") == [] and p.js("window.__viewer.drawn.notServed") == []
            p.page.click("#alerts-toggle")
            assert p.js("document.getElementById('alerts').textContent") == "No alerts in force at this time."
        if at == EVENING_MOMENT:
            assert "r1-slow-zone-alert" in listed
        p.clean(base)
    finally:
        p.close()


def test_the_alerts_list_reads_the_real_alerts(base, browser):
    p = Page(browser, f"{base}/?at={DETOUR_MOMENT}")
    try:
        ready(p)
        toggle = p.page.locator("#alerts-toggle")
        assert toggle.get_attribute("aria-expanded") == "false"
        toggle.click()
        assert toggle.get_attribute("aria-expanded") == "true"
        items = p.js("[...document.querySelectorAll('#alerts li.alert')].map((li) => ({ id: li.dataset.id,"
                     " text: li.innerText, chips: [...li.querySelectorAll('.alert-head .badge')].map((c) => c.textContent) }))")
        assert [i["id"] for i in items] == ["bus-3-operator-shortage-alert", DETOUR_ALERT, "r2-bridgehead-closure-alert"]
        bus3, detour, closure = (i["text"] for i in items)
        assert "Route 3 South Shore: some weekday midday trips are cancelled" in bus3
        assert "Reduced service · Other cause" in bus3
        assert "Thu 2026-12-17 09:30 to 15:30 UTC" in bus3
        assert "Route 3: 1 trip cancelled now, 1 more in the next hour" in bus3
        assert "Route 7: detour via East 6th Avenue from 16 to 22 December" in detour
        assert "Detour · Construction" in detour
        assert "Wed 2026-12-16 00:00 to Wed 2026-12-23 01:00 UTC" in detour
        assert "Water main work closes East 4th Avenue" in detour
        assert "No service · " in closure and "Bridgehead" in closure
        assert [i["chips"] for i in items] == [["3"], ["7"], ["R2"]]
        assert set(p.js("window.__viewer.drawn.notServed")) == {"stop/bus-0090", "stop/bus-0091", "station/bridgehead"}
        # The list is read by keyboard: Tab reaches each Show on map button.
        p.page.focus("#alerts-toggle")
        reached = []
        for _ in range(6):
            p.page.keyboard.press("Tab")
            reached.append(p.js("document.activeElement.dataset.alert || document.activeElement.id"))
        assert [r for r in reached if r and r.endswith("-alert")][:3] == [i["id"] for i in items]
        p.clean(base)
    finally:
        p.close()


def test_stepping_across_an_alerts_start_changes_the_badge(base, browser):
    """Paused at 06:59 on 2026-12-17, one step at 60 times reaches 07:00, when the R1 slow zone alert's morning
    window starts: the badge goes from 2 to 3 without moving anything around it."""
    p = Page(browser, f"{base}/?at=2026-12-17T06:59:00Z&resume=60")
    try:
        ready(p)
        settle(p)
        before = badge(p)
        row = p.js("[...document.querySelectorAll('#panel .buttons')[0].children].map((b) => b.getBoundingClientRect().left)")
        transport = p.js("document.getElementById('transport').getBoundingClientRect().top")
        assert before["n"] == 2 and "r1-slow-zone-alert" not in p.js("window.__viewer.alerts.ids")
        p.page.click("#step-forward")
        settle(p)
        p.page.wait_for_function("window.__viewer.alerts.count === 3", timeout=5000)
        after = badge(p)
        assert after["text"] == "3" and after["width"] == before["width"]
        assert p.js("[...document.querySelectorAll('#panel .buttons')[0].children].map((b) => b.getBoundingClientRect().left)") == row
        assert p.js("document.getElementById('transport').getBoundingClientRect().top") == transport
        p.page.click("#step-back")
        settle(p)
        p.page.wait_for_function("window.__viewer.alerts.count === 2", timeout=5000)
        p.clean(base)
    finally:
        p.close()


def test_show_on_map_highlights_the_detour_and_fits_the_camera(base, browser):
    p = Page(browser, f"{base}/?at={DETOUR_MOMENT}#13/0.03/-0.03/0/50")
    try:
        ready(p)
        p.page.click("#alerts-toggle")
        button = p.page.locator(f'.show-on-map[data-alert="{DETOUR_ALERT}"]')
        button.click()
        p.page.wait_for_function("!window.__viewer.state.map.isMoving()", timeout=10000)
        p.page.wait_for_timeout(300)
        assert p.page.locator(f'.show-on-map[data-alert="{DETOUR_ALERT}"]').get_attribute("aria-pressed") == "true"
        assert p.js("window.__viewer.drawn.highlight") == DETOUR_ALERT
        assert p.js("JSON.stringify(window.__viewer.state.map.getFilter('route-highlight-halo'))").count("route/bus-7") == 1
        assert p.js("window.__viewer.drawn.highlightDetours") == [DETOUR_ID]
        hl = p.js("window.__viewer.drawn.highlightStops")
        assert set(hl) == {"stop/bus-0090", "stop/bus-0091"}
        # The camera is on route 7 and its detour: every point of the detour is on screen, clear of the panel.
        on = p.js("""(() => { const st = window.__viewer.state, m = st.map, d = st.disruptions.detours[0];
                      const panel = document.getElementById('panel').getBoundingClientRect();
                      return d.split.path.every(([lon, lat]) => { const q = m.project([lon, lat]);
                        return q.x > panel.right && q.x < innerWidth && q.y > 0 && q.y < innerHeight; }); })()""")
        assert on
        assert p.js("window.__viewer.state.map.getPitch()") == pytest.approx(50, abs=0.5)
        assert p.js("window.__viewer.state.map.queryRenderedFeatures({layers: ['detour-path']}).length") > 0
        assert p.js("window.__viewer.state.map.queryRenderedFeatures({layers: ['detour-closed']}).length") > 0
        assert p.js("window.__viewer.state.map.queryRenderedFeatures({layers: ['not-served']}).length") >= 2
        # Pressed again, the highlight goes.
        p.page.locator(f'.show-on-map[data-alert="{DETOUR_ALERT}"]').click()
        p.page.wait_for_function("window.__viewer.drawn.highlight === null", timeout=5000)
        assert p.js("JSON.stringify(window.__viewer.state.map.getFilter('route-highlight-halo'))").count("route/") == 0
        p.clean(base)
    finally:
        p.close()


def test_cancelled_trips_are_counted_in_the_alerts_list(base, browser):
    """At 12:20 on 2026-12-15 the trip updates feed lists four cancelled route 3 trips: the 12:15, which would be
    running now, and three that would start within the hour. No vehicle is drawn for any of them."""
    tu = feed_json(base, "trip-updates", CANCEL_MOMENT)
    cancelled = [e["trip_update"]["trip"] for e in tu["entity"]
                 if e.get("trip_update", {}).get("trip", {}).get("schedule_relationship") == "CANCELED"]
    t = epoch_of(CANCEL_MOMENT)
    start = lambda c: epoch_of(f"{c['start_date'][:4]}-{c['start_date'][4:6]}-{c['start_date'][6:]}T{c['start_time']}Z")
    now = len([c for c in cancelled if start(c) <= t])
    soon = len([c for c in cancelled if t < start(c) <= t + 3600])
    assert (now, soon) == (1, 3)
    p = Page(browser, f"{base}/?at={CANCEL_MOMENT}")
    try:
        ready(p)
        assert p.js("window.__viewer.alerts.cancelled") == {"route/bus-3": [1, 3]}
        p.page.click("#alerts-toggle")
        text = p.js("document.querySelector('#alerts li[data-id=\"bus-3-operator-shortage-alert\"] .alert-cancel').textContent")
        assert text == "Route 3: 1 trip cancelled now, 3 more in the next hour"
        drawn = set(p.js("window.__viewer.state.fleet.list.filter((v) => v.trip).map((v) => v.trip.id)"))
        assert not drawn & {c["trip_id"] for c in cancelled}
        p.clean(base)
    finally:
        p.close()


def click_vehicle(p, vehicle):
    """Bring the camera over a vehicle, top down, and click it."""
    p.js(f"""(() => {{ const f = window.__viewer.state.fleet, i = f.list.findIndex((v) => v.id === '{vehicle}');
              window.__viewer.state.map.jumpTo({{ center: [f.positions[i * 2], f.positions[i * 2 + 1]], zoom: 17, pitch: 0, bearing: 0 }}); }})()""")
    p.page.wait_for_timeout(500)
    x, y = p.js(f"""(() => {{ const f = window.__viewer.state.fleet, m = window.__viewer.state.map;
                    f.interpolate(performance.now()); const i = f.list.findIndex((v) => v.id === '{vehicle}');
                    const q = m.project([f.positions[i * 2], f.positions[i * 2 + 1]]); return [q.x, q.y]; }})()""")
    p.page.mouse.click(x, y)
    p.page.wait_for_function(f"window.__viewer.card === '{vehicle}'", timeout=5000)
    return p.js("document.getElementById('details-body').innerText")


def test_a_vehicle_card_says_how_late_it_is(base, browser):
    """At 22:00 on 2026-12-14 a Headway Line train is running late by its trip update's delay; the card says so in
    plain words. At the detour moment the route 7 bus on East 6th Avenue says it is detoured, with its delay on the
    detour's timetable from the modified trip's update."""
    tu = feed_json(base, "trip-updates", EVENING_MOMENT)
    late = [e["trip_update"] for e in tu["entity"] if "trip_update" in e and "vehicle" in e["trip_update"]
            and e["trip_update"]["trip"].get("route_id") == "line/rail-r1" and e["trip_update"].get("delay", 0) > 0]
    assert late, "no Headway Line train is late at this moment"
    train, delay = late[0]["vehicle"]["id"], late[0]["delay"]
    expected = f"{delay} s late" if delay < 60 else f"{round(delay / 60)} min late"
    p = Page(browser, f"{base}/?at={EVENING_MOMENT}")
    try:
        ready(p)
        card = click_vehicle(p, train)
        assert expected.capitalize() in card, card
        assert "Headway Line" in card and "To " in card and ("In transit to" in card or "Stopped at" in card)
        box = p.js("(() => { const r = document.getElementById('details').getBoundingClientRect(),"
                   " t = document.getElementById('transport').getBoundingClientRect();"
                   " return [r.top, r.left, r.bottom, r.right, t.bottom, t.right]; })()")
        assert box[2] <= 700 and (box[0] >= box[4] or box[1] >= box[5]), "the card covers the time controls"
        p.page.click("#details-close")
        assert p.js("document.getElementById('details').hidden")
        p.clean(base)
    finally:
        p.close()
    modified = [e["trip_update"] for e in feed_json(base, "trip-updates", DETOUR_MOMENT)["entity"]
                if e.get("trip_update", {}).get("trip", {}).get("modified_trip", {}).get("affected_trip_id") == DETOUR_TRIP]
    assert len(modified) == 1
    d = modified[0]["delay"]
    p = Page(browser, f"{base}/?at={DETOUR_MOMENT}")
    try:
        ready(p)
        card = click_vehicle(p, DETOUR_BUS)
        assert "Detoured: Route 7: detour via East 6th Avenue" in card
        words = "On time" if d == 0 else f"{d} s late" if 0 < d < 60 else f"{round(d / 60)} min late"
        assert f"{words} on the detour timetable" in card, card
        p.clean(base)
    finally:
        p.close()


def test_pause_and_copy_link_reopen_the_same_disruptions(base, browser):
    p = Page(browser, f"{base}/?at=2026-12-17T10:04:00Z&speed=60", permissions=["clipboard-read", "clipboard-write"])
    try:
        p.updates(3)
        p.page.click("#play-pause")
        settle(p)
        p.page.wait_for_timeout(300)
        state = p.js("({ alerts: window.__viewer.alerts, drawn: window.__viewer.drawn })")
        assert state["alerts"]["count"] == 3 and state["drawn"]["detours"] == [DETOUR_ID]
        p.page.click("#copy-link")
        p.page.wait_for_function("document.getElementById('flash').textContent === 'Link copied'")
        link = p.js("navigator.clipboard.readText()")
        q = Page(browser, link)
        try:
            ready(q)
            settle(q)
            q.page.wait_for_timeout(300)
            again = q.js("({ alerts: window.__viewer.alerts, drawn: window.__viewer.drawn })")
            assert again == state
            assert badge(q)["text"] == "3"
            # Every detoured bus is drawn on its detour's shape, as in the page the link came from.
            street = modified_shape(base, DETOUR_MOMENT)
            buses = q.js("(() => { const f = window.__viewer.state.fleet, D = window.__viewer.state.disruptions;"
                         " f.interpolate(performance.now()); return f.list.map((v, i) => [Boolean(v.trip) && v.shape === D.shapeFor("
                         " v.vp.trip.tripId, v.vp.trip.startDate), f.positions[i * 2], f.positions[i * 2 + 1]])"
                         ".filter((x) => x[0]); })()")
            assert buses and all(distance_to_line(street, lon, lat) < 1.5 for _, lon, lat in buses), buses
            q.clean(base)
        finally:
            q.close()
        p.clean(base)
    finally:
        p.close()


def test_a_failed_trip_updates_or_alerts_read_leaves_motion_intact(base, browser):
    """Trip updates refused for a while at 60 times: the vehicles keep moving by the motion rule, the detour stays
    drawn from the last read, and the status line says the trip updates were not read until a read succeeds.
    Alerts refused from the start: the badge stays empty and the status line says so, until they are read."""
    p = Page(browser, f"{base}/?at=2026-12-17T10:02:00Z&speed=60")
    try:
        p.updates(2)
        p.page.route("**/gtfs-rt/trip-updates*", lambda route: route.fulfill(status=503, body="{}"))
        p.page.wait_for_function("document.getElementById('status').textContent.includes('Trip updates not read')",
                                 timeout=20000)
        p.js("window.__viewer.state.fleet.check(performance.now())")
        p.js(SAMPLER)
        updates = p.js("window.__viewer.updates")
        p.updates(updates + 4)
        w = p.js("window.__jumps")
        assert w["frames"] > 5 and w["jumps"] == [] and w["ahead"] == 0 and w["behind"] == 0 and w["fast"] == 0, w
        assert p.js("window.__viewer.drawn.detours") == [DETOUR_ID]
        assert p.js("getComputedStyle(document.querySelector('#status .warn')).color") == "rgb(161, 20, 10)"
        p.page.unroute("**/gtfs-rt/trip-updates*")
        p.page.wait_for_function("!document.getElementById('status').textContent.includes('not read')", timeout=20000)
        assert p.js("window.__viewer.errors") == []
    finally:
        p.close()
    p = Page.__new__(Page)
    p.page = browser.new_page(viewport={"width": 1024, "height": 700}, device_scale_factor=1)
    p.errors, p.requests = [], []
    p.page.on("pageerror", lambda e: p.errors.append(str(e)))
    try:
        p.page.route("**/gtfs-rt/alerts*", lambda route: route.fulfill(status=503, body="{}"))
        p.page.goto(f"{base}/?at={DETOUR_MOMENT}&speed=10")
        p.page.wait_for_function("window.__viewer.updates >= 2", timeout=120000)
        assert "Alerts not read" in p.js("document.getElementById('status').textContent")
        # No alert is known; the route 3 trips cancelled are still counted, in an entry of their own.
        assert p.js("window.__viewer.alerts.ids") == ["cancelled-trips"] and p.js("window.__viewer.state.fleet.list.length") > 0
        p.page.unroute("**/gtfs-rt/alerts*")
        p.page.wait_for_function("window.__viewer.alerts.count === 3", timeout=20000)
        assert "not read" not in p.js("document.getElementById('status').textContent")
        assert p.errors == [] and p.js("window.__viewer.errors") == []
    finally:
        p.page.close()


def test_the_alerts_list_fits_a_phone(base, browser):
    p = Page(browser, f"{base}/?at={DETOUR_MOMENT}", width=390, height=844, has_touch=True, is_mobile=True)
    try:
        ready(p)
        p.page.tap("#alerts-toggle")
        assert not p.js("document.getElementById('alerts').hidden")
        row = p.js("[...document.querySelectorAll('#panel > .buttons > button')].map((b) => {"
                   " const r = b.getBoundingClientRect(); return [b.id, r.top, r.bottom, r.right]; })")
        assert len({round(r[1]) for r in row}) == 1, f"the buttons wrap: {row}"
        assert all(r[2] - r[1] >= 40 for r in row), row
        panel = p.js("(() => { const r = document.getElementById('panel').getBoundingClientRect(),"
                     " n = document.getElementById('note').getBoundingClientRect(); return [r.left, r.right, r.bottom, n.top]; })()")
        assert panel[0] >= 0 and panel[1] <= 390 and panel[2] <= panel[3], panel
        assert all(r[3] <= panel[1] for r in row)
        shows = p.js("[...document.querySelectorAll('.show-on-map')].map((b) => b.getBoundingClientRect().height)")
        assert len(shows) == 3 and all(h >= 40 for h in shows), shows
        # The list scrolls inside the panel to its last entry, and a tap on Show on map highlights the alert.
        p.js("document.querySelector('.show-on-map[data-alert=\"r2-bridgehead-closure-alert\"]').scrollIntoView()")
        p.page.tap('.show-on-map[data-alert="r2-bridgehead-closure-alert"]')
        p.page.wait_for_function("window.__viewer.drawn.highlight === 'r2-bridgehead-closure-alert'", timeout=5000)
        p.clean(base)
    finally:
        p.close()

def test_the_island_is_empty_at_three_in_the_morning(base, browser):
    assert feed_count(base, WEEKDAY_0300) == 0 == feed_count(base, WEEKDAY_0300, non_revenue=True)
    p = Page(browser, f"{base}/?at={WEEKDAY_0300}")
    try:
        p.updates(1)
        assert p.js("window.__viewer.state.fleet.list.length") == 0
        assert "No vehicles in service" in p.js("document.getElementById('status').textContent")
        p.clean(base)
    finally:
        p.close()


def test_the_page_under_a_profile_prefix_reads_that_profile(base, browser):
    p = Page(browser, f"{base}/p/baseline/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        assert p.js("window.__viewer.state.fleet.list.length") == feed_count(base, WEEKDAY_0800, "/p/baseline", True)
        assert any("/p/baseline/gtfs-rt/vehicle-positions" in u for u in p.requests)
        p.clean(base)
    finally:
        p.close()


def test_a_phone_screen_folds_the_legend_and_offers_the_time_form(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}", width=390, height=844)
    try:
        p.updates(1)
        assert p.js("document.getElementById('legend').hidden")
        p.page.click("#legend-toggle")
        assert not p.js("document.getElementById('legend').hidden")
        p.page.click("#time-toggle")
        assert p.js("document.getElementById('time-date').value") == "2027-03-01"
        assert p.js("document.getElementById('time-time').value") == "08:00"
        p.page.fill("#time-time", "17:30")
        p.page.select_option("#time-speed", "60")
        p.page.click("#time-form button[type=submit]")
        p.page.wait_for_url(re.compile(r"/\?at=2027-03-01T17%3A30%3A00Z&speed=60(#|$)"), timeout=30000)
        p.page.wait_for_function("window.__viewer && window.__viewer.updates >= 1", timeout=120000)
        assert p.js("document.getElementById('clock').textContent").startswith("Mon 2027-03-01 17:3")
        p.clean(base)
    finally:
        p.close()


# The time controls (specs/screens/map-viewer.md#time-controls).

SETTLED = ("!window.__viewer.time.playing && !window.__viewer.time.pending"
           " && window.__viewer.state.fleet.tweenLeft(performance.now()) === 0")

# The frame on screen: the drawn time, the clock and every vehicle's drawn position.
FRAME = """() => {
  const f = window.__viewer.state.fleet, now = performance.now();
  f.interpolate(now);
  return { d: f.drawnTime(now), clock: document.getElementById('clock').textContent,
           v: Object.fromEntries(f.list.map((v, i) => [v.id, [f.positions[i * 2], f.positions[i * 2 + 1]]])) };
}"""


def settle(p):
    p.page.wait_for_function(SETTLED, timeout=60000)
    # The clock is drawn by the next animation frame, which software WebGL can take a while to reach.
    p.page.wait_for_function("document.getElementById('clock').textContent"
                             " === clockText(window.__viewer.state.fleet.drawnTime(performance.now()))", timeout=60000)
    return p.js(FRAME)


def utc(t):
    return datetime.fromtimestamp(t, timezone.utc)


def clock_text(t):
    d = utc(t)
    return f"{d:%a %Y-%m-%d %H:%M:%S} UTC"


def farthest_m(a, b):
    """The largest distance in metres between two frames' positions of the same vehicles."""
    assert set(a["v"]) == set(b["v"]), "different vehicles"
    return max(math.hypot(a["v"][k][0] - b["v"][k][0], a["v"][k][1] - b["v"][k][1]) * 111320 for k in a["v"])


def vehicle_reads(p):
    return len([u for u in p.requests if "/gtfs-rt/vehicle-positions" in u])


def test_pause_freezes_the_map_and_resume_plays_on_without_a_jump(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}&speed=60")
    try:
        p.updates(3)
        assert p.js("document.getElementById('copy-link').disabled"), "Copy link works only while paused"
        assert p.js("document.getElementById('play-pause').getAttribute('aria-pressed')") == "false"
        p.page.click("#play-pause")
        paused = settle(p)
        moment = p.js("window.__viewer.time.moment")
        assert moment % 5 == 0 and paused["d"] == moment
        assert paused["clock"] == clock_text(moment)
        assert p.js("document.getElementById('play-pause').getAttribute('aria-pressed')") == "true"
        assert not p.js("document.getElementById('copy-link').disabled")
        assert "paused" in p.js("document.getElementById('status').textContent")
        reads = vehicle_reads(p)
        p.page.wait_for_timeout(2000)
        later = p.js(FRAME)
        assert later["d"] == moment and later["clock"] == paused["clock"]
        assert farthest_m(paused, later) == 0, "a vehicle moved while paused"
        assert vehicle_reads(p) == reads, "the feed was read while paused"
        # Resume: the drawn time starts at the paused moment, every vehicle where it stands.
        updates = p.js("window.__viewer.updates")
        p.page.click("#play-pause")
        resumed = p.js(FRAME)
        assert resumed["d"] == moment and farthest_m(paused, resumed) < 0.01
        assert p.js("location.search") == f"?at={utc(moment):%Y-%m-%dT%H:%M:%S}Z&speed=60"
        assert "60x" in p.js("document.getElementById('status').textContent")
        assert p.js("document.getElementById('copy-link').disabled")
        p.js("window.__viewer.state.fleet.check(performance.now())")
        p.js(SAMPLER)
        p.updates(updates + 4)
        p.page.wait_for_timeout(500)
        w = p.js("window.__jumps")
        assert w["frames"] > 10 and w["jumps"] == [], w["jumps"][:10]
        assert w["ahead"] == 0 and w["behind"] == 0 and w["fast"] == 0, w
        assert p.js("window.__viewer.state.fleet.drawnTime(performance.now())") > moment + 60
        p.clean(base)
    finally:
        p.close()


def test_a_step_forward_then_back_returns_every_vehicle(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}&speed=60")
    try:
        p.updates(2)
        assert p.js("document.getElementById('step-size').textContent") == "±1 min"
        p.page.click("#step-forward")   # pauses, then steps
        first = settle(p)
        moment = p.js("window.__viewer.time.moment")
        assert moment % 5 == 0 and first["d"] == moment and first["clock"] == clock_text(moment)
        assert p.js("window.__viewer.state.fleet.tCur") == moment
        p.page.click("#step-forward")
        ahead = settle(p)
        assert ahead["d"] == moment + 60 and ahead["clock"] == clock_text(moment + 60)
        assert farthest_m(first, ahead) > 100, "nothing moved in a step"
        # Half way through the slide back, the clock and the vehicles are half way.
        p.page.click("#step-back")
        p.page.wait_for_function(f"window.__viewer.state.fleet.tCur === {moment}")
        mid = p.js("""(() => { const f = window.__viewer.state.fleet, tw = f.tween;
                        return f.drawnTime(tw.at + tw.ms / 2); })()""")
        assert mid == pytest.approx(moment + 30)
        back = settle(p)
        assert back["d"] == moment and back["clock"] == first["clock"]
        assert farthest_m(first, back) < 0.5, "a vehicle is not where it was before the step"
        # Steps sent faster than the feed answers: one read per step, and the last one wins.
        reads = vehicle_reads(p)

        def slow(route):
            time.sleep(0.4)
            route.continue_()
        p.page.route("**/gtfs-rt/vehicle-positions*", slow)
        for _ in range(3):
            p.page.click("#step-forward")
        settle(p)
        assert vehicle_reads(p) - reads == 3
        assert p.js("window.__viewer.state.fleet.tCur") == moment + 180
        assert p.js("window.__viewer.time.moment") == moment + 180
        p.clean(base)
    finally:
        p.close()


def test_the_step_size_follows_the_speed(base, browser):
    for query, expected, text in [("&speed=1", 5, "±5 s"), ("&speed=10", 10, "±10 s"), ("&speed=60", 60, "±1 min"),
                                  ("", 5, "±5 s"), ("&resume=60", 60, "±1 min")]:
        p = Page(browser, f"{base}/?at={WEEKDAY_0800}{query}")
        try:
            p.updates(1)
            assert p.js("window.__viewer.stepS()") == expected, query
            assert p.js("document.getElementById('step-size').textContent") == text
            if "speed" not in query:   # loaded paused: the address is left as it was loaded
                assert p.js("location.search") == f"?at={WEEKDAY_0800}{query}"
                assert p.js("window.__viewer.time.playing") is False
            p.page.click("#step-forward")
            settle(p)
            moment = p.js("window.__viewer.time.moment")
            if "speed" not in query:
                assert moment == epoch(60) + expected
            assert p.js("window.__viewer.state.fleet.tCur") == moment
            p.clean(base)
        finally:
            p.close()
    p = Page(browser, f"{base}/?at=2026-01-01T00:00:00Z")   # the feed's first moment
    try:
        p.updates(1)
        assert p.js("stepS(300)") == 300
        assert p.js("document.getElementById('step-back').disabled")
        assert not p.js("document.getElementById('step-forward').disabled")
        reads = vehicle_reads(p)
        p.page.keyboard.press(",")
        p.page.wait_for_timeout(300)
        assert vehicle_reads(p) == reads and p.js("window.__viewer.time.moment") == 1767225600
        p.clean(base)
    finally:
        p.close()


def test_the_address_bar_is_the_copied_link_and_opens_the_same_frame(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}&speed=60&seed=7#14/0/0/0/50",
             permissions=["clipboard-read", "clipboard-write"])
    try:
        p.updates(2)
        entries = p.js("history.length")
        p.page.click("#play-pause")
        settle(p)
        assert p.js("location.href") == p.js("window.__viewer.link()")
        p.page.click("#step-forward")
        frame = settle(p)
        link = p.js("window.__viewer.link()")
        assert p.js("location.href") == link
        moment = p.js("window.__viewer.time.moment")
        assert re.fullmatch(re.escape(base) + r"/\?at=2027-03-01T\d\d:\d\d:\d\dZ&resume=60&seed=7#[\d.\-/]+", link), link
        assert f"at={utc(moment):%Y-%m-%dT%H:%M:%S}Z" in link
        assert p.js("history.length") == entries, "a step added a history entry"
        before = p.js("document.getElementById('transport').getBoundingClientRect().top")
        p.page.click("#copy-link")
        p.page.wait_for_function("document.getElementById('flash').textContent === 'Link copied'")
        assert p.js("navigator.clipboard.readText()") == link
        assert p.js("document.getElementById('transport').getBoundingClientRect().top") == before
        # The link in a fresh page: the same frame, paused, resuming at the same speed.
        q = Page(browser, link)
        try:
            q.updates(1)
            again = settle(q)
            assert again["clock"] == frame["clock"] and again["d"] == frame["d"]
            assert farthest_m(frame, again) < 2
            assert q.js("window.__viewer.time.playing") is False and q.js("window.__viewer.stepS()") == 60
            assert q.js("location.href") == link
            q.clean(base)
        finally:
            q.close()
        p.clean(base)
    finally:
        p.close()


def test_copy_link_falls_back_to_a_field_without_the_clipboard(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        # The test origin is localhost, a secure context: stand in for plain http from another host.
        p.js("Object.defineProperty(window, 'isSecureContext', { value: false })")
        p.js("Object.defineProperty(navigator, 'clipboard', { value: undefined })")
        assert not p.js("document.getElementById('copy-link').disabled")
        p.page.click("#copy-link")
        p.page.wait_for_function("document.getElementById('flash').textContent !== ''")
        assert p.js("document.getElementById('flash').textContent") in ("Link copied", "Copy the selected link")
        assert not p.js("document.getElementById('link-box').hidden")
        field = p.js("(() => { const f = document.getElementById('link-field');"
                     " return [f.value, document.activeElement === f, f.selectionStart, f.selectionEnd]; })()")
        assert field[0] == p.js("window.__viewer.link()") and field[1]
        assert field[2] == 0 and field[3] == len(field[0])
        assert field[0].startswith(f"{base}/?at=2027-03-01T08:00:00Z")
        p.clean(base)
    finally:
        p.close()


def test_keys_pause_resume_and_step(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}&speed=60")
    try:
        p.updates(2)
        assert p.js("getComputedStyle(document.getElementById('transport-hint')).display") != "none"
        p.js("document.activeElement.blur()")
        p.page.keyboard.press(" ")
        settle(p)
        moment = p.js("window.__viewer.time.moment")
        p.page.keyboard.press(".")
        settle(p)
        assert p.js("window.__viewer.time.moment") == moment + 60
        p.page.keyboard.press(",")
        settle(p)
        assert p.js("window.__viewer.time.moment") == moment
        # Arrows step on the bar; on the map they pan and do not step.
        p.page.focus("#step-forward")
        p.page.keyboard.press("ArrowRight")
        settle(p)
        assert p.js("window.__viewer.time.moment") == moment + 60
        p.page.focus(".maplibregl-canvas")
        p.page.keyboard.press("ArrowLeft")
        p.page.wait_for_timeout(300)
        assert p.js("window.__viewer.time.moment") == moment + 60
        # Space on another button keeps its meaning; typing in the time form never steps.
        p.page.focus("#time-toggle")
        p.page.keyboard.press(" ")
        assert not p.js("document.getElementById('time-form').hidden")
        assert p.js("window.__viewer.time.playing") is False
        p.page.focus("#time-time")
        p.page.keyboard.press(".")
        p.page.wait_for_timeout(300)
        assert p.js("window.__viewer.time.moment") == moment + 60
        assert p.js("document.getElementById('time-speed').value") == "0"
        # Holding full stop: a step, then another after 400 ms and every 250 ms.
        p.js("document.activeElement.blur()")
        p.page.keyboard.down(".")
        p.page.wait_for_timeout(1000)
        p.page.keyboard.up(".")
        steps = (p.js("window.__viewer.time.moment") - (moment + 60)) // 60
        assert 3 <= steps <= 5, steps
        settle(p)
        p.page.keyboard.press(" ")
        assert p.js("window.__viewer.time.playing") is True
        p.clean(base)
    finally:
        p.close()


def test_the_time_bar_fits_a_phone(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}&speed=60", width=390, height=844, has_touch=True, is_mobile=True)
    try:
        p.updates(1)
        boxes = p.js("""[...document.querySelectorAll('#transport > *')].map((e) => {
                          const r = e.getBoundingClientRect(); return [e.id, r.left, r.top, r.right, r.bottom]; })""")
        panel = p.js("(() => { const r = document.getElementById('panel').getBoundingClientRect();"
                     " return [r.left, r.right, r.bottom]; })()")
        buttons = [b for b in boxes if b[0] != "step-size"]
        assert all(b[4] - b[2] >= 40 for b in buttons), boxes
        assert len({round((b[2] + b[4]) / 2) for b in boxes}) == 1, f"the bar wraps: {boxes}"
        assert max(b[3] for b in boxes) <= panel[1]
        legend = p.js("document.getElementById('legend-toggle').getBoundingClientRect().bottom")
        assert legend < 844 and panel[2] < 844 / 2
        assert p.js("getComputedStyle(document.getElementById('transport-hint')).display") == "none"
        p.page.tap("#step-forward")
        settle(p)
        assert p.js("window.__viewer.time.playing") is False
        p.page.tap("#play-pause")
        assert p.js("window.__viewer.time.playing") is True
        p.clean(base)
    finally:
        p.close()


TEMP_MOMENT = "2027-01-06T10:05:00Z"   # route 7 detoured via West 5th Avenue, with a temporary stop
TEMP_STOP = "temporary/bus-7-west-4th-closure/west-5th-at-equator"
TEMP_NAME = "Temporary stop: West 5th Avenue at Equator Street"
WEST_DETOUR_ID = "bus-7-west-4th-closure/0"


def test_a_temporary_stop_is_drawn_only_while_its_detour_is(base, browser):
    """Route 7's West 5th Avenue detour runs from 2027-01-04. Paused at 23:59 the day before there is no temporary
    stop; a step to 00:00 draws it, from the trip updates feed's Stop entity, with an amber T, and its name shows on
    hover and in the detour's alert entry. A step back takes it away."""
    p = Page(browser, f"{base}/?at=2027-01-03T23:59:00Z&resume=60")
    try:
        ready(p)
        settle(p)
        assert p.js("window.__viewer.drawn.temporary") == []
        p.page.click("#step-forward")
        settle(p)
        p.page.wait_for_function(f"window.__viewer.drawn.temporary.includes('{TEMP_STOP}')", timeout=10000)
        assert p.js("window.__viewer.drawn.detours") == [WEST_DETOUR_ID]
        p.page.click("#alerts-toggle")
        entry = p.js("document.querySelector('#alerts li[data-id=\"bus-7-west-4th-closure-alert\"] .alert-temp').textContent")
        assert entry == f"T{TEMP_NAME}"
        # Hover over the stop: its name and that it is temporary.
        p.js("window.__viewer.state.map.jumpTo({ center: [-0.00898, 0], zoom: 16, pitch: 0, bearing: 0 })")
        p.page.wait_for_timeout(800)
        x, y = p.js("(() => { const q = window.__viewer.state.map.project([-0.00898, 0]); return [q.x, q.y]; })()")
        assert p.js(f"window.__viewer.state.map.queryRenderedFeatures([{x}, {y}], {{layers: ['temporary-stops']}}).length") == 1
        p.page.mouse.move(x, y)
        p.page.wait_for_timeout(300)
        details = p.js("document.getElementById('details').innerText")
        assert TEMP_NAME in details and "Temporary stop while the detour is in force" in details
        p.page.click("#step-back")
        settle(p)
        p.page.wait_for_function("window.__viewer.drawn.temporary.length === 0", timeout=10000)
        p.clean(base)
    finally:
        p.close()


def test_a_bus_on_the_temporary_stop_detour_is_drawn_on_its_path(base, browser):
    """From 10:01 on 2027-01-06 the 10:00 route 7 trip runs its detour on West 5th Avenue: it is drawn on its
    detour's modified shape at 60 times, and once past its last stop before the detour its card names the
    temporary stop as its next stop."""
    street = modified_shape(base, TEMP_MOMENT)
    events = []
    now = 1000.0
    for m in range(1, 14):
        events.append([f"2027-01-06T10:{m:02d}:00Z", now])
        now += 1000
    p = Page(browser, f"{base}/?at={TEMP_MOMENT}")
    try:
        ready(p)
        assert p.js("window.__viewer.drawn.temporary") == [TEMP_STOP]
        after = p.page.evaluate(DETOUR_DRIVE, [events, 60, 20, True, TEMP_BUS,
                                               "route/bus-7/weekday/0/100000", street, None])
        before = p.page.evaluate(DETOUR_DRIVE, [events, 60, 20, False, TEMP_BUS,
                                                "route/bus-7/weekday/0/100000", street, None])
        print(f"\nWest 5th Avenue at 60x: drawn against feed {before['atUpdate']:.1f} m before, {after['atUpdate']:.2f} m after")
        assert before["offPath"] >= 1 and before["atUpdate"] < 3, before   # drawn where reported, not on its route
        assert after["offPath"] == 0
        assert after["onTrip"] > 100 and after["atUpdate"] < 1.5 and after["between"] < 1.5 and after["jumps"] == []
        assert after["ahead"] == 0 and after["behind"] == 0 and after["fast"] == 0, after
        p.clean(base)
    finally:
        p.close()
    # At 10:07 it has left the last stop before its detour: its next stop is the temporary one.
    p = Page(browser, f"{base}/?at=2027-01-06T10:07:00Z")
    try:
        ready(p)
        card = click_vehicle(p, TEMP_BUS)
        assert f"Next stop: {TEMP_NAME}" in card and "Detoured" in card, card
        p.clean(base)
    finally:
        p.close()


# -- loading and failures (specs/screens/map-viewer.md#loading-and-failures)

# Records every change of the loading line's words, and lets a test hide and show the page.
WATCH = """
(() => {
  window.__words = [];
  window.__hidden = false;
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => window.__hidden });
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => (window.__hidden ? 'hidden' : 'visible') });
  const seen = () => {
    const el = document.getElementById('loading-text'), box = document.getElementById('loading');
    const words = el && box && !box.hidden ? el.textContent : null;
    const last = window.__words.length ? window.__words[window.__words.length - 1] : undefined;
    if (words !== last) window.__words.push(words);
  };
  new MutationObserver(seen).observe(document, { subtree: true, childList: true, characterData: true, attributes: true });
  document.addEventListener('DOMContentLoaded', seen);
  // What the loading line said when each request was sent.
  window.__fetches = [];
  const fetch0 = window.fetch;
  window.fetch = function (url, init) {
    window.__fetches.push([String(url), window.__viewer ? window.__viewer.loading : null]);
    return fetch0.call(this, url, init);
  };
})();
"""


class Loading:
    """A phone-sized page opened without waiting for it, with routes set before it loads."""

    def __init__(self, browser, base, path, routes=(), limits=None):
        self.page = browser.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=1, has_touch=True,
                                     is_mobile=True)
        self.held = []
        self.page.add_init_script(WATCH)
        if limits:
            self.page.add_init_script(f"window.__viewerLimits = {json.dumps(limits)};")
        # Routes are set before the page is opened, so no request can slip past them. "hold" stalls the request.
        for pattern, handler in routes:
            self.page.route(pattern, self.hold if handler == "hold" else handler)
        self.page.goto(f"{base}{path}", wait_until="commit")

    def js(self, expr):
        return self.page.evaluate(expr)

    def wait(self, expr, timeout=120000):
        """Wait for a condition on window.__viewer, which exists once the script has run. On a timeout, say what the
        page showed, so a failure on a busy machine names its cause."""
        try:
            self.page.wait_for_function(f"window.__viewer && ({expr})", timeout=timeout)
        except Exception as e:
            state = self.page.evaluate("""() => { const V = window.__viewer || {}; const f = V.state && V.state.fleet;
              return { ready: V.ready, running: V.running, loading: V.loading, problem: V.problem, reconnecting: V.reconnecting,
                errors: (V.errors || []).slice(-5), updates: V.updates, tCur: f ? f.tCur : null,
                pending: V.time ? V.time.pending : null, moment: V.time ? V.time.moment : null,
                status: (document.getElementById('status') || {}).textContent,
                clock: (document.getElementById('clock') || {}).textContent }; }""")
            raise AssertionError(f"waited {timeout} ms for {expr}; the page showed {state}") from e

    def hold(self, route):
        """A route handler that never answers: the request stalls."""
        self.held.append(route)

    def problem(self):
        return self.js("document.getElementById('problem').hidden ? null : document.getElementById('problem-text').textContent")

    def visible(self, selector):
        return self.page.is_visible(selector)

    def close(self):
        self.page.close()


def fail_with(status):
    return lambda route: route.fulfill(status=status, body='{"error": "x"}', content_type="application/json")


def delay(seconds):
    def handler(route):
        time.sleep(seconds)
        route.continue_()
    return handler


def test_the_loading_line_names_each_step_and_goes_when_the_clock_runs(base, browser):
    # The first positions read goes out beside drawing the map; held, it is what the page waits on once the map is drawn.
    p = Loading(browser, base, f"/?at={WEEKDAY_0800}&speed=60",
                routes=[("**/viewer/schedule-tables.zip*", delay(1.0)), ("**/gtfs-rt/vehicle-positions*", "hold")])
    try:
        # From the first paint, before the script has run: the line and its turning ring.
        p.page.wait_for_selector("#loading-text", state="attached")
        assert p.visible("#loading")
        ring = p.js("""(() => { const s = document.querySelector('#loading .spinner'); const cs = getComputedStyle(s);
            const a = s.getAnimations()[0];
            return { name: cs.animationName, count: cs.animationIterationCount, running: a ? a.playState : null,
                     props: a ? [...new Set(a.effect.getKeyframes().flatMap((k) => Object.keys(k)
                       .filter((x) => !['offset', 'computedOffset', 'easing', 'composite'].includes(x))))] : [] }; })()""")
        assert ring == {"name": "spin", "count": "infinite", "running": "running", "props": ["transform"]}, ring
        p.wait("window.__viewer.loading === 'Waiting for the first vehicle positions'")
        first = next(w for u, w in p.js("window.__fetches") if "/gtfs-rt/vehicle-positions" in u)
        assert first == "Drawing the map", "the first positions read goes out beside drawing the map"
        p.page.unroute("**/gtfs-rt/vehicle-positions*")
        for route in p.held:
            route.continue_()
        p.wait("window.__viewer.running")
        words = [w for w in p.js("window.__words") if w is not None]
        assert words[0] == "Loading the map viewer", words
        files = [w for w in words if w.startswith("Loading the ")][1:]
        assert files and "the schedule" in files[-1], words
        order = ["Drawing the map", "Waiting for the first vehicle positions", "Starting the clock"]
        assert [w for w in words if w in order] == order, words
        assert words.index(files[-1]) < words.index("Drawing the map")
        assert not p.visible("#loading") and p.js("window.__viewer.loading") is None
        assert p.js("window.__viewer.problem") is None and not p.visible("#problem")
        assert p.js("window.__viewer.state.fleet.drawnTime(performance.now()) > window.__viewer.state.firstT")
        assert re.fullmatch(r"Mon 2027-03-01 08:0\d:\d\d UTC", p.js("document.getElementById('clock').textContent"))
        # It never comes back while the page runs.
        p.page.wait_for_timeout(2500)
        assert p.js("window.__words")[-1] is None
    finally:
        p.close()


def test_a_page_loaded_paused_clears_the_line_when_its_moment_is_shown(base, browser):
    p = Loading(browser, base, f"/?at={WEEKDAY_0800}")
    try:
        p.wait("window.__viewer.running")
        words = [w for w in p.js("window.__words") if w is not None]
        assert "Starting the clock" not in words and "Waiting for the first vehicle positions" in words
        assert p.js("document.getElementById('clock').textContent") == "Mon 2027-03-01 08:00:00 UTC"
        assert "paused" in p.js("document.getElementById('status').textContent")
        assert not p.visible("#loading")
    finally:
        p.close()


FILES = [
    ("**/world/map.geojson*", "the base map"),
    ("**/world/alignments.geojson*", "the base map"),
    ("**/viewer/buildings.geojson*", "the buildings"),
    ("**/viewer/schedule-tables.zip*", "the schedule"),
    ("**/viewer/vendor/gtfs-realtime.proto*", "the feed format"),
]


@pytest.mark.parametrize("pattern, name", FILES)
def test_a_file_that_fails_is_named_and_retry_reads_only_it(base, browser, pattern, name):
    p = Loading(browser, base, f"/?at={WEEKDAY_0800}&speed=60", routes=[(pattern, fail_with(503))])
    try:
        p.wait("window.__viewer.problem !== null")
        assert p.problem() == f"Could not load {name}: the service answered 503."
        assert p.visible("#retry") and not p.visible("#loading")
        assert not p.js("window.__viewer.ready")
        reads = []
        p.page.on("request", lambda r: reads.append(r.url))
        p.page.unroute(pattern)
        p.page.click("#retry")
        p.wait("window.__viewer.running")
        assert p.js("window.__viewer.problem") is None and not p.visible("#problem")
        # Only what failed was read again.
        again = [u for u in reads if any(x in u for x in ("/world/", "/viewer/buildings", "schedule-tables.zip", ".proto"))]
        stem = pattern.strip("*").split("*")[0]
        assert again and all(stem in u or (name == "the base map" and "/world/" in u) for u in again), again
    finally:
        p.close()


def test_a_stalled_file_times_out_into_its_message(base, browser):
    # 5 s, not the real 20 s, to keep the test short; long enough that no other file stalls on a busy machine.
    p = Loading(browser, base, f"/?at={WEEKDAY_0800}&speed=60", limits={"stall": 5000},
                routes=[("**/viewer/schedule-tables.zip*", "hold")])
    try:
        p.wait("window.__viewer.problem !== null", timeout=120000)
        assert p.problem() == "Could not load the schedule: no answer for 5 seconds."
        assert p.js("STALL_MS === 5000 && LIMITS.poll === 10000 && LIMITS.map === 60000 && LIMITS.context === 3000")
        p.page.unroute("**/viewer/schedule-tables.zip*")
        p.page.click("#retry")
        p.wait("window.__viewer.running")
    finally:
        p.close()


def test_the_limits_are_the_specs(base, browser):
    p = Loading(browser, base, f"/?at={WEEKDAY_0800}")
    try:
        p.wait("window.__viewer.running")
        assert p.js("[STALL_MS, POLL_STALL_MS, MAP_DRAW_MS, CONTEXT_MS]") == [20000, 10000, 60000, 3000]
    finally:
        p.close()


def test_a_map_that_draws_late_clears_its_message(base, browser):
    p = Loading(browser, base, f"/?at={WEEKDAY_0800}", limits={"map": 1})
    try:
        p.wait("window.__words.includes('Drawing the map') && window.__viewer.problem !== null || window.__viewer.running")
        p.wait("window.__viewer.running")
        assert "The map did not finish drawing." in p.js("window.__viewer.errors")
        assert p.js("window.__viewer.problem") is None and not p.visible("#problem")
    finally:
        p.close()


@pytest.mark.parametrize("how", ["refused", "stalled"])
def test_the_first_positions_read_failing_shows_retry_on_a_paused_page(base, browser, how):
    # The read's own 10 s limit: a shorter one could also give up the read after Retry on a busy machine.
    p = Loading(browser, base, f"/?at={WEEKDAY_0800}",
                routes=[("**/gtfs-rt/vehicle-positions*", fail_with(503) if how == "refused" else "hold")])
    try:
        # Loading takes up to the 120 s every page here is given; the read's own failure follows within its limit.
        p.wait("window.__viewer.ready", timeout=120000)
        p.wait("window.__viewer.problem !== null", timeout=60000)
        reason = "the service answered 503" if how == "refused" else "no answer for 10 seconds"
        assert p.problem() == f"Could not read the first vehicle positions: {reason}."
        p.page.unroute("**/gtfs-rt/vehicle-positions*")
        p.page.click("#retry")
        p.wait("window.__viewer.running")
        assert p.js("document.getElementById('clock').textContent") == "Mon 2027-03-01 08:00:00 UTC"
        assert p.js("window.__viewer.problem") is None
    finally:
        p.close()


def test_the_first_positions_read_failing_while_playing_recovers_by_itself(base, browser):
    p = Loading(browser, base, f"/?at={WEEKDAY_0800}&speed=60", routes=[("**/gtfs-rt/vehicle-positions*", fail_with(503))])
    try:
        p.wait("window.__viewer.problem !== null")
        assert p.problem().startswith("Could not read the first vehicle positions")
        p.page.unroute("**/gtfs-rt/vehicle-positions*")
        p.wait("window.__viewer.running", timeout=30000)   # no press of Retry: the cadence read again
        assert p.js("window.__viewer.problem") is None
    finally:
        p.close()


@pytest.mark.parametrize("how", ["failed", "stalled"])
def test_a_failed_poll_once_running_reconnects_by_itself(base, browser, how):
    # The read's own limit of 10 s: a shorter one could give up a slow first read on a busy test machine.
    p = Loading(browser, base, f"/?at={WEEKDAY_0800}&speed=60")
    try:
        p.wait("window.__viewer.running")
        p.page.route("**/gtfs-rt/vehicle-positions*", (lambda route: route.abort("failed")) if how == "failed" else p.hold)
        p.wait("window.__viewer.reconnecting", timeout=30000)
        assert "Reconnecting" in p.js("document.getElementById('status').textContent")
        assert p.page.is_visible("#status .reconnecting .spinner")
        assert p.js("window.__viewer.problem") is None and not p.visible("#problem")
        # The clock runs to the newest update read and stops there, never past it.
        p.page.wait_for_timeout(2500)
        a = p.js("[window.__viewer.state.fleet.drawnTime(performance.now()), window.__viewer.state.fleet.tCur]")
        p.page.wait_for_timeout(1000)
        b = p.js("[window.__viewer.state.fleet.drawnTime(performance.now()), window.__viewer.state.fleet.tCur]")
        assert a == b and a[0] == a[1], (a, b)
        updates = p.js("window.__viewer.updates")
        p.page.unroute("**/gtfs-rt/vehicle-positions*")
        p.wait("!window.__viewer.reconnecting", timeout=30000)
        p.wait(f"window.__viewer.updates > {updates + 1}", timeout=30000)
        assert "Reconnecting" not in p.js("document.getElementById('status').textContent")
        assert p.js("window.__viewer.state.fleet.drawnTime(performance.now())") > b[0]
        assert p.js("window.__viewer.errors") == []
    finally:
        p.close()


def test_a_press_of_pause_while_loading_is_kept(base, browser):
    p = Loading(browser, base, f"/?at={WEEKDAY_0800}&speed=60", routes=[("**/viewer/schedule-tables.zip*", delay(1.5))])
    try:
        p.wait("window.__viewer.state !== null && !window.__viewer.ready")
        assert not p.js("document.getElementById('play-pause').disabled")
        assert p.js("document.getElementById('step-forward').disabled && document.getElementById('copy-link').disabled")
        p.page.click("#play-pause")
        assert p.js("document.getElementById('play-pause').getAttribute('aria-pressed')") == "true"
        assert p.js("document.getElementById('status').textContent") == "paused"
        p.wait("window.__viewer.running")
        settle(p)
        t = p.js("window.__viewer.time")
        first = p.js("window.__viewer.state.firstT")
        assert t["playing"] is False and t["moment"] == first // 5 * 5
        assert "paused" in p.js("document.getElementById('status').textContent")
        assert p.js("location.search").startswith(f"?at={utc(t['moment']):%Y-%m-%dT%H:%M:%S}Z")
        assert p.js("document.getElementById('play-pause').getAttribute('aria-pressed')") == "true"
    finally:
        p.close()


def test_a_press_of_resume_and_of_space_while_loading_is_kept(base, browser):
    p = Loading(browser, base, f"/?at={WEEKDAY_0800}&resume=60", routes=[("**/viewer/schedule-tables.zip*", delay(1.5))])
    try:
        p.wait("window.__viewer.state !== null && !window.__viewer.ready")
        p.page.click("#play-pause")
        assert p.js("document.getElementById('play-pause').getAttribute('aria-pressed')") == "false"
        assert p.js("document.getElementById('status').textContent") == "60x"
        # Space twice and once more: the last press wins, and none is lost.
        for _ in range(2):
            p.page.keyboard.press(" ")
        assert p.js("document.getElementById('play-pause').getAttribute('aria-pressed')") == "false"
        p.wait("window.__viewer.running", timeout=120000)
        assert p.js("window.__viewer.time.playing") is True
        p.wait("window.__viewer.state.fleet.drawnTime(performance.now()) > Date.parse('2027-03-01T08:00:30Z') / 1000",
               timeout=30000)
        assert p.js("location.search").endswith("&speed=60")
    finally:
        p.close()


def test_coming_back_to_the_page_reads_at_once(base, browser):
    """A positions read held while the page is hidden, as a phone that sleeps can hold one: shown again, the
    viewer gives it up and reads at once, and the clock runs on without waiting out the read's limit."""
    p = Loading(browser, base, f"/?at={WEEKDAY_0800}&speed=60")
    try:
        p.wait("window.__viewer.running")
        p.page.route("**/gtfs-rt/vehicle-positions*", p.hold)
        p.page.wait_for_timeout(2000)
        assert p.held, "no read was held"
        p.js("window.__hidden = true; document.dispatchEvent(new Event('visibilitychange'))")
        held = len(p.held)
        p.page.wait_for_timeout(3000)
        assert len(p.held) == held, "the viewer polled while hidden"
        stopped = p.js("window.__viewer.state.fleet.tCur")
        updates = p.js("window.__viewer.updates")
        p.page.unroute("**/gtfs-rt/vehicle-positions*")
        p.js("window.__hidden = false; document.dispatchEvent(new Event('visibilitychange'))")
        p.wait(f"window.__viewer.updates > {updates}", timeout=3000)   # far less than the 10 s limit
        # Under the long gap rule every vehicle is drawn at its newest position, and the clock runs on.
        p.wait(f"window.__viewer.state.fleet.drawnTime(performance.now()) > {stopped} + 120", timeout=10000)
        assert p.js("window.__viewer.reconnecting") is False and p.js("window.__viewer.problem") is None
    finally:
        p.close()


def test_coming_back_retries_a_failed_step(base, browser):
    p = Loading(browser, base, f"/?at={WEEKDAY_0800}", routes=[("**/viewer/buildings.geojson*", fail_with(503))])
    try:
        p.wait("window.__viewer.problem !== null")
        p.page.unroute("**/viewer/buildings.geojson*")
        p.js("window.__hidden = true; document.dispatchEvent(new Event('visibilitychange'))")
        p.js("window.__hidden = false; document.dispatchEvent(new Event('visibilitychange'))")
        p.wait("window.__viewer.running")
    finally:
        p.close()


# A detoured bus whose detour has not been read (specs/screens/map-viewer.md#vehicles, off every known path).
SCHEDULED_SHAPE = "window.__viewer.state.schedule.shapes.get(window.__viewer.state.schedule.trips.get('%s').shape)"
OFF_PATH_SAMPLE = """(id) => { const st = window.__viewer.state, f = st.fleet; f.interpolate(performance.now());
  const i = f.list.findIndex((v) => v.id === id); if (i < 0) return null; const v = f.list[i];
  return { lon: f.positions[i * 2], lat: f.positions[i * 2 + 1], free: Boolean(v.free),
           scheduled: Boolean(v.trip) && v.shape === st.schedule.shapes.get(v.trip.shape),
           status: document.getElementById('status').textContent, check: f.check(performance.now()) }; }"""


# Moments when route 7 bus #2 is on its East 6th Avenue detour (10:01:33 to 10:09:01 on 2026-12-17), far from its
# route. The test steps through them as fixed moments, so nothing depends on how fast the page loads or polls.
OFF_PATH_MOMENTS = ["2026-12-17T10:04:00Z", "2026-12-17T10:05:00Z", "2026-12-17T10:06:00Z", "2026-12-17T10:07:00Z"]


@pytest.mark.parametrize("how", ["refused", "stalled"])
def test_a_detoured_bus_is_never_drawn_off_its_detour_when_trip_updates_are_missing(base, browser, how):
    """The trip updates read that carries the detour's shape fails or stalls past its limit: at each moment the bus is
    drawn where the feed reports it, on its detour and off its regular route, never projected onto the route, and
    the status line says so. Once the trip updates are read, it is back on its detour's shape."""
    detour = modified_shape(base, DETOUR_MOMENT)
    route_shape = SCHEDULED_SHAPE % DETOUR_TRIP
    # The read's own 10 s limit: a shorter one could also give up a slow positions read on a busy machine.
    p = Loading(browser, base, f"/?at={OFF_PATH_MOMENTS[0]}&resume=60",
                routes=[("**/gtfs-rt/trip-updates*", (lambda route: route.fulfill(status=503, body="{}"))
                         if how == "refused" else "hold")])
    try:
        for k, at in enumerate(OFF_PATH_MOMENTS):
            if k:
                p.page.click("#step-forward")   # one minute: the next fixed moment
            t = epoch_of(at)
            # Bounded wait on what the viewer reports, not on samples landing in a window.
            p.wait(f"window.__viewer.state.fleet && window.__viewer.state.fleet.tCur === {t} && !window.__viewer.time.pending"
                   " && document.getElementById('status').textContent.includes('drawn where reported')", timeout=60000)
            p.page.wait_for_timeout(300)   # past the step's slide
            s = p.js(f"({OFF_PATH_SAMPLE})('{DETOUR_BUS}')")
            assert s and s["free"], (at, s)
            assert distance_to_line(detour, s["lon"], s["lat"]) < 1, (at, s)          # on its detour
            assert p.js(f"distanceToShape({route_shape}, {s['lon']}, {s['lat']})") > 3, (at, s)   # off its route
            assert s["check"]["offPath"] == 1 and s["check"]["offPathNotAtFeed"] == 0, s["check"]
            assert s["check"]["maxOffShapeM"] < 0.5, s["check"]
            assert "Trip updates not read" in s["status"], s["status"]
            assert "1 vehicle drawn where reported: its path is not known" in s["status"], s["status"]
        # The trip updates come back: one step on, the bus is on its detour's shape again, and the lines clear.
        p.page.unroute("**/gtfs-rt/trip-updates*")
        p.page.click("#step-forward")
        p.wait(f"(() => {{ const v = window.__viewer.state.fleet.byId.get('{DETOUR_BUS}'); return v && !v.free"
               " && !document.getElementById('status').textContent.includes('not read'); })()", timeout=60000)
        p.page.wait_for_timeout(300)
        s = p.js(f"({OFF_PATH_SAMPLE})('{DETOUR_BUS}')")
        assert not s["free"] and not s["scheduled"] and distance_to_line(detour, s["lon"], s["lat"]) < 1, s
        assert "drawn where reported" not in s["status"] and "Trip updates not read" not in s["status"]
        assert s["check"]["offPath"] == 0
    finally:
        p.close()


def test_no_vehicle_is_off_its_path_when_the_feeds_are_read(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}&speed=60")
    try:
        p.updates(4)
        check = p.js("window.__viewer.state.fleet.check(performance.now())")
        assert check["offPath"] == 0 and check["vehicles"] > 0, check
        p.clean(base)
    finally:
        p.close()


def test_drawn_positions_are_never_read_empty_after_an_update(base, browser):
    """Taking an update replaces the position arrays. Read before the next frame, as the page's checks and picking
    may, every vehicle is where the rules put it, never at the empty value 0, 0, the middle of the island
    (specs/screens/map-viewer.md#vehicle-layer). Under load, a read between an update and the next frame found the
    detoured bus 800.4 m off its detour: the distance from 0, 0 to the detour."""
    p = Page(browser, f"{base}/?at={DETOUR_MOMENT}")
    try:
        ready(p)
        out = p.js("""async () => {
          const st = window.__viewer.state;
          const read = async (at) => { const r = await fetch(`/gtfs-rt/vehicle-positions?at=${at}`);
            return FeedMessage.toObject(FeedMessage.decode(new Uint8Array(await r.arrayBuffer())), { longs: Number, enums: String, defaults: false }); };
          const res = [];
          const look = (f, how) => f.list.forEach((v, i) => {
            const lon = f.positions[i * 2], lat = f.positions[i * 2 + 1];
            // On its shape, or, off every known path, exactly where the feed reports it. A vehicle may truly stand at
            // 0, 0: Origin station is there.
            const r = v.vp.position;
            res.push({ how, id: v.id, at: [lon, lat],
                       off: v.free ? Math.hypot(lon - r.longitude, lat - r.latitude) * 111320 : distanceToShape(v.shape, lon, lat) });
          });
          const f = new Fleet(st.schedule, 60, st.disruptions);
          f.ingest(await read('2026-12-17T10:05:00Z'), 1000); look(f, 'first update');
          f.ingest(await read('2026-12-17T10:06:00Z'), 2000); look(f, 'next update');
          f.place(await read('2026-12-17T10:07:00Z'), 3000, 250); look(f, 'fixed moment');
          return res; }""")
        assert len(out) > 100
        bad = [r for r in out if r["off"] > 0.5]
        assert bad == [], bad[:5]
        p.clean(base)
    finally:
        p.close()


# Vehicles not in service, drawn ghosted (specs/behaviors/non-revenue.md#the-viewer). Every test sets its moments
# before the page opens and waits on what the page reports, never on the wall clock.

DEADHEAD_AT = "2027-03-01T04:43:00Z"   # a Monday: buses have just left Waypoint Garage, and nothing is in service yet
MOVING_AT = "2027-03-01T04:44:00Z"     # the same buses on the roads at 20 km/h
WAYPOINT_GARAGE = (0.02432, 0.00066)   # the middle of its site

# Every vehicle as drawn: whether it is ghosted, its look and its position.
DRAWN_ALL = """() => { const f = window.__viewer.state.fleet; f.interpolate(performance.now());
  return f.list.map((v, i) => ({ id: v.id, ghost: f.ghostly(v), trip: v.trip ? v.trip.id : null, mode: v.mode,
    lon: f.positions[i * 2], lat: f.positions[i * 2 + 1], rgba: Array.from(f.colors.slice(i * 4, i * 4 + 4)),
    halo: f.halos[i], size: f.sizes[i], grey: GHOST[v.mode], px: ICON_PX[v.mode] })); }"""


def flagged(base, at, prefix=""):
    return feed_json(base, "vehicle-positions", f"{at}&non_revenue=1", prefix)


def position_reads(p):
    return [u for u in p.requests if "/gtfs-rt/vehicle-positions" in u]


def metres(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1]) * 111320


def test_ghosted_pull_outs_leave_waypoint_garage_by_default(base, browser):
    feed = flagged(base, DEADHEAD_AT)
    out = {e["id"]: e["vehicle"] for e in feed["entity"] if "trip" not in e["vehicle"]}
    near = [i for i, v in out.items() if i.startswith("bus/")
            and metres((v["position"]["longitude"], v["position"]["latitude"]), WAYPOINT_GARAGE) < 300]
    assert near and len(out) == len(feed["entity"]), "no pull-out leaving Waypoint Garage, or a vehicle in service"
    p = Page(browser, f"{base}/?at={DEADHEAD_AT}")
    try:
        p.updates(1)
        drawn = p.page.evaluate(DRAWN_ALL)
        assert {d["id"] for d in drawn} == set(out)
        for d in drawn:
            # Ghosted: its mode's marker and size, from the id, in its mode's grey, translucent, with a fainter outline.
            assert d["ghost"] and d["trip"] is None and d["mode"] == d["id"].split("/")[0]
            assert d["rgba"][:3] == d["grey"] and 0 < d["rgba"][3] < 255 and 0 < d["halo"] < 255 and d["size"] == d["px"]
            r = out[d["id"]]["position"]
            assert metres((d["lon"], d["lat"]), (r["longitude"], r["latitude"])) < 0.5
        reads = position_reads(p)
        assert reads and all("non_revenue=1" in u for u in reads)
        assert not [u for u in p.requests if "non_revenue" in u and "/gtfs-rt/vehicle-positions" not in u]
        assert "non_revenue" not in p.js("location.href") and "non_revenue" not in p.js("window.__viewer.link()")
        # Counted apart: none is in service.
        status = p.js("document.getElementById('status').textContent")
        assert status.startswith(f"No vehicles in service at this time · {len(out)} not in service"), status
        assert p.js("window.__viewer.state.fleet.inService") == 0
        assert p.js("document.getElementById('deadheads-toggle').checked") is True
        p.clean(base)
    finally:
        p.close()
    q = Page(browser, f"{base}/?at={DEADHEAD_AT}&deadheads=0")
    try:
        q.updates(1)
        assert q.js("window.__viewer.state.fleet.list.length") == 0
        assert not [u for u in q.requests if "non_revenue" in u]
        assert q.js("document.getElementById('deadheads-toggle').checked") is False
        assert "not in service" not in q.js("document.getElementById('status').textContent")
        q.clean(base)
    finally:
        q.close()


def test_the_deadheads_control_hides_them_and_a_copied_link_keeps_it_off(base, browser):
    p = Page(browser, f"{base}/?at={DEADHEAD_AT}&seed=7")
    try:
        p.updates(1)
        settle(p)
        assert p.js("window.__viewer.state.fleet.notInService") > 0
        reads = len(position_reads(p))
        p.page.uncheck("#deadheads-toggle")
        # Off at once, without waiting for a read.
        assert p.js("window.__viewer.state.fleet.list.length") == 0
        assert "not in service" not in p.js("document.getElementById('status').textContent")
        link = p.js("window.__viewer.link()")
        assert p.js("location.href") == link
        assert re.fullmatch(re.escape(base) + r"/\?at=2027-03-01T04:43:00Z&seed=7&deadheads=0(#.*)?", link), link
        # Reads from here on carry no flag: the moment read again, and a step.
        p.page.click("#step-forward")
        settle(p)
        later = position_reads(p)[reads:]
        assert later and not [u for u in later if "non_revenue" in u], later
        assert p.js("window.__viewer.state.fleet.list.length") == 0
        assert "deadheads=0" in p.js("location.href")
        # The copied link opens with the control off.
        q = Page(browser, p.js("window.__viewer.link()"))
        try:
            q.updates(1)
            assert q.js("document.getElementById('deadheads-toggle').checked") is False
            assert q.js("window.__viewer.state.fleet.list.length") == 0
            assert not [u for u in q.requests if "non_revenue" in u]
            q.clean(base)
        finally:
            q.close()
        # On again: the paused moment is read again with the flag, and the ghosts come back.
        reads = len(position_reads(p))
        p.page.check("#deadheads-toggle")
        p.page.wait_for_function("window.__viewer.state.fleet.notInService > 0", timeout=60000)
        assert all("non_revenue=1" in u for u in position_reads(p)[reads:])
        assert "deadheads" not in p.js("location.href")
        p.clean(base)
    finally:
        p.close()


def test_a_deadheading_vehicle_card_says_it_is_not_in_service(base, browser):
    feed = flagged(base, MOVING_AT)
    spots = {}
    for e in feed["entity"]:
        pos = e["vehicle"]["position"]
        spots.setdefault((round(pos["longitude"], 5), round(pos["latitude"], 5)), []).append(e)
    # A bus on the move, alone where it is, so a click finds it.
    alone = [es[0] for es in spots.values() if len(es) == 1 and es[0]["id"].startswith("bus/")
             and "trip" not in es[0]["vehicle"] and es[0]["vehicle"]["position"].get("speed", 0) > 1]
    assert alone
    bus = alone[0]
    speed = round(bus["vehicle"]["position"]["speed"] * 3.6)
    p = Page(browser, f"{base}/?at={MOVING_AT}")
    try:
        p.updates(1)
        card = click_vehicle(p, bus["id"])
        assert card.splitlines()[0] == bus["vehicle"]["vehicle"]["label"], card
        assert "Bus · Not in service" in card and f"Moving at {speed} km/h" in card and f"vehicle {bus['id']}" in card
        assert "trip" not in card.lower() and "To " not in card and "Route" not in card
        p.clean(base)
    finally:
        p.close()


# A fresh Fleet fed real snapshots of the flagged feed arriving at given real times, sampled every `stepMs`. The bound
# comes from the feed alone: for each vehicle the fastest it travels between two reports, along its trip's shape on
# one trip, along the rest of its trip and on in a straight line when its trip ends, else in a straight line. It
# returns every vehicle's states over time, so a test sees a pull-out become a trip.
GHOST_DRIVE = """async ([events, speed, stepMs]) => {
  const sch = window.__viewer.state.schedule;
  const feeds = [];
  for (const [at, arrival] of events) {
    const r = await fetch(`/gtfs-rt/vehicle-positions?at=${at}&non_revenue=1`);
    feeds.push([FeedMessage.toObject(FeedMessage.decode(new Uint8Array(await r.arrayBuffer())),
                                     { longs: Number, enums: String, defaults: false }), arrival]);
  }
  const vmax = new Map(), feedAt = new Map(), M = 111320;
  for (const [feed] of feeds) {
    const t = Number(feed.header.timestamp);
    for (const e of feed.entity || []) {
      const vp = e.vehicle, id = vp.vehicle.id, pt = [vp.position.longitude, vp.position.latitude];
      const trip = vp.trip ? sch.trips.get(vp.trip.tripId) : null, shape = trip ? sch.shapes.get(trip.shape) : null;
      const p = feedAt.get(id);
      let s = shape ? projectForward(shape, pt[0], pt[1], p && p.trip === trip ? p.s : 0) : 0, along = null;
      if (p && trip && p.trip === trip) along = s - p.s;
      else if (p && p.trip && !trip) {
        const end = onRestOfShape(p.shape, pt[0], pt[1], p.s) ? projectForward(p.shape, pt[0], pt[1], p.s) : p.shape.length;
        const q = pointAt(p.shape, end, 0, { lon: 0, lat: 0, bearing: 0, seg: 0 });
        along = end - p.s + Math.hypot(q.lon - pt[0], q.lat - pt[1]) * M;
      } else if (p && trip && p.trip && onRestOfShape(p.shape, pt[0], pt[1], p.s)) along = projectForward(p.shape, pt[0], pt[1], p.s) - p.s;
      else if (p) along = Math.hypot(p.pt[0] - pt[0], p.pt[1] - pt[1]) * M;
      if (along !== null && t > p.t) vmax.set(id, Math.max(vmax.get(id) || 0, along / (t - p.t)));
      feedAt.set(id, { trip, shape, s, t, pt });
    }
  }
  const f = new Fleet(sch, speed, null);
  const out = { samples: 0, overBound: [], states: {}, empty: 0, offPath: 0, dup: 0, ahead: 0, behind: 0, fast: 0,
                inService: [], notInService: [] };
  let k = 0, prev = new Map();
  const end = feeds[feeds.length - 1][1] + 2000;
  for (let now = feeds[0][1]; now <= end; now += stepMs) {
    while (k < feeds.length && feeds[k][1] <= now) {
      const feed = feeds[k][0];
      f.ingest(feed, feeds[k][1]);
      out.inService.push([f.inService, (feed.entity || []).filter((e) => e.vehicle.trip).length]);
      out.notInService.push([f.notInService, (feed.entity || []).filter((e) => !e.vehicle.trip).length]);
      k++;
    }
    const c = f.check(now);
    out.ahead += c.aheadOfLatestUpdate; out.behind += c.behindPreviousDrawn; out.fast += c.fasterThanBound;
    if (c.maxOffShapeM > 0.5) out.offPath++;
    if (new Set(f.list.map((v) => v.id)).size !== f.list.length) out.dup++;
    const cur = new Map();
    f.list.forEach((v, i) => {
      const lon = f.positions[i * 2], lat = f.positions[i * 2 + 1];
      // The array's empty value, where the rules put no vehicle. A vehicle may truly stand at 0, 0: Origin is there.
      if (lon === 0 && lat === 0 && distanceToShape(v.drawShape || v.shape, 0, 0) > 0.5) out.empty++;
      const state = f.ghostly(v) ? 'ghost' : 'trip';
      const seq = out.states[v.id] || (out.states[v.id] = []);
      if (seq[seq.length - 1] !== state) seq.push(state);
      const p = prev.get(v.id);
      if (p) {
        const moved = Math.hypot(lon - p[0], lat - p[1]) * M;
        const bound = 2 * speed * (vmax.get(v.id) || 0) * stepMs / 1000 + 0.5;
        if (moved > bound) out.overBound.push({ id: v.id, now, moved, bound, from: p[2], to: state });
      }
      cur.set(v.id, [lon, lat, state]);
    });
    prev = cur;
    out.samples++;
  }
  out.final = f.list.map((v, i) => ({ id: v.id, trip: v.trip ? v.trip.id : null, lon: f.positions[i * 2],
    lat: f.positions[i * 2 + 1], off: v.trip ? distanceToShape(v.shape, f.positions[i * 2], f.positions[i * 2 + 1]) : null }));
  out.overBoundCount = out.overBound.length;
  out.overBound = out.overBound.slice(0, 10);
  return out;
}"""


def early(m):
    """Minutes from 04:00 on Monday 2027-03-01."""
    return f"2027-03-01T{4 + m // 60:02d}:{m % 60:02d}:00Z"


def test_a_pull_out_becomes_a_trip_on_screen_without_a_jump(base, browser):
    """Pull-outs from 04:48 to 05:25, one update a simulated minute arriving unevenly, as at 60 times, sampled every
    20 ms: each vehicle is one marker from the depot to its first stop and on into service, ghosted, then in its
    route's colour, never two markers, never moving faster than the bound, and never read at 0, 0."""
    feeds = [flagged(base, early(m)) for m in (54, 55)]
    was = {e["id"] for e in feeds[0]["entity"] if "trip" not in e["vehicle"]}
    now = {e["id"] for e in feeds[1]["entity"] if "trip" in e["vehicle"]}
    assert "bus/1017" in was & now   # a pull-out reaching its first stop at 04:55
    p = Page(browser, f"{base}/?at={early(48)}&deadheads=0")
    try:
        p.updates(1)
        out = p.page.evaluate(GHOST_DRIVE, [[[early(m), 1000.0 * (1 + i) + 300 * (i % 3)]
                                             for i, m in enumerate(range(48, 86))], 60, 20])
        assert out["overBoundCount"] == 0, f"{out['overBoundCount']} jumps beyond the bound, e.g. {out['overBound']}"
        assert out["ahead"] == 0 and out["behind"] == 0 and out["fast"] == 0, out
        assert out["offPath"] == 0 and out["dup"] == 0 and out["empty"] == 0, out
        # The panel's counts are the feed's: in service, and apart from it, not in service.
        assert all(a == b for a, b in out["inService"]) and all(a == b for a, b in out["notInService"])
        into = [i for i, s in out["states"].items() if s[:2] == ["ghost", "trip"]]
        back = [i for i, s in out["states"].items() if "trip" in s and s.index("trip") < len(s) - 1]
        assert "bus/1017" in into and len(into) >= 20, out["states"]
        assert back, "no vehicle went out of service after a trip"
        final = {v["id"]: v for v in out["final"]}
        assert final["bus/1017"]["trip"] and final["bus/1017"]["off"] < 0.5
        p.clean(base)
    finally:
        p.close()


# Counts, each frame of the page itself, the vehicles that change from ghosted to in service, and jumps as SAMPLER does.
INTO_SERVICE = """() => {
  const st = window.__viewer.state, w = window.__ghosts = { into: [], jumps: [], ahead: 0, behind: 0, fast: 0, ghosts: 0, frames: 0 };
  let last = new Map();
  const frame = () => {
    const f = st.fleet, now = performance.now(), c = f.check(now);
    w.ahead += c.aheadOfLatestUpdate; w.behind += c.behindPreviousDrawn; w.fast += c.fasterThanBound;
    w.ghosts = Math.max(w.ghosts, c.notInService);
    const cur = new Map();
    f.list.forEach((v, i) => {
      const lon = f.positions[i * 2], lat = f.positions[i * 2 + 1], g = f.ghostly(v), p = last.get(v.id);
      if (p) {
        const d = Math.hypot(lon - p[0], lat - p[1]) * 111320, dt = (now - p[2]) / 1000;
        if (d > 150 && d / dt > 3000) w.jumps.push({ id: v.id, d, dt, ghost: g });
        if (p[3] && !g) w.into.push(v.id);
      }
      cur.set(v.id, [lon, lat, now, g]);
    });
    last = cur;
    w.frames++;
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
}"""


def test_the_motion_check_holds_with_deadheads_showing(base, browser):
    """The page at 60 times from 04:52 until three vehicles have gone into service from a pull-out and ten frames are drawn: nothing jumps, and
    Fleet.check finds nothing ahead, behind or too fast."""
    p = Page(browser, f"{base}/?at=2027-03-01T04:52:00Z&speed=60")
    try:
        p.updates(2)
        p.js(INTO_SERVICE)
        p.page.wait_for_function("window.__ghosts.into.length >= 3 && window.__ghosts.frames > 10", timeout=180000)
        w = p.js("window.__ghosts")
        assert w["ghosts"] > 0 and w["frames"] > 10
        assert w["jumps"] == [], w["jumps"][:10]
        assert w["ahead"] == 0 and w["behind"] == 0 and w["fast"] == 0, w
        assert all("non_revenue=1" in u for u in position_reads(p))
        p.clean(base)
    finally:
        p.close()


def test_a_page_showing_deadheads_reconnects_by_itself(base, browser):
    """The loading line, the read limits and Reconnecting are the same with the flag in the request."""
    p = Loading(browser, base, "/?at=2027-03-01T04:50:00Z&speed=60")
    reads = []
    p.page.on("request", lambda r: reads.append(r.url) if "/gtfs-rt/vehicle-positions" in r.url else None)
    try:
        p.wait("window.__viewer.running")
        p.page.route("**/gtfs-rt/vehicle-positions*", lambda route: route.abort("failed"))
        p.wait("window.__viewer.reconnecting", timeout=30000)
        assert "Reconnecting" in p.js("document.getElementById('status').textContent")
        updates = p.js("window.__viewer.updates")
        p.page.unroute("**/gtfs-rt/vehicle-positions*")
        p.wait("!window.__viewer.reconnecting", timeout=30000)
        p.wait(f"window.__viewer.updates > {updates} && window.__viewer.state.fleet.notInService > 0", timeout=30000)
        assert reads and all("non_revenue=1" in u for u in reads)
        assert p.js("window.__viewer.errors") == []
    finally:
        p.close()


def test_drawn_deadheads_are_never_read_empty_after_an_update(base, browser):
    """As test_drawn_positions_are_never_read_empty_after_an_update, through pull-outs reaching their first stops."""
    p = Page(browser, f"{base}/?at={early(54)}")
    try:
        p.updates(1)
        out = p.js("""async () => {
          const st = window.__viewer.state;
          const read = async (at) => { const r = await fetch(`/gtfs-rt/vehicle-positions?at=${at}&non_revenue=1`);
            return FeedMessage.toObject(FeedMessage.decode(new Uint8Array(await r.arrayBuffer())), { longs: Number, enums: String, defaults: false }); };
          const res = [];
          const look = (f, how) => f.list.forEach((v, i) => {
            const lon = f.positions[i * 2], lat = f.positions[i * 2 + 1];
            res.push({ how, id: v.id, ghost: f.ghostly(v), off: distanceToShape(v.drawShape || v.shape, lon, lat) });
          });
          const f = new Fleet(st.schedule, 60, st.disruptions);
          f.ingest(await read('2027-03-01T04:54:00Z'), 1000); look(f, 'first update');
          f.ingest(await read('2027-03-01T04:55:00Z'), 2000); look(f, 'next update');
          f.place(await read('2027-03-01T04:56:00Z'), 3000, 250); look(f, 'fixed moment');
          return res; }""")
        assert len(out) > 50 and any(r["ghost"] for r in out)
        bad = [r for r in out if r["off"] > 0.5]
        assert bad == [], bad[:5]
        p.clean(base)
    finally:
        p.close()


# The feeds list (specs/screens/map-viewer.md#feeds).

FEED_PATHS = {
    "Vehicle positions": ("/gtfs-rt/vehicle-positions", "realtime"),
    "Trip updates": ("/gtfs-rt/trip-updates", "realtime"),
    "Alerts": ("/gtfs-rt/alerts", "realtime"),
    "GTFS Schedule": ("/gtfs/schedule.zip", "file"),
    "TODS operations": ("/gtfs/tods.zip", "dated"),
    "Base map": ("/world/map.geojson", "file"),
    "Line alignments": ("/world/alignments.geojson", "file"),
    "Street model": ("/world/streets.geojson", "file"),
}
NEVER_IN_A_FEED_LINK = ("non_revenue", "deadheads", "resume", "speed", "from=")

SHOWN_FEEDS = """() => [...document.querySelectorAll('#feeds li[data-feed]')].map((li) => {
  const a = li.querySelector('.feed-open'), c = li.querySelector('.feed-copy');
  return { name: li.querySelector('.feed-name').firstChild.textContent.trim(), path: li.querySelector('.feed-path').textContent,
           open: a.getAttribute('href'), openText: a.textContent, openLabel: a.getAttribute('aria-label'),
           download: a.hasAttribute('download'), target: a.getAttribute('target'), copyLabel: c.getAttribute('aria-label') };
})"""


def expected_feed(name, at=None, prefix="", named=""):
    """A feed's link by the spec: the prefix, the path, `at` and the named profile and seed on realtime links, `date` on
    TODS operations, nothing on the other files."""
    path, kind = FEED_PATHS[name]
    q = []
    if kind == "realtime":
        q += [f"at={at}"] if at else []
        q += [named] if named else []
    elif kind == "dated" and at:
        q.append(f"date={at[:10]}")
    return f"{prefix}{path}{'?' + '&'.join(q) if q else ''}"


def status_of(url):
    with urllib.request.urlopen(url, timeout=120) as r:
        r.read()
        return r.status


def check_feeds(p, base, at=None, prefix="", named="", rows=None):
    """Every feed shown is the spec's link, its buttons name it, and it and its JSON answer 200. `rows` are the rows
    as read in one go (SHOWN_FEEDS), when the caller took `at` from them; else they are read here."""
    rows = p.js(SHOWN_FEEDS) if rows is None else rows
    assert [r["name"] for r in rows] == list(FEED_PATHS)
    for r in rows:
        want = expected_feed(r["name"], at, prefix, named)
        assert r["path"] == want, r
        assert r["copyLabel"] == f"Copy the {r['name']} link"
        if FEED_PATHS[r["name"]][1] == "realtime":
            assert (r["openText"], r["open"], r["target"]) == ("JSON", f"{want}{'&' if '?' in want else '?'}format=json", "_blank")
            assert r["openLabel"] == f"{r['name']} as JSON" and not r["download"]
        else:
            assert (r["openText"], r["open"], r["download"]) == ("Get", want, True)
            assert r["openLabel"] == f"Get {r['name']}"
        for link in (r["path"], r["open"]):
            assert not any(x in link for x in NEVER_IN_A_FEED_LINK), link
            assert status_of(f"{base}{link}") == 200, link
    version = p.js("document.querySelector('#feeds .feeds-version').getAttribute('href')")
    assert version == f"{prefix}/version{'?' + named if named else ''}" and status_of(f"{base}{version}") == 200
    return rows


def test_the_feeds_list_links_every_feed_by_the_rules(base, browser):
    """Paused: this time names the paused moment and follows a step; now names no time. Opening the list closes the
    legend and starts no work on the map; Alerts closes it. The page's resume and deadheads never reach a link."""
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}&resume=60&deadheads=0", width=1024, height=700)
    try:
        p.updates(1)
        settle(p)
        p.page.wait_for_function("window.__viewer.running", timeout=120000)
        assert not p.js("document.getElementById('legend').hidden"), "the legend starts open on a wide screen"
        assert p.js("document.getElementById('feeds').hidden")
        p.page.click("#feeds-toggle")
        assert p.js("[document.getElementById('feeds').hidden, document.getElementById('feeds-toggle').getAttribute('aria-expanded'),"
                    " document.getElementById('legend').hidden, document.getElementById('legend-toggle').getAttribute('aria-expanded')]") \
            == [False, "true", True, "false"]
        # Nothing on the map: a paused map stays idle with the list open.
        p.page.evaluate("new Promise((done) => { const m = window.__viewer.state.map; m.once('idle', done); m.triggerRepaint(); })")
        assert p.page.evaluate(FRAMES_IN, 2000) == 0, "the map drew with the list open"
        check_feeds(p, base, at=WEEKDAY_0800)
        # Sizes from the service's HEAD answers, one per file, once.
        p.page.wait_for_function("[...document.querySelectorAll('#feeds .feed-size')].every((s) => s.textContent)", timeout=60000)
        sizes = p.js("[...document.querySelectorAll('#feeds .feed-size')].map((s) => s.textContent)")
        assert len(sizes) == 5 and all(re.fullmatch(r"\d+(\.\d)? (kB|MB)( gzipped)?", s) for s in sizes), sizes
        # A step moves the moment the links name.
        p.page.click("#step-forward")
        settle(p)
        p.page.wait_for_function("document.querySelector('#feeds .feed-path').textContent.endsWith('08:01:00Z')", timeout=10000)
        check_feeds(p, base, at="2027-03-01T08:01:00Z")
        # Now: no time on any link.
        p.page.check("#feeds input[value=now]")
        check_feeds(p, base)
        p.page.check("#feeds input[value=moment]")
        check_feeds(p, base, at="2027-03-01T08:01:00Z")
        # Opening another of the row's lists closes the feeds list, and opening it again closes that one.
        p.page.click("#alerts-toggle")
        assert p.js("[document.getElementById('feeds').hidden, document.getElementById('feeds-toggle').getAttribute('aria-expanded')]") \
            == [True, "false"]
        p.page.click("#feeds-toggle")
        assert p.js("[document.getElementById('alerts').hidden, document.getElementById('feeds').hidden]") == [True, False]
        p.page.click("#feeds-toggle")
        assert p.js("document.getElementById('feeds').hidden")
        # One HEAD for each file the page does not read itself, across three openings, and nothing else.
        asked = [(m, u) for m, u in p.methods if "/gtfs/" in u or "/world/" in u and "/world/map" not in u and "/world/alignments" not in u]
        assert sorted(asked) == [("HEAD", f"{base}/gtfs/schedule.zip"), ("HEAD", f"{base}/gtfs/tods.zip?date=2027-03-01"),
                                 ("HEAD", f"{base}/world/streets.geojson")], asked
        heads = [u for m, u in p.methods if m == "HEAD"]
        assert len(heads) == 5 and len(set(heads)) == 5, heads
        p.clean(base)
    finally:
        p.close()


def test_feed_links_while_playing_name_the_moment_on_the_clock(base, browser):
    """Playing, a link names the drawn time rounded down to the step, never speed or from, and follows the clock;
    Copy copies the full link at the press."""
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}&speed=60", permissions=["clipboard-read", "clipboard-write"])
    try:
        p.updates(3)
        p.page.wait_for_function("window.__viewer.running", timeout=120000)
        p.page.click("#feeds-toggle")
        fresh = p.js("""(() => { const f = window.__viewer.state.fleet, step = (t) => Math.floor(t / 5) * 5;
          const a = step(f.drawnTime(performance.now())), path = window.__viewer.feeds.path('Vehicle positions'),
                b = step(f.drawnTime(performance.now()));
          return { path, a, b, json: window.__viewer.feeds.path('Trip updates', true) }; })()""")
        iso = lambda t: f"{utc(t):%Y-%m-%dT%H:%M:%S}Z"
        assert fresh["path"] in (f"/gtfs-rt/vehicle-positions?at={iso(fresh['a'])}", f"/gtfs-rt/vehicle-positions?at={iso(fresh['b'])}")
        assert re.fullmatch(r"/gtfs-rt/trip-updates\?at=2027-03-01T08:\d\d:\d[05]Z&format=json", fresh["json"]), fresh
        # The rows are read once, and the moment is taken from them: the list may be rewritten between two reads.
        rows = p.js(SHOWN_FEEDS)
        first = rows[0]["path"]
        at = first.split("at=")[1]
        check_feeds(p, base, at=at, rows=rows)
        # The links shown follow the clock, checked once a second.
        p.page.wait_for_function(f"document.querySelector('#feeds .feed-path').textContent !== {json.dumps(first)}", timeout=15000)
        # Copy takes the moment at the press.
        before = p.js("Math.floor(window.__viewer.state.fleet.drawnTime(performance.now()) / 5) * 5")
        p.page.click("#feeds li[data-feed='0'] .feed-copy")
        p.page.wait_for_function("document.getElementById('feeds-said').textContent !== ''", timeout=5000)
        after = p.js("Math.floor(window.__viewer.state.fleet.drawnTime(performance.now()) / 5) * 5")
        copied = p.js("navigator.clipboard.readText()")
        assert p.js("document.querySelector(\"#feeds li[data-feed='0'] .feed-copy\").textContent") == "Copied"
        assert p.js("document.getElementById('feeds-said').textContent") == "Vehicle positions link copied"
        moment = copied.split("at=")[1]
        assert copied == f"{base}/gtfs-rt/vehicle-positions?at={moment}" and before <= datetime.fromisoformat(moment).timestamp() <= after
        assert status_of(copied) == 200
        # One moment for the whole list: with the clock a step on at every reading of it, a row's path, its JSON
        # link and every other row still name the same moment.
        p.js("""(() => { const f = window.__viewer.state.fleet, drawn = f.drawnTime.bind(f); let n = 0;
          f.drawnTime = (now) => drawn(now) + 5 * n++; })()""")
        shown = p.js("document.querySelector('#feeds .feed-path').textContent")
        p.page.wait_for_function(f"document.querySelector('#feeds .feed-path').textContent !== {json.dumps(shown)}", timeout=5000)
        rows = p.js(SHOWN_FEEDS)
        check_feeds(p, base, at=rows[0]["path"].split("at=")[1], rows=rows)
        p.clean(base)
    finally:
        p.close()


@pytest.mark.parametrize("query, prefix, named", [
    ("", "/p/baseline", ""),
    ("&profile=baseline&seed=7", "", "profile=baseline&seed=7"),
])
def test_feed_links_carry_the_profile_and_seed_the_page_names(base, browser, query, prefix, named):
    p = Page(browser, f"{base}{prefix}/?at={WEEKDAY_0800}{query}")
    try:
        p.updates(1)
        p.page.click("#feeds-toggle")
        check_feeds(p, base, at=WEEKDAY_0800, prefix=prefix, named=named)
        p.page.check("#feeds input[value=now]")
        check_feeds(p, base, prefix=prefix, named=named)
        with urllib.request.urlopen(f"{base}{p.js('window.__viewer.feeds.version()')}", timeout=30) as r:
            v = json.load(r)
        assert (v["profile"], v["seed"]) == ("baseline", 7 if named else v["seed"])
        p.clean(base)
    finally:
        p.close()


def test_the_four_panel_buttons_fit_one_row_and_the_list_is_reached_with_tab(base, browser):
    for width, touch in ((1280, False), (390, True)):
        p = Page(browser, f"{base}/?at={WEEKDAY_0800}", width=width, height=800, has_touch=touch, is_mobile=touch)
        try:
            p.updates(1)
            row = p.js("[...document.querySelectorAll('#panel > .buttons > button')].map((b) => {"
                       " const r = b.getBoundingClientRect(); return [b.id, r.top, r.bottom, r.right]; })")
            assert [r[0] for r in row] == ["time-toggle", "legend-toggle", "alerts-toggle", "feeds-toggle"]
            assert len({round(r[1]) for r in row}) == 1, f"the buttons wrap at {width}: {row}"
            panel = p.js("document.getElementById('panel').getBoundingClientRect().right")
            assert all(r[3] <= panel for r in row)
            if touch:
                assert all(r[2] - r[1] >= 40 for r in row), row
            # By keyboard: Enter opens the list, and Tab reaches each feed's buttons.
            p.page.focus("#feeds-toggle")
            p.page.keyboard.press("Enter")
            assert not p.js("document.getElementById('feeds').hidden")
            reached = []
            for _ in range(8):
                p.page.keyboard.press("Tab")
                reached.append(p.js("document.activeElement.getAttribute('aria-label') || document.activeElement.textContent"))
            assert "Copy the Vehicle positions link" in reached and "Vehicle positions as JSON" in reached, reached
            p.clean(base)
        finally:
            p.close()


def test_copy_feed_link_falls_back_to_selecting_it(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}")
    try:
        p.updates(1)
        # The test origin is localhost, a secure context: stand in for plain http from another host.
        p.js("Object.defineProperty(window, 'isSecureContext', { value: false })")
        p.js("Object.defineProperty(navigator, 'clipboard', { value: undefined })")
        p.page.click("#feeds-toggle")
        p.page.click("#feeds li[data-feed='5'] .feed-copy")
        p.page.wait_for_function("document.getElementById('feeds-said').textContent !== ''", timeout=5000)
        shown, selected, button, said = p.js("""(() => { const li = document.querySelector("#feeds li[data-feed='5']");
          return [li.querySelector('.feed-path').textContent, getSelection().toString(), li.querySelector('.feed-copy').textContent,
                  document.getElementById('feeds-said').textContent]; })()""")
        assert shown == selected == f"{base}/world/map.geojson"
        assert (button, said) in (("Copied", "Base map link copied"), ("Selected", "Base map link selected: copy it"))
        p.page.wait_for_function("document.querySelector(\"#feeds li[data-feed='5'] .feed-copy\").textContent === 'Copy'", timeout=5000)
        p.clean(base)
    finally:
        p.close()


# Landing (specs/screens/map-viewer.md#landing): an address with neither `at` nor `speed` plays at 60 times from the
# real time the page loaded, and says so in the landing note. The real time decides how many vehicles run, so these
# tests check the clock and the motion rule, and count vehicles only through the rule's own check.

def positions_reads(p):
    return [u for u in p.requests if "/gtfs-rt/vehicle-positions" in u]


def query_of(url):
    from urllib.parse import parse_qs, urlsplit
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query, keep_blank_values=True).items()}


def wait_running(p):
    p.page.wait_for_function("window.__viewer.running || window.__viewer.errors.length", timeout=120000)


NOTE_SHOWN = "!document.getElementById('landing-note').hidden"


def test_a_plain_landing_plays_at_60_times_from_now(base, browser):
    loaded = time.time()
    p = Page(browser, f"{base}/")
    try:
        entries = p.js("history.length")
        p.updates(3)
        wait_running(p)
        assert p.js("[window.__viewer.time.playing, window.__viewer.time.speed]") == [True, 60]
        assert "60x" in p.js("document.getElementById('status').textContent")
        # The feeds are read as if the address said speed=60, from the real time the page loaded, with no `at`.
        for url in positions_reads(p):
            q = query_of(url)
            assert q.get("speed") == "60" and "at" not in q and q.get("non_revenue") == "1", url
            frm = datetime.fromisoformat(q["from"].replace("Z", "+00:00")).timestamp()
            assert loaded - 5 < frm < time.time(), url
        # The clock starts at the real time and runs at about 60 times it.
        d0, r0 = p.js("[window.__viewer.state.fleet.drawnTime(performance.now()), Date.now() / 1000]")
        assert loaded - 120 < d0 < r0 + 60 * (r0 - loaded) + 60
        p.page.wait_for_timeout(4000)
        d1, r1 = p.js("[window.__viewer.state.fleet.drawnTime(performance.now()), Date.now() / 1000]")
        assert 30 <= (d1 - d0) / (r1 - r0) <= 120, (d1 - d0) / (r1 - r0)
        # The address is left as loaded: no query, no history entry.
        assert p.js("location.search") == "" and p.js("history.length") == entries
        # The time form shows 60x.
        p.page.click("#time-toggle")
        assert p.js("document.getElementById('time-speed').value") == "60"
        # The motion rule holds from a cold landing.
        check = p.js("window.__viewer.state.fleet.check(performance.now())")
        assert check["aheadOfLatestUpdate"] == 0 and check["behindPreviousDrawn"] == 0, check
        assert check["fasterThanBound"] == 0 and check["offPath"] == 0 and check["maxOffShapeM"] < 0.5, check
        # Polling follows the rule for a fast clock: at most once a second, and a slow answer skips polls, never more.
        n0 = len(positions_reads(p))
        p.page.wait_for_timeout(5000)
        assert 1 <= len(positions_reads(p)) - n0 <= 6
        p.clean(base)
    finally:
        p.close()


@pytest.mark.parametrize("query, playing, speed, step", [
    ("?speed=0", False, 1, 5),
    ("?speed=1", True, 1, 5),
    ("?speed=10", True, 10, 10),
    (f"?at={WEEKDAY_0800}", False, 1, 5),
    (f"?at={WEEKDAY_0800}&resume=60", False, 60, 60),
    (f"?at={WEEKDAY_0800}&speed=300", True, 300, 300),
])
def test_a_speed_or_moment_in_the_address_is_kept_and_shows_no_note(base, browser, query, playing, speed, step):
    p = Page(browser, f"{base}/{query}")
    try:
        p.updates(1)
        wait_running(p)
        assert p.js("[window.__viewer.time.playing, window.__viewer.time.speed, window.__viewer.stepS()]") == [playing, speed, step]
        given = query_of(f"{base}/{query}")
        for url in positions_reads(p)[:1]:
            q = query_of(url)
            assert q.get("speed") == given.get("speed") and q.get("at") == given.get("at"), url
            assert ("from" in q) == ("speed" in given), url
        p.page.wait_for_timeout(1500)
        assert p.js("document.getElementById('landing-note').hidden")
        assert p.js("location.search") == query
        p.clean(base)
    finally:
        p.close()


def test_reduced_motion_lands_at_real_time_with_no_note(base, browser):
    p = Page(browser, f"{base}/", reduced_motion="reduce")
    try:
        p.updates(2)
        wait_running(p)
        assert p.js("[window.__viewer.time.playing, window.__viewer.time.speed]") == [True, 1]
        for url in positions_reads(p):
            q = query_of(url)
            assert not {"at", "speed", "from"} & set(q), url
        p.page.wait_for_timeout(1500)
        assert p.js("document.getElementById('landing-note').hidden")
        p.page.click("#time-toggle")
        assert p.js("document.getElementById('time-speed').value") == "1"
        # Now at 1x is this landing's speed, so it writes no time.
        p.page.click("#time-now")
        p.page.wait_for_function("window.__viewer && window.__viewer.ready", timeout=120000)
        assert p.js("location.search") == ""
        p.clean(base)
    finally:
        p.close()


def test_pausing_a_landing_writes_resume_60_and_its_link_opens_the_same_frame(base, browser):
    p = Page(browser, f"{base}/#14/0/0/0/50", permissions=["clipboard-read", "clipboard-write"])
    try:
        p.updates(2)
        wait_running(p)
        p.page.click("#play-pause")
        frame = settle(p)
        link = p.js("window.__viewer.link()")
        assert re.fullmatch(re.escape(base) + r"/\?at=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ&resume=60#[\d.\-/]+", link), link
        assert p.js("location.href") == link
        p.page.click("#copy-link")
        p.page.wait_for_function("document.getElementById('flash').textContent === 'Link copied'")
        assert p.js("navigator.clipboard.readText()") == link
        q = Page(browser, link)
        try:
            q.updates(1)
            again = settle(q)
            assert again["clock"] == frame["clock"] and again["d"] == frame["d"]
            assert set(again["v"]) == set(frame["v"])
            if frame["v"]:
                assert farthest_m(frame, again) < 2
            assert q.js("[window.__viewer.time.playing, window.__viewer.time.speed, window.__viewer.stepS()]") == [False, 60, 60]
            assert q.js("document.getElementById('landing-note').hidden")
            q.clean(base)
        finally:
            q.close()
        p.clean(base)
    finally:
        p.close()


def test_now_loads_the_current_moment_at_the_forms_speed(base, browser):
    p = Page(browser, f"{base}/?at={WEEKDAY_0800}&seed=7")
    try:
        p.updates(1)
        p.page.click("#time-toggle")
        p.page.select_option("#time-speed", "1")
        p.page.click("#time-now")
        p.page.wait_for_url(re.compile(r"/\?speed=1&seed=7(#|$)"), timeout=30000)
        p.page.wait_for_function("window.__viewer && window.__viewer.ready", timeout=120000)
        assert p.js("[window.__viewer.time.playing, window.__viewer.time.speed]") == [True, 1]
        p.page.click("#time-toggle")
        p.page.select_option("#time-speed", "60")
        p.page.click("#time-now")
        p.page.wait_for_url(re.compile(r"/\?seed=7(#|$)"), timeout=30000)
        p.page.wait_for_function("window.__viewer && window.__viewer.ready", timeout=120000)
        assert p.js("[window.__viewer.time.playing, window.__viewer.time.speed]") == [True, 60]
        p.page.click("#time-toggle")
        p.page.select_option("#time-speed", "0")
        p.page.click("#time-now")
        p.page.wait_for_url(re.compile(r"/\?speed=0&seed=7(#|$)"), timeout=30000)
        p.page.wait_for_function("window.__viewer && window.__viewer.ready", timeout=120000)
        assert p.js("window.__viewer.time.playing") is False
    finally:
        p.close()


# The landing note (specs/screens/map-viewer.md#the-landing-note).

def rect(p, selector):
    return p.js(f"(() => {{ const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();"
                " return [r.left, r.top, r.right, r.bottom]; })()")


def overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


@pytest.mark.parametrize("width", [1280, 390])
def test_the_landing_note_says_where_the_clock_starts_and_covers_nothing(base, browser, width):
    p = Page(browser, f"{base}/", width=width, height=800, limits={"note": 60000})
    try:
        p.updates(1)
        p.page.wait_for_function(NOTE_SHOWN, timeout=120000)
        text = p.js("document.getElementById('landing-text').textContent")
        m = re.fullmatch(NOTE_WORDS, text)
        assert m, text
        # The moment the landing started from, its `from`, to the minute, in island time, which is the clock's UTC;
        # the clock, which runs on at 60 times, is at or past it.
        assert note_minutes(m) == start_minutes(p), (text, start_minutes(p))
        clock = p.js("document.getElementById('clock').textContent")
        hh, mm = re.search(r" (\d\d):(\d\d):\d\d UTC$", clock).groups()
        assert (int(hh) * 60 + int(mm) - note_minutes(m)) % 1440 <= 120, (text, clock)
        assert p.js("document.getElementById('landing-note').getAttribute('role')") == "status"
        assert p.js("document.getElementById('landing-close').getAttribute('aria-label')") == "Close this note"
        assert not p.js("document.getElementById('landing-note').contains(document.activeElement)"), "it took the focus"
        note = rect(p, "#landing-note")
        assert 0 <= note[0] and note[2] <= width and 0 <= note[1] and note[3] <= 800
        for other in ["#clock", "#alerts-toggle", ".maplibregl-ctrl-top-right", "#note", "#panel"]:
            assert not overlaps(note, rect(p, other)), other
        p.clean(base)
    finally:
        p.close()


# The note's time on a 12-hour clock, written from the UTC hour and minute, never the visitor's locale: the hour with
# no leading zero, two digits of minutes, a space and a lowercase am or pm.
NOTE_WORDS = r"Starting from (1[0-2]|[1-9]):([0-5]\d) (am|pm) island time @ 60x"


def note_minutes(m):
    """The minute of the day a match of NOTE_WORDS names."""
    return (int(m[1]) % 12 + (12 if m[3] == "pm" else 0)) * 60 + int(m[2])


def start_minutes(p):
    """The minute of the day of the landing's `from`, as its first feed read gives it."""
    frm = query_of(positions_reads(p)[0])["from"]
    return int(frm[11:13]) * 60 + int(frm[14:16])


# Each landing opens at a fixed real time, early in its minute, and the note names that minute exactly, while the
# clock keeps 24-hour UTC.
@pytest.mark.parametrize("loaded, words", [
    ("2027-03-01T00:05:00Z", "12:05 am"),   # just after midnight
    ("2027-03-01T12:05:00Z", "12:05 pm"),   # just after noon
    ("2027-03-01T09:50:00Z", "9:50 am"),    # one digit, no leading zero
    ("2027-03-01T22:15:00Z", "10:15 pm"),   # two digits in the afternoon
])
def test_the_landing_note_reads_its_time_on_a_12_hour_clock(base, browser, loaded, words):
    p = Page(browser, f"{base}/", limits={"note": 60000}, loaded=loaded)
    try:
        p.updates(1)
        p.page.wait_for_function(NOTE_SHOWN, timeout=120000)
        text = p.js("document.getElementById('landing-text').textContent")
        assert text == f"Starting from {words} island time @ 60x", text
        assert note_minutes(re.fullmatch(NOTE_WORDS, text)) == start_minutes(p), text
        clock = p.js("document.getElementById('clock').textContent")
        assert re.fullmatch(r"Mon 2027-03-01 \d\d:\d\d:\d\d UTC", clock), clock
        p.clean(base)
    finally:
        p.close()


# A slow first load: the first positions read is held 15 real seconds, so when the clock first runs it is already a
# quarter of a simulated hour past the start, and the note still names the start.
def test_the_landing_note_names_the_start_after_the_clock_has_run_on(base, browser):
    held = []

    def hold_first(route):
        if not held:
            held.append(route.request.url)
            time.sleep(15)
        route.fallback()

    p = Page(browser, f"{base}/", limits={"note": 60000, "poll": 60000}, loaded="2027-03-01T21:50:10Z",
             routes=[("**/gtfs-rt/vehicle-positions*", hold_first)])
    try:
        p.updates(1)
        p.page.wait_for_function(NOTE_SHOWN, timeout=120000)
        clock = p.js("document.getElementById('clock').textContent")
        assert held and clock >= "Mon 2027-03-01 22:00", clock
        assert p.js("document.getElementById('landing-text').textContent") == "Starting from 9:50 pm island time @ 60x"
        p.clean(base)
    finally:
        p.close()


def test_switch_to_real_time_loads_1x_and_closes_the_note(base, browser):
    p = Page(browser, f"{base}/?seed=7&deadheads=0", limits={"note": 60000})
    try:
        p.updates(1)
        p.page.wait_for_function(NOTE_SHOWN, timeout=120000)
        p.page.click("#landing-real")
        p.page.wait_for_url(re.compile(r"/\?speed=1&seed=7&deadheads=0(#|$)"), timeout=30000)
        p.page.wait_for_function("window.__viewer && window.__viewer.ready", timeout=120000)
        p.updates(1)
        wait_running(p)
        assert p.js("[window.__viewer.time.playing, window.__viewer.time.speed]") == [True, 1]
        assert p.js("document.getElementById('landing-note').hidden")
        p.clean(base)
    finally:
        p.close()


@pytest.mark.parametrize("how", ["button", "escape"])
def test_the_landing_note_closes_by_its_button_and_escape(base, browser, how):
    p = Page(browser, f"{base}/", limits={"note": 60000})
    try:
        p.updates(1)
        p.page.wait_for_function(NOTE_SHOWN, timeout=120000)
        if how == "button":
            p.page.click("#landing-close")
        else:
            p.page.keyboard.press("Escape")
        p.page.wait_for_function("document.getElementById('landing-note').hidden", timeout=3000)
        assert p.js("[window.__viewer.time.playing, window.__viewer.time.speed]") == [True, 60]
        p.clean(base)
    finally:
        p.close()


def test_the_landing_note_goes_after_its_time_and_waits_while_hovered_or_focused(base, browser):
    p = Page(browser, f"{base}/", limits={"note": 1500})
    try:
        p.updates(1)
        p.page.wait_for_function(NOTE_SHOWN, timeout=120000)
        p.page.hover("#landing-text")
        p.page.wait_for_timeout(2500)
        assert p.js(NOTE_SHOWN), "it went while hovered"
        # The focus comes in while the pointer is still over it, so a busy page cannot let the time run between the two.
        p.page.focus("#landing-real")
        p.page.mouse.move(600, 300)
        p.page.wait_for_timeout(2500)
        assert p.js(NOTE_SHOWN), "it went while focused"
        p.js("document.activeElement.blur()")
        p.page.wait_for_function("document.getElementById('landing-note').hidden", timeout=10000)
        p.clean(base)
    finally:
        p.close()
