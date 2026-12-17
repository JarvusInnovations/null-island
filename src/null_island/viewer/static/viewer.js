// Null Island map viewer (specs/screens/map-viewer.md). Display only: it reads the same public
// endpoints any client uses and changes nothing. The only controls are the camera and the time,
// and the time lives in the URL.
//
// Vehicles come from the real GTFS Realtime VehiclePositions feed, decoded with protobuf.js and the
// official gtfs-realtime.proto. Each vehicle is drawn about one update behind the feed: it slides along its
// trip's shape from where it is drawn toward its newest position, and never past the newest update.
'use strict';

// ---------------------------------------------------------------------------------------------
// Settings from the URL

const QS = new URLSearchParams(location.search);
// Feed parameters taken from the page's URL and passed to the feed (specs/screens/map-viewer.md#route).
const PASS_THROUGH = ['at', 'speed', 'profile', 'seed'];
// Parameters the time form keeps when it changes the time.
const KEEP = ['profile', 'seed'];
// Vehicles not in service, drawn ghosted, are shown unless the URL says `deadheads=0`; the Deadheads control in
// the legend changes it (specs/behaviors/non-revenue.md#the-viewer). While shown, the VehiclePositions reads carry
// the non-revenue flag, which the page's own address and every link it shows never do.
let DEADHEADS = QS.get('deadheads') !== '0';
// Under /p/<profile>/ the page reads the feeds under the same prefix, so it shows that profile. On /
// the null-island-profile cookie, if the browser has one, or the default chooses. The viewer never
// sets the cookie.
const PREFIX = (location.pathname.match(/^\/p\/[^/]+/) || [''])[0];
const LOADED_AT = new Date();
// The files this script fetches itself, at the versioned addresses the page lists in its viewer-assets
// block, so a changed file has a changed address (specs/screens/map-viewer.md#assets). Without the block,
// the plain addresses.
const ASSETS = Object.assign({
  proto: '/viewer/vendor/gtfs-realtime.proto',
  buildings: '/viewer/buildings.geojson',
  schedule: '/viewer/schedule-tables.zip',
  glyphs: '/viewer/vendor/fonts/{fontstack}/{range}.pbf',
}, readAssets());

function readAssets() {
  const el = document.getElementById('viewer-assets');
  try {
    return el ? JSON.parse(el.textContent) : {};
  } catch (e) {
    return {};
  }
}
const HAD_HASH = Boolean(location.hash);   // read before MapLibre writes the camera into it
const STEP_S = 5;                    // the feed's update step, specs/feeds/gtfs-realtime.md
const M_PER_DEG = 111320;            // the distance rule, specs/world/format.md
const PITCH = 50;                    // the default pitch
// A landing: an address with neither `at` nor `speed`. It plays at the landing speed from the real time the page
// loaded, 60 times, or 1 time for a visitor who prefers reduced motion, and its address is left as loaded
// (specs/screens/map-viewer.md#landing).
const LANDING = !QS.has('at') && !QS.has('speed');
const LANDING_SPEED = matchMedia('(prefers-reduced-motion: reduce)').matches ? 1 : 60;
const SPEED = QS.has('speed') ? Number(QS.get('speed')) : (QS.has('at') ? 0 : LANDING_SPEED);   // the speed the page loaded at
const FIXED = !(SPEED > 0);          // loaded on a fixed moment: read the feed once
// The speed Resume plays at: the page's speed, else `resume` from the URL, else 1
// (specs/screens/map-viewer.md#time-controls).
const RESUME = (() => {
  if (!FIXED) return SPEED;
  const r = Number(QS.get('resume'));
  return QS.has('resume') && r > 0 && r <= 1000 ? r : 1;
})();

// Real milliseconds between polls at a speed: one feed step of simulated time, but at most once a second.
function pollMs(speed) {
  return Math.max(1000, (STEP_S * 1000) / speed);
}

// Simulated seconds in one update interval at a speed: the lag aimed for while playing.
function intervalS(speed) {
  return speed > 0 ? speed * pollMs(speed) / 1000 : 0;
}

// One step of the time controls: one update interval at the resume speed, in whole feed steps.
function stepS(speed) {
  return Math.max(1, Math.round(Math.max(STEP_S, intervalS(speed)) / STEP_S)) * STEP_S;
}

// The feed's query. Without `anchor`, the page's own time parameters, as loaded. With one, a fixed moment
// ({ at }) or the clock a Resume started ({ at, speed, from }).
function feedQuery(anchor) {
  const q = new URLSearchParams();
  if (anchor) {
    q.set('at', isoSecond(anchor.at));
    if (anchor.speed) { q.set('speed', String(anchor.speed)); q.set('from', anchor.from.toISOString()); }
    for (const name of KEEP) if (QS.has(name)) q.set(name, QS.get(name));
    return q;
  }
  for (const name of PASS_THROUGH) if (QS.has(name)) q.set(name, QS.get(name));
  // A landing above 1 time reads the feeds as if its address said `speed`; at 1 time it reads them live, with no time.
  if (LANDING && SPEED !== 1) q.set('speed', String(SPEED));
  if (q.has('speed')) q.set('from', LOADED_AT.toISOString());
  return q;
}

// Unix seconds as ISO 8601 UTC to the second: 2027-03-01T08:03:15Z.
function isoSecond(t) {
  return `${new Date(Math.floor(t) * 1000).toISOString().slice(0, 19)}Z`;
}

// ---------------------------------------------------------------------------------------------
// Look. Few colours, plain fills.

const COLOURS = {
  water: '#b9d3e3', waterLabel: '#17425e', land: '#f2efe6', residential: '#ece6d8', commercial: '#f1e0d2',
  industrial: '#e3e2e6', park: '#cfe2bf', road: '#ffffff', casing: '#cdc7ba', building: '#d9d3c7',
  label: '#2a2a2a', halo: '#ffffff',
  pitch: '#7cb861', bowlFloor: '#5e9649', plaza: '#d8d1c3', plazaEdge: '#c4bba9',
  parking: '#bdbbb5', parkingEdge: '#a7a59f', parkingSign: '#1f5fae',
  garage: '#dedbd3', yard: '#d9d0c2', depotEdge: '#b3ab9c', track: '#5c5650', ballast: '#b8aa95',
  apron: '#c9cdd1', apronEdge: '#b2b7bc', taxiway: '#5d6064', runway: '#3c3f43', runwayPaint: '#f4f4f0',
  taxiwayLine: '#e8b62c', gate: '#f2c230', aircraft: '#f7f7f5', aircraftFin: '#2a7ab9',
};
const MODE_OF_TYPE = { 1: 'subway', 2: 'rail', 3: 'bus' };
const MODE_NAMES = { subway: 'Subway', rail: 'Rail', bus: 'Bus' };
const ICON_PX = { bus: 22, subway: 26, rail: 32 };   // marker size in CSS pixels
// A vehicle not in service: its mode's marker in its mode's grey, translucent, with a fainter outline, so it reads
// as there but not in service and is never taken for a route's colour (specs/behaviors/non-revenue.md#the-viewer).
const GHOST = { bus: [118, 124, 132], subway: [108, 120, 152], rail: [138, 136, 132] };
const GHOST_ALPHA = 200, GHOST_HALO_ALPHA = 120;
// A vehicle's mode from its id, `bus/1042` (specs/behaviors/non-revenue.md#fleet-numbers-in-the-realtime-feeds).
const modeOfId = (id) => { const m = String(id).split('/')[0]; return GHOST[m] ? m : 'bus'; };
const FONT = ['Noto Sans Regular'];
const EMPTY = { type: 'FeatureCollection', features: [] };
const NONE = ['in', ['get', 'id'], ['literal', []]];
const POLYGON = ['==', ['geometry-type'], 'Polygon'];
const POINT = ['==', ['geometry-type'], 'Point'];
const HIGHLIGHT = '#ffe14d';         // the halo of a route an alert shown on the map informs
const HIGHLIGHT_RING = '#1a5fb4';    // and the ring of its stops
const NOT_SERVED = '#c0141c';        // a stop not served
const TEMPORARY = '#b35900';         // a temporary stop of a detour
const FONT_BOLD = ['Noto Sans Medium'];

// Vehicle markers, pointing north in a 64 x 64 box: an arrow for a bus, one long car for a subway
// train, two cars for a rail train. Shapes and sizes both tell the modes apart.
const MARKERS = {
  bus: [[[32, 6], [54, 58], [32, 46], [10, 58]]],
  subway: [[[32, 3], [44, 17], [44, 61], [20, 61], [20, 17]]],
  rail: [[[32, 2], [43, 14], [43, 33], [21, 33], [21, 14]], [[21, 38], [43, 38], [43, 62], [21, 62]]],
};

// ---------------------------------------------------------------------------------------------
// Small helpers

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const hex = (c) => `#${(c || '888888').toLowerCase()}`;
const rgb = (c) => [0, 2, 4].map((i) => parseInt((c || '888888').slice(i, i + 2), 16));

window.__viewer = { ready: false, errors: [], updates: 0, feedCount: null, tCur: null, frameMs: [], state: null, bytes: {},
  loading: 'Loading the map viewer', problem: null, reconnecting: false, running: false };

function fail(message) {
  window.__viewer.errors.push(message);
  const s = $('status');
  s.textContent = message;
  s.classList.add('error');
}

// ---------------------------------------------------------------------------------------------
// Loading and failures (specs/screens/map-viewer.md#loading-and-failures). Nothing the page waits on can hold
// it forever, and the panel always says what it is waiting on or what failed.

// A test may shorten these by setting window.__viewerLimits before this script runs.
const LIMITS = Object.assign({
  stall: 20000,     // a file request gives up after this long with no answer or no new bytes
  poll: 10000,      // a feed read, the same
  map: 60000,       // drawing the map, once its files are in
  context: 3000,    // a lost drawing context given back within this is not a failure
  note: 8000,       // the landing note stays this long, less while hovered or focused
}, window.__viewerLimits || {});
const STALL_MS = LIMITS.stall, POLL_STALL_MS = LIMITS.poll, MAP_DRAW_MS = LIMITS.map, CONTEXT_MS = LIMITS.context;

// A request that failed: `status` is the HTTP status when the service answered, `stalled` when it gave up.
class LoadError extends Error {
  constructor(message, { status = null, stalled = false, service = null } = {}) {
    super(message);
    this.status = status;
    this.stalled = stalled;
    this.service = service;   // the service's own message, from its JSON error body
  }

  // The reason in plain words, for a message that names what failed.
  get reason() {
    if (this.stalled) return `no answer for ${this.stalled} seconds`;
    if (this.service) return this.service;
    if (this.status) return `the service answered ${this.status}`;
    return 'the connection failed';
  }
}

// Fetch a URL and read its body, giving up when it stalls: no answer within `stallMs`, or no new bytes for
// `stallMs` once the body is coming. A slow answer that keeps arriving is never cut off. `signal` aborts it
// from outside. Returns { response, bytes }; throws LoadError, or the AbortError of `signal`.
// The answers the page asked for before this script ran (specs/screens/map-viewer.md#assets), each taken once.
const EARLY = window.__viewerEarly || {};

async function fetchBytes(url, { signal = null, stallMs = STALL_MS, init = {} } = {}) {
  const early = EARLY[url];
  delete EARLY[url];
  const ctl = early ? early.controller : new AbortController();
  const onAbort = () => ctl.abort();
  if (signal) { if (signal.aborted) ctl.abort(); else signal.addEventListener('abort', onAbort, { once: true }); }
  let timer = null, stalled = false;
  const arm = () => { clearTimeout(timer); timer = setTimeout(() => { stalled = true; ctl.abort(); }, stallMs); };
  arm();
  try {
    const response = await (early ? early.response : fetch(url, { ...init, signal: ctl.signal }));
    arm();
    let bytes;
    if (response.body && response.body.getReader) {
      const reader = response.body.getReader(), parts = [];
      let n = 0;
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        arm();
        parts.push(value);
        n += value.length;
      }
      bytes = new Uint8Array(n);
      let at = 0;
      for (const p of parts) { bytes.set(p, at); at += p.length; }
    } else {
      bytes = new Uint8Array(await response.arrayBuffer());
    }
    return { response, bytes };
  } catch (e) {
    if (stalled) {
      const seconds = Math.round(stallMs / 100) / 10;
      throw new LoadError(`${url} gave no answer for ${seconds} seconds`, { stalled: seconds });
    }
    if (signal && signal.aborted) throw e;
    if (e instanceof LoadError) throw e;
    throw new LoadError(`${url}: the connection failed`);
  } finally {
    clearTimeout(timer);
    if (signal) signal.removeEventListener('abort', onAbort);
  }
}

// A response that is not 200 as a LoadError, with the service's message when its body has one.
function notOk(url, response, bytes) {
  let service = null;
  try { service = JSON.parse(new TextDecoder().decode(bytes)).message || null; } catch (e) { /* not JSON */ }
  return new LoadError(service ? `The feed says: ${service}` : `${url} answered ${response.status}`,
    { status: response.status, service });
}

async function getOk(url, as) {
  const { response, bytes } = await fetchBytes(url);
  if (!response.ok) throw notOk(url, response, bytes);
  if (as === 'json') return JSON.parse(new TextDecoder().decode(bytes));
  if (as === 'text') return new TextDecoder().decode(bytes);
  return bytes.buffer;
}

// The loading line: its words while loading, gone once the clock runs or a paused moment is shown.
function showLoading(words) {
  window.__viewer.loading = words;
  $('loading-text').textContent = words || '';
  $('loading').hidden = !words || Boolean(window.__viewer.problem);
}

// The failure message and its Retry button. `retry` runs on a press of Retry, or when the page comes back to the
// foreground or online. Null clears it.
let retryWith = null;
function showProblem(message, retry) {
  window.__viewer.problem = message;
  retryWith = message ? retry : null;
  $('problem-text').textContent = message || '';
  $('problem').hidden = !message;
  $('loading').hidden = Boolean(message) || !window.__viewer.loading;
  if (message) window.__viewer.errors.push(message);
}

function retryNow() {
  const r = retryWith;
  if (!r) return;
  showProblem(null);
  r();
}

// Words for a list: "a", "a and b", "a, b and c".
function listText(items) {
  return items.length < 2 ? items.join('') : `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`;
}

// RFC 4180 CSV into objects keyed by the header.
function parseCsv(text) {
  const rows = [];
  let row = [], field = '', quoted = false;
  if (text.charCodeAt(0) === 0xfeff) text = text.slice(1);
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"') { if (text[i + 1] === '"') { field += '"'; i++; } else quoted = false; } else field += c;
    } else if (c === '"') quoted = true;
    else if (c === ',') { row.push(field); field = ''; }
    else if (c === '\n' || c === '\r') {
      if (c === '\r' && text[i + 1] === '\n') i++;
      row.push(field); field = '';
      if (row.length > 1 || row[0] !== '') rows.push(row);
      row = [];
    } else field += c;
  }
  if (field !== '' || row.length) { row.push(field); rows.push(row); }
  const head = rows.shift() || [];
  return rows.map((r) => Object.fromEntries(head.map((h, i) => [h, r[i] === undefined ? '' : r[i]])));
}

// ---------------------------------------------------------------------------------------------
// Shapes: polylines in planar metres, with distance along them (carried over from the motion prototype)

function makeShape(coords) {
  const n = coords.length;
  const xs = new Float64Array(n), ys = new Float64Array(n), cum = new Float64Array(n);
  for (let i = 0; i < n; i++) {
    xs[i] = coords[i][0] * M_PER_DEG;
    ys[i] = coords[i][1] * M_PER_DEG;
    if (i > 0) cum[i] = cum[i - 1] + Math.hypot(xs[i] - xs[i - 1], ys[i] - ys[i - 1]);
  }
  return { xs, ys, cum, length: cum[n - 1], n };
}

function segmentAt(shape, s, hint) {
  let i = Math.max(0, Math.min(hint | 0, shape.n - 2));
  if (shape.cum[i] > s) i = 0;
  while (i < shape.n - 2 && shape.cum[i + 1] < s) i++;
  return i;
}

// Point (lon, lat) and bearing (degrees clockwise from north) at distance s. Writes into out.
function pointAt(shape, s, hint, out) {
  const i = segmentAt(shape, s, hint);
  const seg = shape.cum[i + 1] - shape.cum[i];
  const f = seg > 0 ? Math.min(1, Math.max(0, (s - shape.cum[i]) / seg)) : 0;
  const dx = shape.xs[i + 1] - shape.xs[i], dy = shape.ys[i + 1] - shape.ys[i];
  out.lon = (shape.xs[i] + dx * f) / M_PER_DEG;
  out.lat = (shape.ys[i] + dy * f) / M_PER_DEG;
  out.bearing = (Math.atan2(dx, dy) * 180 / Math.PI + 360) % 360;
  out.seg = i;
  return out;
}

// Project a reported point onto the shape, searching forward from distance `from`, so a loop or a
// doubled-back shape does not make the vehicle jump. Takes the first forward segment within 1 m of
// the point, else the closest forward segment.
function projectForward(shape, lon, lat, from) {
  const px = lon * M_PER_DEG, py = lat * M_PER_DEG;
  let best = null, bestD = Infinity;
  for (let i = segmentAt(shape, from, 0); i < shape.n - 1; i++) {
    const ax = shape.xs[i], ay = shape.ys[i];
    const dx = shape.xs[i + 1] - ax, dy = shape.ys[i + 1] - ay;
    const len2 = dx * dx + dy * dy;
    const segLen = Math.sqrt(len2);
    let t = len2 > 0 ? ((px - ax) * dx + (py - ay) * dy) / len2 : 0;
    const tMin = segLen > 0 ? Math.max(0, (from - shape.cum[i]) / segLen) : 0;
    t = Math.min(1, Math.max(tMin, t));
    const d = Math.hypot(ax + dx * t - px, ay + dy * t - py);
    const s = shape.cum[i] + segLen * t;
    if (d < 1) return s;
    if (d < bestD) { bestD = d; best = s; }
  }
  return best === null ? from : best;
}

// Whether a reported point lies on the shape at or past distance `from`, within 1 m: a vehicle whose
// next trip starts where its previous trip ends.
function onRestOfShape(shape, lon, lat, from) {
  const at = pointAt(shape, projectForward(shape, lon, lat, from), 0, { lon: 0, lat: 0, bearing: 0, seg: 0 });
  return Math.hypot(at.lon - lon, at.lat - lat) * M_PER_DEG <= 1;
}

// Project a reported point onto the shape at the distance nearest `near`: among the places within 1 m of
// the point, the one closest along the shape to `near`, else the closest place. Used when the time controls
// move a vehicle forward or back on its trip.
function projectNear(shape, lon, lat, near) {
  const px = lon * M_PER_DEG, py = lat * M_PER_DEG;
  let best = null, bestKey = Infinity;
  for (let i = 0; i < shape.n - 1; i++) {
    const ax = shape.xs[i], ay = shape.ys[i];
    const dx = shape.xs[i + 1] - ax, dy = shape.ys[i + 1] - ay;
    const len2 = dx * dx + dy * dy;
    const t = len2 > 0 ? Math.min(1, Math.max(0, ((px - ax) * dx + (py - ay) * dy) / len2)) : 0;
    const d = Math.hypot(ax + dx * t - px, ay + dy * t - py);
    const s = shape.cum[i] + Math.sqrt(len2) * t;
    const key = d < 1 ? Math.abs(s - near) : 1e12 + d;
    if (key < bestKey) { bestKey = key; best = s; }
  }
  return best === null ? near : best;
}

// The distance along `shape` of the point at distance s on `from`, if that point is on `shape` within 1 m; else
// null. Used when a trip's shape changes under the time controls.
function onShapeNear(from, s, shape) {
  const at = pointAt(from, s, 0, { lon: 0, lat: 0, bearing: 0, seg: 0 });
  const s2 = projectNear(shape, at.lon, at.lat, s);
  const on = pointAt(shape, s2, 0, { lon: 0, lat: 0, bearing: 0, seg: 0 });
  return Math.hypot(on.lon - at.lon, on.lat - at.lat) * M_PER_DEG <= 1 ? s2 : null;
}

function distanceToShape(shape, lon, lat) {
  const px = lon * M_PER_DEG, py = lat * M_PER_DEG;
  let best = Infinity;
  for (let i = 0; i < shape.n - 1; i++) {
    const ax = shape.xs[i], ay = shape.ys[i];
    const dx = shape.xs[i + 1] - ax, dy = shape.ys[i + 1] - ay;
    const len2 = dx * dx + dy * dy;
    const t = len2 > 0 ? Math.min(1, Math.max(0, ((px - ax) * dx + (py - ay) * dy) / len2)) : 0;
    best = Math.min(best, Math.hypot(ax + dx * t - px, ay + dy * t - py));
  }
  return best;
}

// The coordinates [lon, lat] of an encoded polyline: Google's polyline algorithm, latitude first, at
// `precision` decimals (specs/behaviors/disruption.md#detours writes a detour's shape at 5).
function decodePolyline(text, precision = 5) {
  const factor = 10 ** precision, out = [];
  let i = 0, lat = 0, lon = 0;
  const next = () => {
    let shift = 0, result = 0, b;
    do {
      b = text.charCodeAt(i++) - 63;
      result |= (b & 0x1f) << shift;
      shift += 5;
    } while (b >= 0x20 && i < text.length);
    return (result & 1) ? ~(result >> 1) : (result >> 1);
  };
  while (i < text.length) {
    lat += next();
    if (i >= text.length) break;
    lon += next();
    out.push([lon / factor, lat / factor]);
  }
  return out;
}

// The coordinates of a shape from distance s0 to s1.
function subShape(shape, s0, s1) {
  const at = { lon: 0, lat: 0, bearing: 0, seg: 0 };
  pointAt(shape, s0, 0, at);
  const coords = [[at.lon, at.lat]];
  for (let i = 0; i < shape.n; i++) {
    if (shape.cum[i] > s0 && shape.cum[i] < s1) coords.push([shape.xs[i] / M_PER_DEG, shape.ys[i] / M_PER_DEG]);
  }
  pointAt(shape, s1, 0, at);
  coords.push([at.lon, at.lat]);
  return coords;
}

// A detour's path and closed stretch: walk the modified and the scheduled shape from each end while they
// agree within 3 m at the same distance along them (specs/screens/map-viewer.md#disruptions). What is left
// of the modified shape is the path; what is left of the scheduled shape is the stretch not driven.
function splitDetour(mod, sched) {
  const TOL = 3, STEP = 2, a = { lon: 0, lat: 0, bearing: 0, seg: 0 }, b = { lon: 0, lat: 0, bearing: 0, seg: 0 };
  const agree = (s1, s2) => {
    pointAt(mod, s1, 0, a);
    pointAt(sched, s2, 0, b);
    return Math.hypot(a.lon - b.lon, a.lat - b.lat) * M_PER_DEG <= TOL;
  };
  const most = Math.min(mod.length, sched.length);
  let head = 0;
  while (head + STEP <= most && agree(head + STEP, head + STEP)) head += STEP;
  let tail = 0;
  while (tail + STEP <= most - head && agree(mod.length - tail - STEP, sched.length - tail - STEP)) tail += STEP;
  if (head >= mod.length - tail || head >= sched.length - tail) return null;
  return { path: subShape(mod, head, mod.length - tail), closed: subShape(sched, head, sched.length - tail) };
}

// ---------------------------------------------------------------------------------------------
// The schedule: routes, stops, trips and shapes from the viewer's schedule tables, the published zip's own tables
// without stop_times.txt, which drawing does not need (specs/screens/map-viewer.md#assets).

const WANTED = new Set(['routes.txt', 'stops.txt', 'trips.txt', 'shapes.txt', 'feed_info.txt']);

function readSchedule(buffer) {
  const files = fflate.unzipSync(new Uint8Array(buffer), { filter: (f) => WANTED.has(f.name) });
  const dec = new TextDecoder();
  const table = (name) => (files[name] ? parseCsv(dec.decode(files[name])) : []);
  // The calendar range the service answers, as the first and last moment on the feed's step
  // (specs/api/endpoints.md#time-parameters).
  const info = table('feed_info.txt')[0];
  const day = (s) => Date.UTC(Number(s.slice(0, 4)), Number(s.slice(4, 6)) - 1, Number(s.slice(6, 8))) / 1000;
  const range = info && /^\d{8}$/.test(info.feed_start_date) && /^\d{8}$/.test(info.feed_end_date)
    ? [day(info.feed_start_date), day(info.feed_end_date) + 86400 - STEP_S] : [-Infinity, Infinity];
  const routes = new Map();
  for (const r of table('routes.txt')) {
    routes.set(r.route_id, { id: r.route_id, ref: r.route_short_name, name: r.route_long_name,
      mode: MODE_OF_TYPE[r.route_type] || 'bus', colour: hex(r.route_color), rgb: rgb(r.route_color) });
  }
  const stops = new Map();
  for (const s of table('stops.txt')) {
    stops.set(s.stop_id, { id: s.stop_id, name: s.stop_name, lat: Number(s.stop_lat), lon: Number(s.stop_lon),
      type: s.location_type || '0', parent: s.parent_station, lines: [] });
  }
  for (const s of stops.values()) {
    if (s.parent && stops.has(s.parent)) {
      const line = routes.get(`line/${s.id.slice(s.id.lastIndexOf('/') + 1)}`);
      if (line) stops.get(s.parent).lines.push(line);
    }
  }
  const trips = new Map();
  for (const t of table('trips.txt')) {
    trips.set(t.trip_id, { id: t.trip_id, route: t.route_id, shape: t.shape_id, headsign: t.trip_headsign });
  }
  const points = new Map();
  for (const p of table('shapes.txt')) {
    if (!points.has(p.shape_id)) points.set(p.shape_id, []);
    points.get(p.shape_id).push([Number(p.shape_pt_sequence), Number(p.shape_pt_lon), Number(p.shape_pt_lat)]);
  }
  const shapes = new Map();
  for (const [id, pts] of points) {
    pts.sort((a, b) => a[0] - b[0]);
    shapes.set(id, makeShape(pts.map((p) => [p[1], p[2]])));
  }
  return { routes, stops, trips, shapes, range };
}

// ---------------------------------------------------------------------------------------------
// Disruptions: what the trip updates and alerts feeds say, read at the drawn time
// (specs/screens/map-viewer.md#disruptions). Display only.

const EFFECT_TEXT = {
  NO_SERVICE: 'No service', REDUCED_SERVICE: 'Reduced service', SIGNIFICANT_DELAYS: 'Significant delays', DETOUR: 'Detour',
  ADDITIONAL_SERVICE: 'Additional service', MODIFIED_SERVICE: 'Modified service', OTHER_EFFECT: 'Other effect',
  UNKNOWN_EFFECT: 'Unknown effect', STOP_MOVED: 'Stop moved', NO_EFFECT: 'No effect', ACCESSIBILITY_ISSUE: 'Accessibility issue',
};
const CAUSE_TEXT = {
  UNKNOWN_CAUSE: 'Unknown cause', OTHER_CAUSE: 'Other cause', TECHNICAL_PROBLEM: 'Technical problem', STRIKE: 'Strike',
  DEMONSTRATION: 'Demonstration', ACCIDENT: 'Accident', HOLIDAY: 'Holiday', WEATHER: 'Weather', MAINTENANCE: 'Maintenance',
  CONSTRUCTION: 'Construction', POLICE_ACTIVITY: 'Police activity', MEDICAL_EMERGENCY: 'Medical emergency',
};
const NOT_SERVED_EFFECTS = new Set(['NO_SERVICE', 'DETOUR']);
const TU_EVERY_S = 30;     // trip updates are read again once the moment is this many simulated seconds on
const TU_EVERY_MS = 5000; // and this much real time has passed, unless a vehicle card is open
const SOON_S = 3600;       // cancelled trips starting within this are counted apart

// Unix seconds of a GTFS service date and time, `20261215` and `12:15:00` (hours may pass 24).
function scheduledAt(date, time) {
  if (!/^\d{8}$/.test(date || '') || !/^\d+:\d\d:\d\d$/.test(time || '')) return null;
  const [h, m, s] = time.split(':').map(Number);
  return Date.UTC(Number(date.slice(0, 4)), Number(date.slice(4, 6)) - 1, Number(date.slice(6, 8))) / 1000 + h * 3600 + m * 60 + s;
}

function serviceDate(t) {
  return new Date(Math.floor(t) * 1000).toISOString().slice(0, 10).replace(/-/g, '');
}

function translated(ts) {
  const list = ts && ts.translation;
  if (!list || !list.length) return '';
  return (list.find((x) => x.language === 'en') || list[0]).text || '';
}

class Disruptions {
  constructor(schedule) {
    this.schedule = schedule;
    this.shapes = new Map();       // modified shapes by shape_id, decoded once and kept, so a shape is one object
    this.splits = new Map();       // path and closed stretch by shape_id
    this.detours = [];             // the TripModifications of the last trip updates read
    this.byTrip = new Map();       // `<trip_id>@<YYYYMMDD>` -> detour
    this.updates = new Map();      // `<trip_id>@<YYYYMMDD>` -> { delay, modified, skipped }
    this.cancelled = [];           // { trip, route, start, state } of the CANCELED trips
    this.temporary = new Map();    // temporary stops, the Stop entities of the last trip updates read, by stop_id
    this.tempInForce = new Map();  // at the drawn time: temporary stops of detours in force
    this.alerts = [];
    this.tuAt = null;              // the moment of the last trip updates read, and of the last alerts read
    this.alertsAt = null;
    this.seq = { 'trip-updates': 0, alerts: 0 };    // the newest read sent,
    this.done = { 'trip-updates': 0, alerts: 0 };   // and the newest applied, so a late older answer is ignored
    this.trouble = { 'trip-updates': false, alerts: false };
    this.inForce = [];             // at the drawn time: alerts in force,
    this.counts = new Map();       // cancelled trips per route id, [now, soon],
    this.notServed = new Map();    // stops not served, by stop id
    this.selected = null;          // the alert shown on the map
    this.mapKey = null;
    this.listKey = null;
    this.reads = 0;
  }

  applied(kind, seq) {
    if (seq !== undefined) this.done[kind] = seq;
    return this.done[kind];
  }

  // The shape a vehicle on trip `tripId` on service date `date` is reported on, when it is detoured.
  shapeFor(tripId, date) {
    const d = this.byTrip.get(`${tripId}@${date}`);
    return d ? d.shape : null;
  }

  takeTripUpdates(feed) {
    const sch = this.schedule;
    const polylines = new Map();
    for (const e of feed.entity || []) if (e.shape && e.shape.shapeId) polylines.set(e.shape.shapeId, e.shape.encodedPolyline || '');
    const detours = [], byTrip = new Map(), updates = new Map(), cancelled = [], temporary = new Map();
    for (const e of feed.entity || []) {
      const st = e.stop;
      if (!st || !st.stopId) continue;
      temporary.set(st.stopId, { id: st.stopId, name: translated(st.stopName) || st.stopId, lat: Number(st.stopLat || 0),
        lon: Number(st.stopLon || 0), temporary: true });
    }
    for (const e of feed.entity || []) {
      const tm = e.tripModifications;
      if (!tm) continue;
      const mod = (tm.modifications || [])[0] || {};
      const dates = tm.serviceDates || [];
      for (const sel of tm.selectedTrips || []) {
        const id = sel.shapeId;
        let shape = this.shapes.get(id);
        if (!shape && polylines.has(id)) {
          const pts = decodePolyline(polylines.get(id));
          if (pts.length >= 2) { shape = makeShape(pts); this.shapes.set(id, shape); }
        }
        if (!shape) continue;
        const trip = (sel.tripIds || []).map((t) => sch.trips.get(t)).find(Boolean);
        const sched = trip && sch.shapes.get(trip.shape);
        if (!this.splits.has(id)) this.splits.set(id, sched ? splitDetour(shape, sched) : null);
        const notServed = [mod.startStopSelector, mod.endStopSelector].filter((x) => x && x.stopId).map((x) => x.stopId);
        const d = { id: e.id, shapeId: id, shape, route: trip ? sch.routes.get(trip.route) : null, alertId: mod.serviceAlertId || null,
          alert: null, dates: new Set(dates), notServed: [...new Set(notServed)], split: this.splits.get(id), inForce: false,
          temporary: (mod.replacementStops || []).map((r) => temporary.get(r.stopId)).filter(Boolean) };
        detours.push(d);
        for (const t of sel.tripIds || []) for (const date of dates) byTrip.set(`${t}@${date}`, d);
      }
    }
    for (const e of feed.entity || []) {
      const tu = e.tripUpdate;
      if (!tu || !tu.trip) continue;
      const trip = tu.trip;
      const stu = tu.stopTimeUpdate || [];
      const first = stu.find((u) => (u.arrival && u.arrival.delay !== undefined) || (u.departure && u.departure.delay !== undefined));
      const delay = tu.delay !== undefined ? tu.delay
        : first ? (first.arrival && first.arrival.delay !== undefined ? first.arrival.delay : first.departure.delay) : null;
      if (trip.modifiedTrip) {
        const key = `${trip.modifiedTrip.affectedTripId}@${trip.modifiedTrip.startDate}`;
        const u = updates.get(key) || { skipped: [] };
        Object.assign(u, { delay, modified: true, next: stu.length && stu[0].stopId ? stu[0].stopId : null });
        updates.set(key, u);
      } else if (trip.scheduleRelationship === 'CANCELED') {
        const s = sch.trips.get(trip.tripId);
        cancelled.push({ trip: trip.tripId, route: trip.routeId || (s && s.route), start: scheduledAt(trip.startDate, trip.startTime), state: 0 });
      } else if (trip.tripId) {
        const key = `${trip.tripId}@${trip.startDate}`;
        const u = updates.get(key) || { modified: false };
        if (!u.modified) u.delay = delay;
        u.skipped = stu.filter((x) => x.scheduleRelationship === 'SKIPPED' && x.stopId).map((x) => x.stopId);
        updates.set(key, u);
      }
    }
    Object.assign(this, { detours, byTrip, updates, cancelled, temporary, tuAt: Number(feed.header.timestamp) });
    this.link();
  }

  takeAlerts(feed) {
    const sch = this.schedule;
    this.alerts = (feed.entity || []).filter((e) => e.alert).map((e) => {
      const a = e.alert, informed = a.informedEntity || [];
      const routeIds = [...new Set(informed.filter((x) => x.routeId && !x.stopId).map((x) => x.routeId))];
      for (const x of informed) if (x.routeId && x.stopId && !routeIds.includes(x.routeId)) routeIds.push(x.routeId);
      const num = (v, open) => (v === undefined || v === null || v === 0 ? open : Number(v));
      const periods = (a.activePeriod || []).map((p) => [num(p.start, -Infinity), num(p.end, Infinity)]);
      return {
        id: e.id, header: translated(a.headerText), description: translated(a.descriptionText), url: translated(a.url),
        effect: a.effect || 'UNKNOWN_EFFECT', cause: a.cause || 'UNKNOWN_CAUSE',
        routes: routeIds.map((id) => sch.routes.get(id)).filter(Boolean),
        stops: [...new Set(informed.filter((x) => x.stopId).map((x) => x.stopId))],
        trips: new Set(informed.filter((x) => x.trip && x.trip.tripId).map((x) => x.trip.tripId)),
        periods: periods.length ? periods : [[-Infinity, Infinity]], window: null,
      };
    });
    this.alertsAt = Number(feed.header.timestamp);
    this.link();
  }

  link() {
    const byId = new Map(this.alerts.map((a) => [a.id, a]));
    for (const d of this.detours) d.alert = d.alertId ? byId.get(d.alertId) || null : null;
    this.reads++;
  }

  // Whether the last alerts read holds every alert in force at moment t: t from that read to the end of its date.
  alertsCover(t) {
    return this.alertsAt !== null && t >= this.alertsAt && Math.floor(t / 86400) === Math.floor(this.alertsAt / 86400);
  }

  // A stop's name: a stop of the schedule, or a temporary stop of a detour.
  stopName(stopId) {
    const t = this.temporary.get(stopId);
    if (t) return t.name;
    const m = this.marker(stopId);
    return m ? m.name : stopId;
  }

  // A station's or stop's own marker: a platform marks its station.
  marker(stopId) {
    const s = this.schedule.stops.get(stopId);
    if (!s) return null;
    return s.parent && this.schedule.stops.has(s.parent) ? this.schedule.stops.get(s.parent) : s;
  }

  // What is in force at drawn time d. Returns which views changed: { map, list }.
  refresh(d) {
    const inForce = [];
    for (const a of this.alerts) {
      a.window = null;
      for (const p of a.periods) if (p[0] <= d && d < p[1]) { a.window = p; break; }
      if (a.window) inForce.push(a);
    }
    const date = serviceDate(d);
    for (const x of this.detours) x.inForce = x.alert ? Boolean(x.alert.window) : x.dates.has(date);
    const counts = new Map();
    for (const c of this.cancelled) {
      c.state = c.start === null ? 0 : c.start <= d ? 1 : c.start <= d + SOON_S ? 2 : 0;
      if (!c.state || !c.route) continue;
      const n = counts.get(c.route) || [0, 0];
      n[c.state - 1]++;
      counts.set(c.route, n);
    }
    const notServed = new Map();
    const mark = (stopId, why) => {
      const m = this.marker(stopId);
      if (!m) return;
      const n = notServed.get(m.id) || { stop: m, why: [] };
      if (why && !n.why.includes(why)) n.why.push(why);
      notServed.set(m.id, n);
    };
    for (const a of inForce) if (NOT_SERVED_EFFECTS.has(a.effect)) for (const s of a.stops) mark(s, a.header);
    for (const x of this.detours) if (x.inForce) for (const s of x.notServed) mark(s, x.alert ? x.alert.header : 'Detour');
    const tempInForce = new Map();
    for (const x of this.detours) if (x.inForce) for (const t of x.temporary) tempInForce.set(t.id, { stop: t, why: x.alert ? x.alert.header : 'Detour' });
    this.tempInForce = tempInForce;
    if (this.selected && !inForce.some((a) => a.id === this.selected)) this.selected = null;
    this.inForce = inForce;
    this.counts = counts;
    this.notServed = notServed;
    const mapKey = `${this.detours.filter((x) => x.inForce).map((x) => x.id).join()}|${[...notServed.keys()].join()}|${[...tempInForce.keys()].join()}|${this.selected}`;
    const listKey = `${inForce.map((a) => `${a.id}:${a.window[0]}`).join()}|${[...counts].map(([r, n]) => `${r}:${n}`).join()}|${this.selected}`;
    const changed = { map: mapKey !== this.mapKey, list: listKey !== this.listKey };
    this.mapKey = mapKey;
    this.listKey = listKey;
    return changed;
  }

  // The alerts list's entries: each alert in force, then one for cancelled trips on routes no alert informs.
  entries() {
    const covered = new Set();
    const list = this.inForce.map((a) => {
      const cancels = a.routes.filter((r) => this.counts.has(r.id)).map((r) => r.id);
      cancels.forEach((r) => covered.add(r));
      return { alert: a, cancels };
    });
    const rest = [...this.counts.keys()].filter((r) => !covered.has(r)).sort();
    if (rest.length) list.push({ alert: null, cancels: rest });
    return list;
  }
}

// ---------------------------------------------------------------------------------------------
// The vehicles as drawn: about one update behind the feed (specs/screens/map-viewer.md#vehicles)
//
// Every vehicle is drawn at one drawn time. Each update re-plans it as a straight line in real time that
// starts where it is, runs between half and twice the page's speed, and stops at the newest update's
// timestamp. Each vehicle slides from where it is drawn when an update arrives to its new position, which
// it reaches when the drawn time reaches the update. So nothing jumps however unevenly updates arrive.

const RATE_MIN = 0.5, RATE_MAX = 2;          // the drawn time's pace, as a multiple of the page's speed
const STEER_INTERVALS = 2;                   // a clock error is closed over about this many intervals
const RISE = 0.1;                            // how far the arrival estimate rises per earlier-than-expected update
const SNAP_INTERVALS = 4;                    // a longer gap between drawn and newest is drawn at once
const SLIDE_MS = 250;                        // a step or a pause slides every vehicle there in this much real time
const OFF_PATH_M = 3;                        // a reported position farther than this from its shape is off every known path

// A vehicle's distance along its shape at drawn time d: its slide from (t0, s0) to (t1, s1).
function slideAt(v, d) {
  if (!(v.t1 > v.t0) || d >= v.t1) return v.s1;
  if (d <= v.t0) return v.s0;
  return v.s0 + (v.s1 - v.s0) * (d - v.t0) / (v.t1 - v.t0);
}

// A vehicle reported more than OFF_PATH_M from the shape it would be drawn on, such as a detoured bus whose detour
// has not been read: drawn where reported, stepping at each update (specs/screens/map-viewer.md#vehicles).
function offPath(shape, lon, lat) {
  return distanceToShape(shape, lon, lat) > OFF_PATH_M;
}

// The free vehicle record: where the feed put it at each of its last two updates.
function freeVehicle(old, id, trip, shape, route, vp, t) {
  const lon = vp.position.longitude, lat = vp.position.latitude;
  const prev = old && old.free ? old.free.at1 : (old && old.vp ? { t: old.feedT, lon: old.vp.position.longitude, lat: old.vp.position.latitude } : null);
  let bearing = Number(vp.position.bearing);
  if (!Number.isFinite(bearing) || vp.position.bearing === undefined) {
    bearing = prev && (prev.lon !== lon || prev.lat !== lat)
      ? (Math.atan2(lon - prev.lon, lat - prev.lat) * 180 / Math.PI + 360) % 360 : (old && old.free ? old.free.bearing : 0);
  }
  return { id, trip, shape, route, vp, ghost: false, mode: route ? route.mode : modeOfId(id), seg: 0, next: null,
    vmax: old ? old.vmax : 0, feedS: 0, feedT: t, drawnS: 0,
    drawShape: null, checkAt: null, t0: t, s0: 0, t1: t, s1: 0,
    free: { at0: prev && prev.t < t ? prev : null, at1: { t, lon, lat }, bearing } };
}

// A straight path from one point to another, [lon, lat] each: how a vehicle not in service moves between two
// reported positions, since it has no shape (specs/behaviors/non-revenue.md#the-viewer).
function straight(a, b) {
  return makeShape([a, b]);
}

// Metres between two [lon, lat] points, by the distance rule.
function metres(a, b) {
  return Math.hypot(a[0] - b[0], a[1] - b[1]) * M_PER_DEG;
}

// The bearing the feed gives a vehicle, else 0.
function feedBearing(vp) {
  const b = Number(vp.position.bearing);
  return vp.position.bearing !== undefined && Number.isFinite(b) ? b : 0;
}

class Fleet {
  // speed: simulated seconds per real second while playing; 0 while the time stands still. paths: the
  // Disruptions that know which trips are detoured, or null to draw every trip on its scheduled shape.
  constructor(schedule, speed = FIXED ? 0 : SPEED, paths = null) {
    this.schedule = schedule;
    this.paths = paths;
    this.list = [];
    this.byId = new Map();
    this.tCur = null;         // header.timestamp of the newest update
    this.clockAt = 0;         // the drawn time's plan: drawn time clockD at real time clockAt (ms,
    this.clockD = null;       // performance.now), running at clockRate times the speed
    this.clockRate = 1;
    this.offset = null;       // estimate of (timestamp - speed * arrival time) of updates arriving early
    this.tween = null;        // a step's slide in real time: { at, ms, d0, d1 }
    this.updates = 0;
    this.snaps = 0;           // updates drawn at once: the first, and any after a long gap
    this.skipped = 0;         // entities whose trip or shape the schedule does not have
    this.inService = 0;       // vehicles on a trip in the newest update
    this.notInService = 0;    // and vehicles with no trip, drawn ghosted
    this.showDeadheads = true;   // false: entities with no trip are left out, as the Deadheads control hides them
    this.out = { lon: 0, lat: 0, bearing: 0, seg: 0 };
    this.setSpeed(speed);
    this.realloc(0);
  }

  setSpeed(speed) {
    this.speed = speed > 0 ? speed : 0;
    this.interval = intervalS(this.speed);   // simulated seconds in one update interval: the lag aimed for
  }

  realloc(n) {
    this.positions = new Float32Array(n * 2);
    this.angles = new Float32Array(n);
    this.colors = new Uint8Array(n * 4);
    this.sizes = new Float32Array(n);
    this.halos = new Uint8Array(n);
  }

  // The simulated time of the vehicles as drawn at real time `now`.
  drawnTime(now) {
    if (this.tCur === null) return null;
    const tw = this.tween;
    if (tw) return tw.d0 + (tw.d1 - tw.d0) * this.tweenAt(now);
    if (!(this.speed > 0)) return this.clockD;
    const d = this.clockD + this.speed * this.clockRate * Math.max(0, now - this.clockAt) / 1000;
    return Math.min(this.tCur, d);
  }

  // How far a step's slide has gone at real time `now`, 0 to 1.
  tweenAt(now) {
    const tw = this.tween;
    return tw ? Math.min(1, Math.max(0, now - tw.at) / tw.ms) : 1;
  }

  // Real milliseconds left in a step's slide.
  tweenLeft(now) {
    return this.tween ? Math.max(0, this.tween.at + this.tween.ms - now) : 0;
  }

  // Re-plan the drawn time at an update with timestamp t arriving at real time now, from drawn time d.
  steer(t, now, d, snap) {
    const sample = t - this.speed * now / 1000;
    if (snap || this.offset === null || sample < this.offset) this.offset = sample;
    else this.offset += RISE * (sample - this.offset);
    let rate = 1;
    if (!snap && this.interval > 0) {
      const error = (this.speed * now / 1000 + this.offset - this.interval) - d;
      rate = Math.min(RATE_MAX, Math.max(RATE_MIN, 1 + error / (STEER_INTERVALS * this.interval)));
    }
    this.clockAt = now;
    this.clockD = d;
    this.clockRate = rate;
  }

  // The shape the feed reports a vehicle on: its detour's modified shape, else its trip's scheduled shape.
  shapeOf(vp, trip) {
    const m = this.paths && vp.trip.startDate ? this.paths.shapeFor(vp.trip.tripId, vp.trip.startDate) : null;
    return m || this.schedule.shapes.get(trip.shape);
  }

  // A vehicle whose trip's shape changed (a detour read for the first time, or taken out) carries on along the
  // new shape from where it is drawn at drawn time d, if that point is on the new shape. Returns false if not.
  reshape(v, shape, d) {
    const at = { lon: 0, lat: 0, bearing: 0, seg: 0 }, on = { lon: 0, lat: 0, bearing: 0, seg: 0 };
    const s = slideAt(v, d);
    pointAt(v.shape, s, 0, at);
    const s2 = projectNear(shape, at.lon, at.lat, s);
    pointAt(shape, s2, 0, on);
    if (Math.hypot(on.lon - at.lon, on.lat - at.lat) * M_PER_DEG > 1) return false;
    // The last feed position on the new shape, if it is on it too; else the drawn point, now.
    pointAt(v.shape, v.feedS, 0, at);
    const f = projectNear(shape, at.lon, at.lat, v.feedS);
    pointAt(shape, f, 0, on);
    const feedOn = Math.hypot(on.lon - at.lon, on.lat - at.lat) * M_PER_DEG <= 1 && f >= s2;
    Object.assign(v, { shape, seg: 0, feedS: feedOn ? f : s2, feedT: feedOn ? v.feedT : d, drawnS: s2, drawShape: shape, checkAt: null });
    this.slide(v, d, s2, d, s2);
    return true;
  }

  // Where a vehicle is drawn at drawn time d, [lon, lat], by its slide (not a step's tween).
  drawnPoint(v, d) {
    if (v.free) {
      const a = v.free.at0 && d < v.free.at1.t ? v.free.at0 : v.free.at1;
      return [a.lon, a.lat];
    }
    const at = pointAt(v.shape, slideAt(v, d), 0, { lon: 0, lat: 0, bearing: 0, seg: 0 });
    return [at.lon, at.lat];
  }

  // A vehicle reported with no trip at t: drawn ghosted from this update, sliding from drawn time d to t along
  // `coords`, which run from where it is drawn to its reported point. `along` is how far the feed has had it
  // travel since its last report, for the bound.
  toGhost(v, id, vp, coords, t, d, along) {
    const to = [vp.position.longitude, vp.position.latitude];
    const path = makeShape(coords.length > 1 ? coords : [to, to]);
    const last = v ? (v.next || v) : null;
    let vmax = v ? v.vmax : 0;
    if (last && t > last.feedT) vmax = Math.max(vmax, along / (t - last.feedT));
    const g = v || { id };
    Object.assign(g, { id, trip: null, route: null, ghost: true, mode: modeOfId(id), vp, free: null, shape: path,
      drawShape: path, seg: 0, next: null, vmax, feedS: path.length, feedT: t, drawnS: 0, checkAt: null,
      bearing: feedBearing(vp) });
    this.slide(g, d, 0, t, path.length);
    return g;
  }

  // An entity with no trip, in an update at t taken at drawn time d.
  ingestGhost(vp, id, t, d, snap) {
    const v = this.byId.get(id);
    const to = [vp.position.longitude, vp.position.latitude];
    if (!v || snap) return this.toGhost(null, id, vp, [to, to], t, t, 0);
    if (v.ghost || v.free || v.next) {
      // Not in service, or between two states: a straight line from where it is drawn.
      const last = v.next || v;
      const from = [last.vp.position.longitude, last.vp.position.latitude];
      return this.toGhost(v, id, vp, [this.drawnPoint(v, d), to], t, d, metres(from, to));
    }
    // Its trip is over. It runs on along its trip's shape: to the reported point if that lies on the rest of the
    // shape (laid over at its terminal), else to the shape's end, its last stop, where its pull-in starts, and
    // from there straight to the reported point.
    const onRest = onRestOfShape(v.shape, to[0], to[1], v.feedS);
    const end = onRest ? projectForward(v.shape, to[0], to[1], v.feedS) : v.shape.length;
    const coords = subShape(v.shape, Math.min(slideAt(v, d), end), end);
    let along = end - v.feedS;
    if (!onRest) { along += metres(coords[coords.length - 1], to); coords.push(to); }
    return this.toGhost(v, id, vp, coords, t, d, along);
  }

  // Hide every vehicle with no trip at once (the Deadheads control), at real time `now`.
  dropGhosts(now) {
    const next = new Map();
    for (const [id, v] of this.byId) if (!this.ghostly(v)) next.set(id, v);
    this.adopt(next, this.skipped);
    this.notInService = 0;
    this.interpolate(now);
  }

  // Whether a vehicle is drawn ghosted: no trip in its newest report.
  ghostly(v) {
    return Boolean(v.ghost) && !(v.next && v.next.trip);
  }

  // Take one decoded FeedMessage that arrived at real time `now`. Returns false if it is not new.
  ingest(feed, now) {
    const t = Number(feed.header.timestamp);
    if (this.tCur !== null && t <= this.tCur) return false;
    const was = this.drawnTime(now);
    this.tween = null;
    const snap = was === null || !(this.speed > 0) || t - was > SNAP_INTERVALS * this.interval;
    const d = snap ? t : was;
    const next = new Map();
    let skipped = 0, inService = 0, notInService = 0;
    for (const e of feed.entity || []) {
      const vp = e.vehicle;
      if (!vp || !vp.position) continue;
      if (!vp.trip) {
        // Not in service: on a deadhead or laid over (specs/behaviors/non-revenue.md#the-viewer).
        if (!this.showDeadheads) continue;
        const id = (vp.vehicle && vp.vehicle.id) || e.id;
        next.set(id, this.ingestGhost(vp, id, t, d, snap));
        notInService++;
        continue;
      }
      const trip = this.schedule.trips.get(vp.trip.tripId);
      const shape = trip && this.shapeOf(vp, trip);
      if (!shape) { skipped++; continue; }
      inService++;
      const id = (vp.vehicle && vp.vehicle.id) || e.id;
      const lon = vp.position.longitude, lat = vp.position.latitude;
      const route = this.schedule.routes.get(trip.route) || this.schedule.routes.get(vp.trip.routeId);
      let v = this.byId.get(id);
      if (offPath(shape, lon, lat)) {
        next.set(id, freeVehicle(v, id, trip, shape, route, vp, t));
        continue;
      }
      if (v && v.free) v = null;   // back on a known shape: drawn there at once, as on a new trip
      if (v && !v.next && v.trip === trip && v.shape !== shape && (snap || !this.reshape(v, shape, d))) v = null;
      if (v && v.next) {
        if (v.next.trip === trip) {
          // Still running in, or just in: the position waiting on the new trip moves on, the run is not cut.
          const n = v.next, s = projectForward(n.shape, lon, lat, n.feedS);
          if (t > n.feedT) v.vmax = Math.max(v.vmax, (s - n.feedS) / (t - n.feedT));
          Object.assign(n, { route, vp, feedS: s, feedT: t });
          if (snap || d >= v.t1) this.takeNextTrip(v, d, t, snap);
          next.set(id, v);
          continue;
        }
        v = null;   // yet another trip: drawn where the feed puts it
      }
      if (v && v.ghost && !snap) {
        // Into service from a deadhead or a layover: a straight line from where it is drawn to its reported point
        // on its trip, which it takes up once it is drawn there, as a vehicle running in to its next trip does.
        const s = projectForward(shape, lon, lat, 0);
        const q = pointAt(shape, s, 0, { lon: 0, lat: 0, bearing: 0, seg: 0 });
        const to = [q.lon, q.lat], from = [v.vp.position.longitude, v.vp.position.latitude];
        const path = straight(this.drawnPoint(v, d), to);
        if (t > v.feedT) v.vmax = Math.max(v.vmax, metres(from, to) / (t - v.feedT));
        Object.assign(v, { shape: path, drawShape: path, seg: 0, feedS: path.length, feedT: t, drawnS: 0, checkAt: null });
        this.slide(v, d, 0, t, path.length);
        v.next = { trip, shape, route, vp, feedS: s, feedT: t, startS: s };
        next.set(id, v);
        continue;
      }
      if (v && v.trip !== trip && !snap && onRestOfShape(v.shape, lon, lat, v.feedS)) {
        // It reached the end of its trip and the feed already has it on the next one, at the same place.
        // It runs along the old shape to that point; it takes up the new trip once it is drawn there.
        const end = projectForward(v.shape, lon, lat, v.feedS);
        v.vmax = Math.max(v.vmax, (end - v.feedS) / (t - v.feedT));
        this.slide(v, d, slideAt(v, d), t, end);
        v.feedS = end;
        v.feedT = t;
        const start = projectForward(shape, lon, lat, 0);
        v.next = { trip, shape, route, vp, feedS: start, feedT: t, startS: start };
        next.set(id, v);
        continue;
      }
      if (!v || v.trip !== trip) {
        // New vehicle, or a new trip that starts somewhere else: drawn at its new position without animation.
        const s = projectForward(shape, lon, lat, 0);
        v = { id, trip, shape, route, vp, ghost: false, mode: route ? route.mode : modeOfId(id), seg: 0, next: null, vmax: 0,
          feedS: s, feedT: t, drawnS: s, checkAt: null };
        this.slide(v, t, s, t, s);
      } else {
        const s = projectForward(shape, lon, lat, v.feedS);
        if (t > v.feedT) v.vmax = Math.max(v.vmax, (s - v.feedS) / (t - v.feedT));
        this.slide(v, d, snap ? s : slideAt(v, d), t, s);
        if (snap) v.checkAt = null;
        Object.assign(v, { route, vp, feedS: s, feedT: t });
      }
      next.set(id, v);
    }
    this.adopt(next, skipped);
    this.inService = inService;
    this.notInService = notInService;
    this.tCur = t;
    this.steer(t, now, d, snap);
    if (snap) this.snaps++;
    this.updates++;
    this.interpolate(now);   // adopt() emptied the positions: never leave them for a reader to see at 0, 0
    return true;
  }

  adopt(next, skipped) {
    this.byId = next;
    // Ghosted vehicles first, so a vehicle in service is drawn over one that is not.
    this.list = [...next.values()].sort((a, b) => Number(this.ghostly(b)) - Number(this.ghostly(a)));
    this.skipped = skipped;
    this.realloc(this.list.length);
    this.list.forEach((v, i) => {
      if (this.ghostly(v)) {
        const c = GHOST[v.mode];
        this.colors.set([c[0], c[1], c[2], GHOST_ALPHA], i * 4);
        this.halos[i] = GHOST_HALO_ALPHA;
        this.sizes[i] = ICON_PX[v.mode];
        return;
      }
      const route = v.next && v.next.trip ? v.next.route : v.route;
      const c = route ? route.rgb : [136, 136, 136];
      this.colors.set([c[0], c[1], c[2], 255], i * 4);
      this.halos[i] = 255;
      this.sizes[i] = ICON_PX[route ? route.mode : v.mode || 'bus'];
    });
  }

  // Stop the drawn time where it is at real time `now` (Pause). Returns the drawn time.
  freeze(now) {
    const d = this.drawnTime(now);
    if (d === null) return null;
    this.tween = null;
    this.clockD = d;
    this.clockAt = now;
    this.setSpeed(0);
    return d;
  }

  // Run the drawn time again at `speed` from where it stands at real time `now` (Resume). Every vehicle
  // holds where it is drawn until the next update slides it on.
  play(speed, now) {
    const d = this.drawnTime(now);
    this.tween = null;
    this.setSpeed(speed);
    this.clockD = d;
    this.clockAt = now;
    this.clockRate = 1;
    this.offset = null;
    for (const v of this.list) v.checkAt = null;
  }

  // Show the feed at a fixed moment (Pause and the steps), taken at real time `now`. Each vehicle that keeps
  // its trip slides along its shape, forward or back, from where it is drawn to its new position over `ms` of
  // real time, and the drawn time runs to the moment with it. A vehicle whose new position is on the rest of
  // the shape it is drawn on runs along that shape, then takes its new trip; stepping back, one whose drawn
  // position is on the rest of its earlier trip's shape runs back along it. Any other is drawn there at once.
  place(feed, now, ms) {
    const t = Number(feed.header.timestamp);
    const d0 = this.drawnTime(now);
    if (d0 !== null) this.interpolate(now);
    const back = d0 !== null && t < d0;
    const at = { lon: 0, lat: 0, bearing: 0, seg: 0 };
    const next = new Map();
    let skipped = 0, inService = 0, notInService = 0;
    // Where a vehicle is drawn now, [lon, lat]: interpolate() above has just placed every vehicle.
    const shown = (v) => {
      if (v.free) return this.drawnPoint(v, d0);
      const p = pointAt(v.drawShape || v.shape, v.drawnS, 0, { lon: 0, lat: 0, bearing: 0, seg: 0 });
      return [p.lon, p.lat];
    };
    for (const e of feed.entity || []) {
      const vp = e.vehicle;
      if (!vp || !vp.position) continue;
      if (!vp.trip) {
        // Not in service: slides in a straight line from where it is drawn to where the feed puts it.
        if (!this.showDeadheads) continue;
        notInService++;
        const id = (vp.vehicle && vp.vehicle.id) || e.id;
        const to = [vp.position.longitude, vp.position.latitude], here = straight(to, to);
        const old = d0 === null ? null : this.byId.get(id);
        const v = old && !old.free ? old : { id, vmax: old ? old.vmax : 0 };
        let tw = null;
        if (old) { const path = straight(shown(old), to); tw = { shape: path, s0: 0, s1: path.length }; }
        Object.assign(v, { trip: null, route: null, ghost: true, mode: modeOfId(id), shape: here, vp, seg: 0, next: null,
          feedS: 0, feedT: t, checkAt: null, tw, bearing: feedBearing(vp) });
        if (!tw) { v.drawnS = 0; v.drawShape = here; }
        this.slide(v, t, 0, t, 0);
        next.set(id, v);
        continue;
      }
      const trip = this.schedule.trips.get(vp.trip.tripId);
      const shape = trip && this.shapeOf(vp, trip);
      if (!shape) { skipped++; continue; }
      inService++;
      const id = (vp.vehicle && vp.vehicle.id) || e.id;
      const lon = vp.position.longitude, lat = vp.position.latitude;
      const route = this.schedule.routes.get(trip.route) || this.schedule.routes.get(vp.trip.routeId);
      if (offPath(shape, lon, lat)) {
        const f = freeVehicle(this.byId.get(id), id, trip, shape, route, vp, t);
        f.free.at0 = null;   // a fixed moment: where the feed puts it then
        f.tw = null;
        next.set(id, f);
        continue;
      }
      let old = d0 === null ? null : this.byId.get(id);
      if (old && old.free) old = null;
      let s, tw = null;
      // The same trip on another shape (a detour read or taken out): where it is drawn on a part the two share.
      const shared = old && old.trip === trip && old.drawShape && old.drawShape !== shape
        ? onShapeNear(old.drawShape, old.drawnS, shape) : null;
      if (old && old.trip === trip && old.drawShape === shape) {
        s = projectNear(shape, lon, lat, old.drawnS);
        tw = { shape, s0: old.drawnS, s1: s };
      } else if (shared !== null) {
        s = projectNear(shape, lon, lat, shared);
        tw = { shape, s0: shared, s1: s };
      } else {
        s = projectForward(shape, lon, lat, 0);
        const cur = old && old.drawShape;
        if (old && old.ghost) {
          // Into service: a straight line from where it is drawn.
          pointAt(shape, s, 0, at);
          const path = straight(shown(old), [at.lon, at.lat]);
          tw = { shape: path, s0: 0, s1: path.length };
        } else if (cur && !back && onRestOfShape(cur, lon, lat, old.drawnS)) {
          tw = { shape: cur, s0: old.drawnS, s1: projectForward(cur, lon, lat, old.drawnS) };
        } else if (cur && back) {
          pointAt(cur, old.drawnS, 0, at);
          if (onRestOfShape(shape, at.lon, at.lat, s)) tw = { shape, s0: projectForward(shape, at.lon, at.lat, s), s1: s };
        }
      }
      const v = old || { id, vmax: 0 };
      Object.assign(v, { trip, shape, route, vp, ghost: false, mode: route ? route.mode : modeOfId(id), seg: 0, next: null,
        feedS: s, feedT: t, checkAt: null, tw });
      if (!tw) { v.drawnS = s; v.drawShape = shape; }
      this.slide(v, t, s, t, s);
      next.set(id, v);
    }
    this.adopt(next, skipped);
    this.inService = inService;
    this.notInService = notInService;
    this.tCur = t;
    this.clockD = t;
    this.clockAt = now;
    this.clockRate = 1;
    this.offset = null;
    this.setSpeed(0);
    this.tween = d0 !== null && ms > 0 ? { at: now, ms, d0, d1: t } : null;
    this.updates++;
    this.interpolate(now);   // as in ingest
  }

  slide(v, t0, s0, t1, s1) {
    v.t0 = t0; v.s0 = s0; v.t1 = t1; v.s1 = s1;
  }

  // A vehicle drawn at the end of its trip (or any vehicle after a long gap) takes up its next trip, from
  // that trip's first stop at drawn time d toward the newest position.
  takeNextTrip(v, d, t, snap) {
    const n = v.next;
    Object.assign(v, { trip: n.trip, shape: n.shape, route: n.route, vp: n.vp, feedS: n.feedS, feedT: n.feedT, seg: 0, next: null,
      ghost: false, mode: n.route ? n.route.mode : modeOfId(v.id) });
    this.slide(v, d, snap ? n.feedS : n.startS, t, n.feedS);
    if (snap) v.checkAt = null;
  }

  interpolate(now) {
    const d = this.drawnTime(now), out = this.out, list = this.list;
    const f = this.tween && now < this.tween.at + this.tween.ms ? this.tweenAt(now) : null;
    for (let i = 0; i < list.length; i++) {
      const v = list[i];
      if (v.free) {
        // Off every known path: the last position the feed reported at or before the drawn time.
        const at = v.free.at0 && d !== null && d < v.free.at1.t ? v.free.at0 : v.free.at1;
        this.positions[i * 2] = at.lon;
        this.positions[i * 2 + 1] = at.lat;
        this.angles[i] = v.free.bearing;
        continue;
      }
      let shape = v.shape, s;
      if (f !== null && v.tw) {
        shape = v.tw.shape;
        s = v.tw.s0 + (v.tw.s1 - v.tw.s0) * f;
      } else {
        s = slideAt(v, d);
      }
      v.drawnS = s;
      v.drawShape = shape;
      pointAt(shape, s, shape === v.shape ? v.seg : 0, out);
      if (shape === v.shape) v.seg = out.seg;
      this.positions[i * 2] = out.lon;
      this.positions[i * 2 + 1] = out.lat;
      // Standing with no trip (a straight path of no length): the way the feed says it points.
      this.angles[i] = shape.length < 0.5 && v.bearing !== undefined ? v.bearing : out.bearing;
    }
  }

  // The motion rule, checked on the state drawn at real time `now` against the state the previous check
  // saw (used by the headless check): each vehicle on its shape, between where it was last drawn and its
  // newest position, and no faster than the bound since the last check.
  check(now) {
    this.interpolate(now);
    let maxOff = 0, ahead = 0, behind = 0, fast = 0, offPathN = 0, offFeed = 0, ghosts = 0;
    this.list.forEach((v, i) => {
      if (this.ghostly(v)) ghosts++;
      if (v.free) {
        // Drawn where reported: at the feed's own point, never ahead of its newest update.
        offPathN++;
        const lon = this.positions[i * 2], lat = this.positions[i * 2 + 1];
        const pts = [v.free.at1, v.free.at0].filter(Boolean);
        if (!pts.some((p) => p.lon === lon && p.lat === lat)) offFeed++;
        return;
      }
      maxOff = Math.max(maxOff, distanceToShape(v.drawShape, this.positions[i * 2], this.positions[i * 2 + 1]));
      if (v.drawShape === v.shape && v.drawnS > v.feedS + 1e-6) ahead++;
      // A vehicle with no trip is checked along the straight path it is drawn on, which each update replaces.
      const key = v.ghost ? v.drawShape : v.trip;
      if (v.checkAt !== null && v.checkTrip === key && now > v.checkAt) {
        if (v.drawnS < v.checkS - 1e-6) behind++;
        if (v.drawnS - v.checkS > RATE_MAX * this.speed * v.vmax * (now - v.checkAt) / 1000 + 1e-3) fast++;
      }
      v.checkAt = now; v.checkS = v.drawnS; v.checkTrip = key;
    });
    return { vehicles: this.list.length, maxOffShapeM: maxOff, aheadOfLatestUpdate: ahead, behindPreviousDrawn: behind,
      fasterThanBound: fast, offPath: offPathN, offPathNotAtFeed: offFeed, notInService: ghosts };
  }

  // Vehicles drawn where reported, off every known path.
  offPathCount() {
    let n = 0;
    for (const v of this.list) if (v.free) n++;
    return n;
  }

  snapshot() {
    return this.list.map((v, i) => ({ id: v.id, trip: v.trip ? v.trip.id : null, ghost: this.ghostly(v), lon: this.positions[i * 2], lat: this.positions[i * 2 + 1], s: v.drawnS }));
  }
}

// ---------------------------------------------------------------------------------------------
// The feed

let FeedMessage = null;
// The first read goes out while the map is drawn. Its answer waits here until the map is drawn before it is decoded,
// so decoding takes no main thread from drawing. main() opens it.
const MAP_DRAWN = {};
MAP_DRAWN.promise = new Promise((resolve) => { MAP_DRAWN.open = resolve; });

async function loadDecoder() {
  const proto = await getOk(ASSETS.proto, 'text');
  FeedMessage = protobuf.parse(proto, { keepCase: false }).root.lookupType('transit_realtime.FeedMessage');
}

// One realtime feed, `vehicle-positions`, `trip-updates` or `alerts`, decoded. Counts the bytes read.
async function readFeed(query, signal, kind = 'vehicle-positions') {
  // Positions carry the non-revenue flag while deadheads are shown; the other two feeds ignore it, so they never do.
  const q = new URLSearchParams(query);
  if (kind === 'vehicle-positions' && DEADHEADS) q.set('non_revenue', '1');
  const url = `${PREFIX}/gtfs-rt/${kind}?${q}`;
  const { response: r, bytes } = await fetchBytes(url, { signal, stallMs: POLL_STALL_MS, init: { cache: 'no-store' } });
  await MAP_DRAWN.promise;
  if (signal && signal.aborted) throw new DOMException('The read was given up', 'AbortError');
  if (!r.ok) {
    const e = notOk(url, r, bytes);
    if (!e.service) e.message = `the feed answered ${r.status}`;
    throw e;
  }
  const count = window.__viewer.bytes[kind] || (window.__viewer.bytes[kind] = { reads: 0, bytes: 0, last: 0 });
  count.reads++;
  count.bytes += bytes.length;
  count.last = bytes.length;
  const msg = FeedMessage.decode(bytes);
  const feed = FeedMessage.toObject(msg, { longs: Number, enums: String, defaults: false });
  // What produced the response (specs/api/endpoints.md#what-produced-the-response).
  feed.producedBy = { profile: r.headers.get('Null-Island-Profile'), seed: r.headers.get('Null-Island-Seed') };
  return feed;
}

// ---------------------------------------------------------------------------------------------
// The map style, from the world files and the schedule

function labelPoints(world) {
  const features = [];
  const depots = depotSlugs(world);
  const centre = (ring) => {
    let a = 0, x = 0, y = 0;
    for (let i = 0; i < ring.length - 1; i++) {
      const [x0, y0] = ring[i], [x1, y1] = ring[i + 1];
      const c = x0 * y1 - x1 * y0;
      a += c; x += (x0 + x1) * c; y += (y0 + y1) * c;
    }
    return a ? [x / (3 * a), y / (3 * a)] : ring[0];
  };
  for (const f of world.features) {
    const p = f.properties;
    // A stadium and a depot are labelled by their site, found by its tags; a parking lot by its area, except a
    // depot's apron, which its depot's label names (specs/screens/map-viewer.md#map).
    const polygon = f.geometry.type === 'Polygon';
    const site = polygon && (p.leisure === 'stadium' ? 'stadium' : p.depot ? 'depot' : p.aeroway === 'aerodrome' ? 'aerodrome' : null);
    if (p.amenity === 'parking' && isApron(f, depots)) continue;
    const kind = site || (p.amenity === 'parking' && polygon ? 'parking' : f.id.split('/')[0]);
    if (!['island', 'district', 'water', 'park', 'place', 'stadium', 'depot', 'parking', 'aerodrome'].includes(kind) || !p.name) continue;
    const at = p.label_point || (f.geometry.type === 'Point' ? f.geometry.coordinates : centre(f.geometry.coordinates[0]));
    const props = { kind, name: p.name };
    if (kind === 'stadium') Object.assign(props, { id: f.id, capacity: p.capacity });
    if (kind === 'parking') Object.assign(props, { id: f.id, label: p.ref || p.name });
    if (kind === 'aerodrome') {
      Object.assign(props, { id: f.id, iata: p.iata || '', year: p['demand:passengers_year'], day: p['demand:passengers_day'],
        gates: gatesIn(world, f.geometry.coordinates[0]) });
    }
    features.push({ type: 'Feature', properties: props, geometry: { type: 'Point', coordinates: at } });
  }
  return { type: 'FeatureCollection', features };
}

// How many aeroway=gate points lie inside a ring: an airport's gates, counted from the map.
function gatesIn(world, ring) {
  const inside = ([x, y]) => {
    let c = false;
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const [xi, yi] = ring[i], [xj, yj] = ring[j];
      if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) c = !c;
    }
    return c;
  };
  return world.features.filter((f) => f.properties && f.properties.aeroway === 'gate' && f.geometry.type === 'Point'
    && inside(f.geometry.coordinates)).length;
}

function networkSources(alignments, schedule) {
  const lines = alignments.features.map((f) => {
    const r = schedule.routes.get(f.id) || { mode: 'bus', colour: '#888888', ref: '', name: '' };
    return { type: 'Feature', properties: { id: f.id, mode: r.mode, colour: r.colour, ref: r.ref, name: r.name }, geometry: f.geometry };
  });
  const stations = [], busStops = [];
  for (const s of schedule.stops.values()) {
    const geometry = { type: 'Point', coordinates: [s.lon, s.lat] };
    if (s.type === '1') {
      const mode = s.lines.some((l) => l.mode === 'rail') ? 'rail' : 'subway';
      stations.push({ type: 'Feature', properties: { id: s.id, name: s.name, mode }, geometry });
    } else if (!s.parent) {
      busStops.push({ type: 'Feature', properties: { id: s.id, name: s.name }, geometry });
    }
  }
  const fc = (features) => ({ type: 'FeatureCollection', features });
  return { lines: fc(lines), stations: fc(stations), busStops: fc(busStops) };
}

// The ids of base-map buildings drawn in parts: a part's slug is its building's slug, a hyphen and more
// (specs/world/base-map.md#rules-per-kind).
function withParts(world) {
  const slugs = world.features.filter((f) => f.id.startsWith('building-part/')).map((f) => f.id.slice('building-part/'.length));
  return world.features.filter((f) => f.id.startsWith('building/'))
    .filter((f) => slugs.some((s) => s.startsWith(`${f.id.slice('building/'.length)}-`))).map((f) => f.id);
}

// What the grounds of a venue add to the map beyond the world's own features, worked out from their tags
// (specs/screens/map-viewer.md#map): the floor of each stadium bowl (the holes of a building=stadium outline)
// and the markings of each four-cornered soccer pitch.
function groundsSource(world) {
  const features = [];
  const lineFeature = (coords) => ({ type: 'Feature', properties: { part: 'marking' }, geometry: { type: 'LineString', coordinates: coords } });
  for (const f of world.features) {
    const p = f.properties || {}, g = f.geometry;
    if (!g || g.type !== 'Polygon') continue;
    if (p.building === 'stadium') {
      for (const hole of g.coordinates.slice(1)) {
        features.push({ type: 'Feature', properties: { part: 'floor', id: f.id }, geometry: { type: 'Polygon', coordinates: [hole] } });
      }
    }
    if (p.leisure === 'pitch' && p.sport === 'soccer' && g.coordinates[0].length === 5) {
      for (const coords of pitchMarkings(g.coordinates[0])) features.push(lineFeature(coords));
    }
  }
  return { type: 'FeatureCollection', features };
}

// A soccer pitch's markings from its four corners, in metres by the distance rule: the outline, the halfway line,
// the centre circle (9.15 m) and the penalty areas (16.5 m deep, 40.3 m wide). The goal lines are the short sides.
function pitchMarkings(ring) {
  const pts = ring.slice(0, 4).map(([lon, lat]) => [lon * M_PER_DEG, lat * M_PER_DEG]);
  const len = (a, b) => Math.hypot(b[0] - a[0], b[1] - a[1]);
  const mid = (a, b) => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
  // Turn so that a-b and c-d are the goal lines.
  const [a, b, c, d] = len(pts[0], pts[1]) <= len(pts[1], pts[2]) ? pts : [pts[1], pts[2], pts[3], pts[0]];
  const along = (p, q, m) => { const l = len(p, q); return [p[0] + ((q[0] - p[0]) * m) / l, p[1] + ((q[1] - p[1]) * m) / l]; };
  const back = (xy) => [Math.round((xy[0] / M_PER_DEG) * 1e7) / 1e7, Math.round((xy[1] / M_PER_DEG) * 1e7) / 1e7];
  const out = [[a, b, c, d, a]];
  const h1 = mid(a, d), h2 = mid(b, c);   // the halfway line joins the middles of the touchlines
  out.push([h1, h2]);
  const centre = mid(h1, h2), r = 9.15, circle = [];
  for (let k = 0; k <= 48; k++) {
    const t = (k / 48) * 2 * Math.PI;
    circle.push([centre[0] + r * Math.cos(t), centre[1] + r * Math.sin(t)]);
  }
  out.push(circle);
  // Each penalty area: 20.15 m either side of the goal line's middle, 16.5 m toward the centre spot.
  for (const [p, q] of [[a, b], [c, d]]) {
    const m = mid(p, q), inward = along(m, centre, 16.5);
    const shift = (xy) => [xy[0] + inward[0] - m[0], xy[1] + inward[1] - m[1]];
    const s1 = along(m, p, 20.15), s2 = along(m, q, 20.15);
    out.push([s1, shift(s1), shift(s2), s2]);
  }
  return out.map((line) => line.map(back));
}

// The slugs of the depot sites, and whether a parking area is a depot's apron: its slug begins with its depot's slug
// and a hyphen (specs/world/base-map.md#depots). An apron's bays are mapped, so no stall rows are worked out for it.
function depotSlugs(world) {
  return world.features.filter((f) => f.properties && f.properties.depot && f.geometry && f.geometry.type === 'Polygon')
    .map((f) => f.id.split('/').slice(1).join('/'));
}
function isApron(f, depots) {
  const s = f.id.split('/').slice(1).join('/');
  return depots.some((d) => s.startsWith(`${d}-`));
}

// The ids of entrances that belong to a parking area: an entrance's slug is the area's slug, or that slug, a hyphen
// and more (specs/world/base-map.md#parking). They are drawn as parking entrances, not as a building's doors.
function parkingEntrances(world) {
  const lots = world.features.filter((f) => f.properties && f.properties.amenity === 'parking').map((f) => f.id.split('/').slice(1).join('/'));
  return world.features.filter((f) => f.id.startsWith('entrance/'))
    .filter((f) => { const s = f.id.slice('entrance/'.length); return lots.some((l) => s === l || s.startsWith(`${l}-`)); })
    .map((f) => f.id);
}

// The stall rows of every parking area, worked out from its outline in metres by the distance rule
// (specs/screens/map-viewer.md#map): rows east to west, two 5.5 m stalls back to back between 7 m aisles, kept 7 m
// in from the edge, each row divided into 2.7 m stalls. One feature per row for its edges, one for its stalls.
const STALL_M = 5.5, AISLE_M = 7, STALL_WIDTH_M = 2.7;
function parkingSource(world) {
  const features = [];
  const back = ([x, y]) => [Math.round((x / M_PER_DEG) * 1e7) / 1e7, Math.round((y / M_PER_DEG) * 1e7) / 1e7];
  const multi = (part, id, lines) => ({ type: 'Feature', properties: { part, id },
    geometry: { type: 'MultiLineString', coordinates: lines.map((l) => l.map(back)) } });
  const depots = depotSlugs(world);
  for (const f of world.features) {
    const p = f.properties || {}, g = f.geometry;
    if (!g || g.type !== 'Polygon' || p.amenity !== 'parking' || isApron(f, depots)) continue;
    const ring = g.coordinates[0].map(([lon, lat]) => [lon * M_PER_DEG, lat * M_PER_DEG]);
    // Where a line of latitude y crosses the outline: its westmost and eastmost points.
    const across = (y) => {
      const xs = [];
      for (let i = 0; i < ring.length - 1; i++) {
        const [x0, y0] = ring[i], [x1, y1] = ring[i + 1];
        if ((y0 <= y && y <= y1) || (y1 <= y && y <= y0)) xs.push(y0 === y1 ? Math.min(x0, x1) : x0 + ((x1 - x0) * (y - y0)) / (y1 - y0));
        if (y0 === y1 && y0 === y) xs.push(Math.max(x0, x1));
      }
      return xs.length ? [Math.min(...xs), Math.max(...xs)] : null;
    };
    const ys = ring.map((c) => c[1]);
    const bottom = Math.min(...ys) + AISLE_M;
    for (let top = Math.max(...ys) - AISLE_M; top - 2 * STALL_M >= bottom; top -= 2 * STALL_M + AISLE_M) {
      const low = top - 2 * STALL_M, a = across(top), b = across(low);
      if (!a || !b) continue;
      const west = Math.max(a[0], b[0]) + AISLE_M, east = Math.min(a[1], b[1]) - AISLE_M;
      if (east - west < 2 * STALL_WIDTH_M) continue;
      features.push(multi('row', f.id, [top, top - STALL_M, low].map((y) => [[west, y], [east, y]])));
      const stalls = [];
      for (let x = west; x <= east + 1e-6; x += STALL_WIDTH_M) stalls.push([[x, top], [x, low]]);
      features.push(multi('stall', f.id, stalls));
    }
  }
  return { type: 'FeatureCollection', features };
}

// An airport's paved ways and runway markings, worked out from the tags of its runways and taxiways
// (specs/screens/map-viewer.md#map), in metres by the distance rule: each runway's and taxiway's surface, its line
// widened to its width (square at a runway's ends, round at a taxiway's bends), and on each runway its threshold
// bars, centreline dashes, aiming point bars and the runway number at each end.
const RUNWAY_DASH_M = 30, RUNWAY_GAP_M = 20, THRESHOLD_FROM_END_M = 6, THRESHOLD_BAR_M = 30, THRESHOLD_BAR_WIDTH_M = 1.8;
const AIMING_FROM_END_M = 400, AIMING_LENGTH_M = 50, AIMING_WIDTH_M = 8, AIMING_GAP_M = 9, NUMBER_FROM_END_M = 50;
// Threshold bars across a runway, by its width: ICAO Annex 14's table.
const THRESHOLD_BARS = [[60, 16], [45, 12], [30, 8], [23, 6], [0, 4]];
function aerowaySource(world) {
  const features = [];
  const back = ([x, y]) => [Math.round((x / M_PER_DEG) * 1e7) / 1e7, Math.round((y / M_PER_DEG) * 1e7) / 1e7];
  const polygon = (part, id, ring) => ({ type: 'Feature', properties: { part, id },
    geometry: { type: 'Polygon', coordinates: [[...ring, ring[0]].map(back)] } });
  // The quadrilateral from a to b, offset l0 to l1 along it and w0 to w1 across it (left positive), in metres.
  const quad = (a, b, l0, l1, w0, w1) => {
    const len = Math.hypot(b[0] - a[0], b[1] - a[1]), ux = (b[0] - a[0]) / len, uy = (b[1] - a[1]) / len;
    const at = (l, w) => [a[0] + ux * l - uy * w, a[1] + uy * l + ux * w];
    return [at(l0, w0), at(l1, w0), at(l1, w1), at(l0, w1)];
  };
  const heading = (a, b) => ((Math.atan2(b[0] - a[0], b[1] - a[1]) * 180) / Math.PI + 360) % 360;
  const terminals = world.features.filter((f) => f.properties && f.properties.aeroway === 'terminal' && f.geometry.type === 'Polygon')
    .map((f) => f.geometry.coordinates[0].map(([lon, lat]) => [lon * M_PER_DEG, lat * M_PER_DEG]));
  for (const f of world.features) {
    const p = f.properties || {}, g = f.geometry;
    if (g && g.type === 'Point' && p.aeroway === 'gate') features.push(...gateDressing(f, terminals, quad, polygon, back));
    if (g && g.type === 'LineString' && p.aeroway === 'taxiway') {
      features.push({ type: 'Feature', properties: { part: 'taxiway-line', id: f.id }, geometry: g });
    }
    if (!g || g.type !== 'LineString' || !['runway', 'taxiway'].includes(p.aeroway) || !(Number(p.width) > 0)) continue;
    const w = Number(p.width), pts = g.coordinates.map(([lon, lat]) => [lon * M_PER_DEG, lat * M_PER_DEG]);
    for (let i = 0; i < pts.length - 1; i++) {
      const len = Math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]);
      if (len > 0) features.push(polygon(`${p.aeroway}-surface`, f.id, quad(pts[i], pts[i + 1], 0, len, -w / 2, w / 2)));
      if (p.aeroway === 'taxiway' && i > 0) {
        const joint = [];
        for (let k = 0; k < 16; k++) joint.push([pts[i][0] + (w / 2) * Math.cos((k * Math.PI) / 8), pts[i][1] + (w / 2) * Math.sin((k * Math.PI) / 8)]);
        features.push(polygon('taxiway-surface', f.id, joint));
      }
    }
    if (p.aeroway !== 'runway' || pts.length !== 2) continue;
    const ends = [[pts[0], pts[1]], [pts[1], pts[0]]];
    const len = Math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]);
    const numbers = String(p.ref || '').split('/');
    const bars = (THRESHOLD_BARS.find(([least]) => w >= least) || [0, 4])[1];
    for (const [k, [a, b]] of ends.entries()) {
      // Threshold bars, evenly across each half of the runway, 3 m clear of the centreline and of the edges.
      const inner = 3 + THRESHOLD_BAR_WIDTH_M / 2, outer = w / 2 - 3 - THRESHOLD_BAR_WIDTH_M / 2, n = bars / 2;
      for (let j = 0; j < n; j++) {
        for (const side of [-1, 1]) {
          const c = side * (inner + (j * (outer - inner)) / Math.max(1, n - 1));
          features.push(polygon('runway-marking', f.id, quad(a, b, THRESHOLD_FROM_END_M, THRESHOLD_FROM_END_M + THRESHOLD_BAR_M,
            c - THRESHOLD_BAR_WIDTH_M / 2, c + THRESHOLD_BAR_WIDTH_M / 2)));
        }
      }
      // Aiming point bars, one each side of the centreline.
      if (len > 2 * (AIMING_FROM_END_M + AIMING_LENGTH_M)) {
        for (const side of [-1, 1]) {
          const w0 = side * AIMING_GAP_M, w1 = side * (AIMING_GAP_M + AIMING_WIDTH_M);
          features.push(polygon('runway-marking', f.id, quad(a, b, AIMING_FROM_END_M, AIMING_FROM_END_M + AIMING_LENGTH_M,
            Math.min(w0, w1), Math.max(w0, w1))));
        }
      }
      // The number at this end: the one whose heading matches the heading along the runway from here.
      const h = heading(a, b);
      const number = numbers.find((n) => Math.abs((((Number(n) * 10 - h) % 360) + 540) % 360 - 180) <= 5) || numbers[k] || '';
      const at = quad(a, b, NUMBER_FROM_END_M, NUMBER_FROM_END_M, 0, 0)[0];
      if (number) {
        features.push({ type: 'Feature', properties: { part: 'runway-number', id: f.id, number, heading: h },
          geometry: { type: 'Point', coordinates: back(at) } });
      }
    }
    // Centreline dashes, from beyond the numbers at one end to the numbers at the other.
    const from = NUMBER_FROM_END_M + 40, to = len - NUMBER_FROM_END_M - 40, dashes = [];
    for (let l = from; l + RUNWAY_DASH_M <= to; l += RUNWAY_DASH_M + RUNWAY_GAP_M) {
      const [s0, s1] = quad(pts[0], pts[1], l, l + RUNWAY_DASH_M, 0, 0);
      dashes.push([back(s0), back(s1)]);
    }
    features.push({ type: 'Feature', properties: { part: 'runway-centreline', id: f.id },
      geometry: { type: 'MultiLineString', coordinates: dashes } });
  }
  return { type: 'FeatureCollection', features };
}

// What a gate adds to the map, from its point and its terminal's outline: the way out from the terminal is the outward
// normal of the outline's edge the gate stands on. A label point 13 m out, a yellow stand line 50 m out along the way an
// aircraft parks, and, at a gate whose ref ends in 0, 3 or 6, a parked aircraft. The aircraft are decoration
// (specs/screens/map-viewer.md#map): not features of the map and not in any feed.
const STAND_LINE_M = 50, GATE_LABEL_M = 13;
const AIRCRAFT = [   // a generic narrow-body, nose 4 m from the gate: [part, along from, along to, across from, across to, base, top]
  ['fuselage', 4, 42, -2, 2, 1.5, 5.5], ['wing', 18, 25, -17, 17, 2.5, 3.2], ['tail', 37, 41, -6.5, 6.5, 4.5, 5.2],
  ['fin', 35.5, 42, -0.6, 0.6, 5.5, 11],
];
function gateDressing(f, terminals, quad, polygon, back) {
  const at = [f.geometry.coordinates[0] * M_PER_DEG, f.geometry.coordinates[1] * M_PER_DEG];
  let best = null;
  for (const ring of terminals) {
    for (let i = 0; i < ring.length - 1; i++) {
      const [a, b] = [ring[i], ring[i + 1]], dx = b[0] - a[0], dy = b[1] - a[1], l2 = dx * dx + dy * dy;
      if (!l2) continue;
      const t = Math.max(0, Math.min(1, ((at[0] - a[0]) * dx + (at[1] - a[1]) * dy) / l2));
      const d = Math.hypot(a[0] + t * dx - at[0], a[1] + t * dy - at[1]);
      // A counterclockwise ring has the outside on its right: (dy, -dx).
      if (!best || d < best.d) best = { d, n: [dy / Math.sqrt(l2), -dx / Math.sqrt(l2)] };
    }
  }
  if (!best || best.d > 2) return [];
  const out = [{ type: 'Feature', properties: { part: 'gate-label', id: f.id, ref: f.properties.ref || '' },
    geometry: { type: 'Point', coordinates: back([at[0] + best.n[0] * GATE_LABEL_M, at[1] + best.n[1] * GATE_LABEL_M]) } }];
  const far = [at[0] + best.n[0] * 100, at[1] + best.n[1] * 100];
  const [s0, s1] = quad(at, far, 2, STAND_LINE_M, 0, 0);
  out.push({ type: 'Feature', properties: { part: 'taxiway-line', id: f.id }, geometry: { type: 'LineString', coordinates: [back(s0), back(s1)] } });
  if (/[036]$/.test(f.properties.ref || '')) {
    for (const [part, l0, l1, w0, w1, base, top] of AIRCRAFT) {
      const p = polygon('aircraft', f.id, quad(at, far, l0, l1, w0, w1));
      Object.assign(p.properties, { base, top, colour: part === 'fin' ? COLOURS.aircraftFin : COLOURS.aircraft });
      out.push(p);
    }
  }
  return out;
}

function style(world, alignments, buildings, schedule) {
  const kind = (k) => ['==', ['slice', ['get', 'id'], 0, k.length + 1], `${k}/`];
  const net = networkSources(alignments, schedule);
  const byClass = (primary, secondary, residential) => ['match', ['get', 'highway'], 'primary', primary, 'secondary', secondary, residential];
  const lotEntrance = ['in', ['get', 'id'], ['literal', parkingEntrances(world)]];
  return {
    version: 8,
    glyphs: `${location.origin}${ASSETS.glyphs}`,
    sources: {
      world: { type: 'geojson', data: world },
      labels: { type: 'geojson', data: labelPoints(world) },
      lines: { type: 'geojson', data: net.lines },
      stations: { type: 'geojson', data: net.stations },
      busStops: { type: 'geojson', data: net.busStops },
      buildings: { type: 'geojson', data: buildings },
      grounds: { type: 'geojson', data: groundsSource(world) },
      parking: { type: 'geojson', data: parkingSource(world) },
      aeroways: { type: 'geojson', data: aerowaySource(world) },
      // Disruptions at the drawn time (specs/screens/map-viewer.md#disruptions), empty until read.
      detourPaths: { type: 'geojson', data: EMPTY },
      detourClosed: { type: 'geojson', data: EMPTY },
      notServed: { type: 'geojson', data: EMPTY },
      highlightStops: { type: 'geojson', data: EMPTY },
      temporaryStops: { type: 'geojson', data: EMPTY },
    },
    layers: [
      { id: 'water', type: 'background', paint: { 'background-color': COLOURS.water } },
      { id: 'island', type: 'fill', source: 'world', filter: kind('island'), paint: { 'fill-color': COLOURS.land } },
      { id: 'district', type: 'fill', source: 'world', filter: kind('district'),
        paint: { 'fill-color': ['match', ['get', 'landuse'], 'commercial', COLOURS.commercial, 'industrial', COLOURS.industrial, COLOURS.residential] } },
      { id: 'park', type: 'fill', source: 'world', filter: kind('park'), paint: { 'fill-color': COLOURS.park } },
      { id: 'lake', type: 'fill', source: 'world', filter: kind('water'), paint: { 'fill-color': COLOURS.water } },
      // A venue's grounds, by their tags, at street level under the roads and the buildings: the floor of a stadium
      // bowl, any pitch and its markings, and any pedestrian area (specs/screens/map-viewer.md#map).
      { id: 'grounds-floor', type: 'fill', source: 'grounds', filter: ['==', ['get', 'part'], 'floor'],
        paint: { 'fill-color': COLOURS.bowlFloor } },
      { id: 'grounds-pitch', type: 'fill', source: 'world', filter: ['all', POLYGON, ['==', ['get', 'leisure'], 'pitch']],
        paint: { 'fill-color': COLOURS.pitch } },
      { id: 'grounds-pitch-markings', type: 'line', source: 'grounds', minzoom: 16.5, filter: ['==', ['get', 'part'], 'marking'],
        layout: { 'line-join': 'miter' },
        paint: { 'line-color': '#ffffff', 'line-opacity': 0.85, 'line-width': ['interpolate', ['linear'], ['zoom'], 16.5, 0.8, 19, 2.2] } },
      { id: 'grounds-plaza', type: 'fill', source: 'world',
        filter: ['all', POLYGON, ['==', ['get', 'highway'], 'pedestrian'], ['==', ['get', 'area'], 'yes']],
        paint: { 'fill-color': COLOURS.plaza, 'fill-outline-color': COLOURS.plazaEdge } },
      // A depot's ground, by its tags, at street level under the roads: the site, its parking apron and its bays,
      // and its yard tracks (specs/screens/map-viewer.md#map).
      { id: 'depot-site', type: 'fill', source: 'world', filter: ['all', POLYGON, ['has', 'depot']],
        paint: { 'fill-color': ['match', ['get', 'landuse'], 'railway', COLOURS.yard, COLOURS.garage], 'fill-outline-color': COLOURS.depotEdge } },
      // An airport's apron, taxiways and runways, by their tags, at street level under the parking, the roads and the
      // buildings: markings close in (specs/screens/map-viewer.md#map).
      { id: 'aeroway-apron', type: 'fill', source: 'world', filter: ['all', POLYGON, ['==', ['get', 'aeroway'], 'apron']],
        paint: { 'fill-color': COLOURS.apron, 'fill-outline-color': COLOURS.apronEdge } },
      { id: 'aeroway-taxiway', type: 'fill', source: 'aeroways', filter: ['==', ['get', 'part'], 'taxiway-surface'],
        paint: { 'fill-color': COLOURS.taxiway, 'fill-antialias': false } },
      { id: 'aeroway-taxiway-line', type: 'line', source: 'aeroways', minzoom: 15, filter: ['==', ['get', 'part'], 'taxiway-line'],
        paint: { 'line-color': COLOURS.taxiwayLine, 'line-width': ['interpolate', ['linear'], ['zoom'], 15, 0.8, 18, 2.4] } },
      { id: 'aeroway-runway', type: 'fill', source: 'aeroways', filter: ['==', ['get', 'part'], 'runway-surface'],
        paint: { 'fill-color': COLOURS.runway, 'fill-antialias': false } },
      { id: 'aeroway-runway-markings', type: 'fill', source: 'aeroways', minzoom: 14.5, filter: ['==', ['get', 'part'], 'runway-marking'],
        paint: { 'fill-color': COLOURS.runwayPaint } },
      { id: 'aeroway-runway-centreline', type: 'line', source: 'aeroways', minzoom: 14.5, filter: ['==', ['get', 'part'], 'runway-centreline'],
        paint: { 'line-color': COLOURS.runwayPaint, 'line-width': ['interpolate', ['exponential', 2], ['zoom'], 14.5, 0.7, 17, 1.6, 19, 6.4] } },
      // A runway number is paint: it lies flat on the runway, turned to face an aircraft landing at that end.
      { id: 'aeroway-runway-numbers', type: 'symbol', source: 'aeroways', minzoom: 14.5, filter: ['==', ['get', 'part'], 'runway-number'],
        layout: { 'text-field': ['get', 'number'], 'text-font': FONT_BOLD, 'text-rotate': ['get', 'heading'],
          'text-rotation-alignment': 'map', 'text-pitch-alignment': 'map', 'text-anchor': 'bottom',
          'text-size': ['interpolate', ['exponential', 2], ['zoom'], 14.5, 7, 16, 18, 18, 72],
          'text-allow-overlap': true, 'text-ignore-placement': true },
        paint: { 'text-color': COLOURS.runwayPaint } },
      // Any parking area, by its tags: asphalt at street level, faint stall rows close in (specs/screens/map-viewer.md#map).
      { id: 'parking', type: 'fill', source: 'world', filter: ['all', POLYGON, ['==', ['get', 'amenity'], 'parking']],
        paint: { 'fill-color': COLOURS.parking, 'fill-outline-color': COLOURS.parkingEdge } },
      { id: 'parking-rows', type: 'line', source: 'parking', minzoom: 16, filter: ['==', ['get', 'part'], 'row'],
        paint: { 'line-color': '#ffffff', 'line-opacity': 0.55, 'line-width': ['interpolate', ['linear'], ['zoom'], 16, 0.5, 19, 1.4] } },
      { id: 'parking-stalls', type: 'line', source: 'parking', minzoom: 17, filter: ['==', ['get', 'part'], 'stall'],
        paint: { 'line-color': '#ffffff', 'line-opacity': 0.45, 'line-width': ['interpolate', ['linear'], ['zoom'], 17, 0.5, 19, 1.1] } },
      { id: 'depot-bays', type: 'line', source: 'world', minzoom: 16, filter: ['all', POLYGON, ['==', ['get', 'amenity'], 'parking_space']],
        paint: { 'line-color': '#ffffff', 'line-opacity': 0.9, 'line-width': ['interpolate', ['linear'], ['zoom'], 16, 0.6, 19, 1.6] } },
      { id: 'depot-track-bed', type: 'line', source: 'world', minzoom: 14,
        filter: ['all', ['==', ['get', 'service'], 'yard'], ['!=', ['get', 'tunnel'], 'yes']],
        layout: { 'line-join': 'round' },
        paint: { 'line-color': COLOURS.ballast, 'line-width': ['interpolate', ['linear'], ['zoom'], 14, 1.5, 18, 7] } },
      { id: 'depot-tracks', type: 'line', source: 'world', minzoom: 14,
        filter: ['all', ['==', ['get', 'service'], 'yard'], ['!=', ['get', 'tunnel'], 'yes']],
        layout: { 'line-join': 'round' },
        paint: { 'line-color': COLOURS.track, 'line-width': ['interpolate', ['linear'], ['zoom'], 14, 0.7, 18, 2.2] } },
      { id: 'road-casing', type: 'line', source: 'world', filter: ['all', kind('road'), ['!=', ['get', 'highway'], 'residential']],
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: { 'line-color': COLOURS.casing, 'line-width': ['interpolate', ['linear'], ['zoom'], 11, byClass(2.5, 1.6, 0), 16, byClass(15, 11, 0)] } },
      { id: 'road-grid-casing', type: 'line', source: 'world', minzoom: 13.5, filter: ['all', kind('road'), ['==', ['get', 'highway'], 'residential']],
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: { 'line-color': COLOURS.casing, 'line-width': ['interpolate', ['linear'], ['zoom'], 13.5, 1, 16, 8] } },
      { id: 'road', type: 'line', source: 'world', filter: ['all', kind('road'), ['!=', ['get', 'highway'], 'residential']],
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: { 'line-color': COLOURS.road, 'line-width': ['interpolate', ['linear'], ['zoom'], 11, byClass(1.6, 1, 0), 16, byClass(12, 8.5, 0)] } },
      { id: 'road-grid', type: 'line', source: 'world', minzoom: 13.5, filter: ['all', kind('road'), ['==', ['get', 'highway'], 'residential']],
        layout: { 'line-cap': 'round', 'line-join': 'round' },
        paint: { 'line-color': COLOURS.road, 'line-width': ['interpolate', ['linear'], ['zoom'], 13.5, 0.5, 16, 6] } },
      { id: 'bridge', type: 'line', source: 'world', filter: kind('bridge'),
        paint: { 'line-color': '#8a8577', 'line-width': ['interpolate', ['linear'], ['zoom'], 11, 5, 16, 16] } },
      // The routes an alert shown on the map informs: a light halo under the line.
      { id: 'route-highlight-halo', type: 'line', source: 'lines', filter: NONE,
        layout: { 'line-join': 'round', 'line-cap': 'round' },
        paint: { 'line-color': HIGHLIGHT, 'line-opacity': 0.9, 'line-width': ['interpolate', ['linear'], ['zoom'], 11, 9, 16, 20] } },
      // The network. Subway: thin, light, dashed (underground). Rail: dark with a white dash. Bus: thin solid.
      { id: 'route-subway', type: 'line', source: 'lines', filter: ['==', ['get', 'mode'], 'subway'],
        paint: { 'line-color': ['get', 'colour'], 'line-opacity': 0.7, 'line-dasharray': [2, 1.2],
          'line-width': ['interpolate', ['linear'], ['zoom'], 11, 2, 16, 4] } },
      { id: 'route-bus', type: 'line', source: 'lines', filter: ['==', ['get', 'mode'], 'bus'],
        layout: { 'line-join': 'round', 'line-cap': 'round' },
        paint: { 'line-color': ['get', 'colour'], 'line-opacity': 0.85, 'line-width': ['interpolate', ['linear'], ['zoom'], 11, 1.6, 16, 3.5] } },
      { id: 'route-rail', type: 'line', source: 'lines', filter: ['==', ['get', 'mode'], 'rail'],
        layout: { 'line-join': 'round' },
        paint: { 'line-color': ['get', 'colour'], 'line-width': ['interpolate', ['linear'], ['zoom'], 11, 3.5, 16, 7] } },
      { id: 'route-rail-dash', type: 'line', source: 'lines', filter: ['==', ['get', 'mode'], 'rail'],
        paint: { 'line-color': '#ffffff', 'line-dasharray': [3, 3], 'line-width': ['interpolate', ['linear'], ['zoom'], 11, 1.2, 16, 2.5] } },
      // A detour in force: the stretch of the route not driven, covered pale grey with dark dashes, and the path
      // the buses take, dashed in the route's colour on a white casing. Wider while its alert is shown on the map.
      { id: 'detour-closed', type: 'line', source: 'detourClosed', layout: { 'line-join': 'round', 'line-cap': 'round' },
        paint: { 'line-color': '#cdc8bd', 'line-width': ['interpolate', ['linear'], ['zoom'], 11, ['case', ['get', 'hl'], 7, 5], 16, ['case', ['get', 'hl'], 14, 10]] } },
      { id: 'detour-closed-dash', type: 'line', source: 'detourClosed',
        paint: { 'line-color': '#3a3a3a', 'line-dasharray': [1.2, 1.2], 'line-width': ['interpolate', ['linear'], ['zoom'], 11, 1.5, 16, 3] } },
      { id: 'detour-path-casing', type: 'line', source: 'detourPaths', layout: { 'line-join': 'round', 'line-cap': 'round' },
        paint: { 'line-color': '#ffffff', 'line-width': ['interpolate', ['linear'], ['zoom'], 11, ['case', ['get', 'hl'], 8, 5.5], 16, ['case', ['get', 'hl'], 15, 11]] } },
      { id: 'detour-path', type: 'line', source: 'detourPaths', layout: { 'line-join': 'round' },
        paint: { 'line-color': ['get', 'colour'], 'line-dasharray': [1.6, 0.9],
          'line-width': ['interpolate', ['linear'], ['zoom'], 11, ['case', ['get', 'hl'], 4.5, 3], 16, ['case', ['get', 'hl'], 9, 6]] } },
      // Stations and stops sit on the ground: under the vehicles and the buildings, labels on top.
      { id: 'bus-stops', type: 'circle', source: 'busStops', minzoom: 14.5,
        paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], 14.5, 2.5, 17, 5], 'circle-color': '#ffffff',
          'circle-stroke-color': '#555555', 'circle-stroke-width': 1.5, 'circle-pitch-alignment': 'map' } },
      // A parking area's entrance sits on its road: a blue disc with a white P at street level, under the vehicles.
      { id: 'parking-entrances', type: 'circle', source: 'world', minzoom: 15, filter: ['all', POINT, ['has', 'entrance'], lotEntrance],
        paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], 15, 4.5, 18, 9], 'circle-color': COLOURS.parkingSign,
          'circle-stroke-color': '#ffffff', 'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 15, 1.2, 18, 2], 'circle-pitch-alignment': 'map' } },
      { id: 'parking-entrances-p', type: 'symbol', source: 'world', minzoom: 15, filter: ['all', POINT, ['has', 'entrance'], lotEntrance],
        layout: { 'text-field': 'P', 'text-font': FONT_BOLD, 'text-size': ['interpolate', ['linear'], ['zoom'], 15, 7, 18, 13],
          'text-allow-overlap': true, 'text-ignore-placement': true },
        paint: { 'text-color': '#ffffff' } },
      { id: 'stations', type: 'circle', source: 'stations',
        paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], 11, 3.5, 16, 8], 'circle-color': '#ffffff',
          'circle-stroke-color': '#2b2b2b', 'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 11, 1.5, 16, 2.5] } },
      // Stops an alert shown on the map informs, and stops not served at the drawn time: a red ring and cross.
      { id: 'highlight-stops', type: 'circle', source: 'highlightStops',
        paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], 11, 8, 16, 14], 'circle-color': 'rgba(0,0,0,0)',
          'circle-stroke-color': HIGHLIGHT_RING, 'circle-stroke-width': 3, 'circle-pitch-alignment': 'map' } },
      { id: 'not-served', type: 'circle', source: 'notServed',
        paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], 11, 5.5, 16, 10], 'circle-color': '#ffffff',
          'circle-stroke-color': NOT_SERVED, 'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 11, 2, 16, 3] } },
      { id: 'not-served-cross', type: 'symbol', source: 'notServed',
        layout: { 'text-field': '\u00d7', 'text-font': FONT_BOLD, 'text-size': ['interpolate', ['linear'], ['zoom'], 11, 13, 16, 22],
          'text-allow-overlap': true, 'text-ignore-placement': true, 'text-offset': [0, -0.05] },
        paint: { 'text-color': NOT_SERVED } },
      // A temporary stop of a detour in force: a white disc with an amber ring and a bold T, never like a stop of the schedule.
      { id: 'temporary-stops', type: 'circle', source: 'temporaryStops',
        paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], 11, 6.5, 16, 11], 'circle-color': '#ffffff',
          'circle-stroke-color': TEMPORARY, 'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 11, 2, 16, 3] } },
      { id: 'temporary-stops-t', type: 'symbol', source: 'temporaryStops',
        layout: { 'text-field': 'T', 'text-font': FONT_BOLD, 'text-size': ['interpolate', ['linear'], ['zoom'], 11, 10, 16, 15],
          'text-allow-overlap': true, 'text-ignore-placement': true },
        paint: { 'text-color': TEMPORARY } },
      // Parked aircraft at some gates: decoration, not world features (specs/screens/map-viewer.md#map).
      { id: 'aeroway-aircraft', type: 'fill-extrusion', source: 'aeroways', minzoom: 14, filter: ['==', ['get', 'part'], 'aircraft'],
        paint: { 'fill-extrusion-color': ['get', 'colour'], 'fill-extrusion-base': ['get', 'base'], 'fill-extrusion-height': ['get', 'top'] } },
      // Vehicles are drawn here by deck.gl, below the buildings.
      { id: 'buildings', type: 'fill-extrusion', source: 'buildings', minzoom: 12,
        paint: { 'fill-extrusion-color': COLOURS.building, 'fill-extrusion-height': ['get', 'height'], 'fill-extrusion-opacity': 0.9 } },
      // Base-map buildings, one layer, solid: a building with parts is drawn by its parts alone, each from
      // its min_height to its height, in its building:colour if it has one.
      { id: 'buildings-world', type: 'fill-extrusion', source: 'world',
        filter: ['any', kind('building-part'), ['all', kind('building'), ['!', ['in', ['get', 'id'], ['literal', withParts(world)]]]]],
        paint: { 'fill-extrusion-color': ['coalesce', ['get', 'building:colour'], COLOURS.building], 'fill-extrusion-opacity': 1,
          'fill-extrusion-base': ['to-number', ['coalesce', ['get', 'min_height'], 0]],
          'fill-extrusion-height': ['to-number', ['coalesce', ['get', 'height'], ['*', 3, ['to-number', ['get', 'building:levels']]]]] } },
      // Entrances sit on their building's outline, where a wall would hide them: drawn over the buildings.
      { id: 'entrances', type: 'circle', source: 'world', minzoom: 15, filter: ['all', POINT, ['has', 'entrance'], ['!', lotEntrance]],
        paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], 15, 2.5, 18, 5], 'circle-color': '#2b2b2b',
          'circle-stroke-color': '#ffffff', 'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 15, 1, 18, 1.8] } },
      { id: 'depot-gates', type: 'circle', source: 'world', minzoom: 15, filter: ['all', POINT, ['==', ['get', 'barrier'], 'gate']],
        paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], 15, 2.5, 18, 5], 'circle-color': '#2b2b2b',
          'circle-stroke-color': '#ffffff', 'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 15, 1, 18, 1.8] } },
      // An airport's gates stand on its terminal's outline, like entrances: drawn over the buildings.
      { id: 'aeroway-gates', type: 'circle', source: 'world', minzoom: 15, filter: ['all', POINT, ['==', ['get', 'aeroway'], 'gate']],
        paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], 15, 2.5, 18, 5.5], 'circle-color': COLOURS.gate,
          'circle-stroke-color': '#2b2b2b', 'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 15, 1, 18, 1.8] } },
      { id: 'label-road', type: 'symbol', source: 'world', minzoom: 15, filter: kind('road'),
        layout: { 'symbol-placement': 'line', 'text-field': ['get', 'name'], 'text-font': FONT, 'text-size': 11 },
        paint: { 'text-color': '#4a4a4a', 'text-halo-color': COLOURS.halo, 'text-halo-width': 1.5 } },
      { id: 'label-bus-stop', type: 'symbol', source: 'busStops', minzoom: 16.5,
        layout: { 'text-field': ['get', 'name'], 'text-font': FONT, 'text-size': 11, 'text-anchor': 'left', 'text-offset': [0.7, 0], 'text-optional': true },
        paint: { 'text-color': '#3d3d3d', 'text-halo-color': COLOURS.halo, 'text-halo-width': 1.5 } },
      { id: 'label-park', type: 'symbol', source: 'labels', minzoom: 13, filter: ['==', ['get', 'kind'], 'park'],
        layout: { 'text-field': ['get', 'name'], 'text-font': FONT, 'text-size': 12 },
        paint: { 'text-color': '#2f5d1e', 'text-halo-color': COLOURS.halo, 'text-halo-width': 1.5 } },
      { id: 'label-stadium', type: 'symbol', source: 'labels', minzoom: 13, filter: ['==', ['get', 'kind'], 'stadium'],
        // At its centre when there is room, else beside the venue, so a station label near it never hides it.
        layout: { 'text-field': ['get', 'name'], 'text-font': FONT_BOLD, 'text-size': ['interpolate', ['linear'], ['zoom'], 13, 12, 17, 15],
          'text-variable-anchor': ['center', 'top', 'bottom', 'left', 'right'], 'text-radial-offset': 1.2 },
        paint: { 'text-color': COLOURS.label, 'text-halo-color': COLOURS.halo, 'text-halo-width': 2 } },
      { id: 'label-parking', type: 'symbol', source: 'labels', minzoom: 15, filter: ['==', ['get', 'kind'], 'parking'],
        layout: { 'text-field': ['format', 'P', { 'font-scale': 1.6 }, '\n', {}, ['get', 'label'], { 'font-scale': 0.9 }],
          'text-font': FONT_BOLD, 'text-size': 13, 'text-line-height': 1.1 },
        paint: { 'text-color': COLOURS.parkingSign, 'text-halo-color': COLOURS.halo, 'text-halo-width': 1.8 } },
      { id: 'label-depot', type: 'symbol', source: 'labels', minzoom: 13, filter: ['==', ['get', 'kind'], 'depot'],
        layout: { 'text-field': ['get', 'name'], 'text-font': FONT_BOLD, 'text-size': ['interpolate', ['linear'], ['zoom'], 13, 11, 17, 14],
          'text-variable-anchor': ['center', 'top', 'bottom', 'left', 'right'], 'text-radial-offset': 1.2 },
        paint: { 'text-color': COLOURS.label, 'text-halo-color': COLOURS.halo, 'text-halo-width': 2 } },
      { id: 'label-entrance', type: 'symbol', source: 'world', minzoom: 16.5, filter: ['all', POINT, ['has', 'entrance'], ['has', 'ref'], ['!', lotEntrance]],
        layout: { 'text-field': ['case', ['==', ['get', 'entrance'], 'main'], ['concat', 'Gate ', ['get', 'ref']], ['get', 'ref']],
          'text-font': FONT_BOLD, 'text-size': 12, 'text-variable-anchor': ['left', 'right', 'top', 'bottom'], 'text-radial-offset': 0.8 },
        paint: { 'text-color': COLOURS.label, 'text-halo-color': COLOURS.halo, 'text-halo-width': 1.8 } },
      // A gate's label stands just out from the terminal, on the apron, clear of the pier.
      { id: 'label-gate', type: 'symbol', source: 'aeroways', minzoom: 16.5, filter: ['==', ['get', 'part'], 'gate-label'],
        layout: { 'text-field': ['get', 'ref'], 'text-font': FONT_BOLD, 'text-size': 11, 'text-allow-overlap': true },
        paint: { 'text-color': COLOURS.label, 'text-halo-color': COLOURS.halo, 'text-halo-width': 1.8 } },
      { id: 'label-airport', type: 'symbol', source: 'labels', minzoom: 12, filter: ['==', ['get', 'kind'], 'aerodrome'],
        layout: { 'text-field': ['format', ['get', 'name'], {}, '\n', {}, ['get', 'iata'], { 'font-scale': 1.25 }],
          'text-font': FONT_BOLD, 'text-size': ['interpolate', ['linear'], ['zoom'], 12, 12, 17, 15], 'text-line-height': 1.15,
          'text-variable-anchor': ['center', 'top', 'bottom', 'left', 'right'], 'text-max-width': 12 },
        paint: { 'text-color': COLOURS.label, 'text-halo-color': COLOURS.halo, 'text-halo-width': 2 } },
      { id: 'label-district', type: 'symbol', source: 'labels', minzoom: 11.5, filter: ['==', ['get', 'kind'], 'district'],
        layout: { 'text-field': ['upcase', ['get', 'name']], 'text-font': FONT_BOLD, 'text-size': 12, 'text-letter-spacing': 0.12 },
        paint: { 'text-color': '#5a5246', 'text-halo-color': COLOURS.halo, 'text-halo-width': 1.5 } },
      { id: 'label-island', type: 'symbol', source: 'labels', maxzoom: 11.5, filter: ['==', ['get', 'kind'], 'island'],
        layout: { 'text-field': ['get', 'name'], 'text-font': FONT_BOLD, 'text-size': 15 },
        paint: { 'text-color': COLOURS.label, 'text-halo-color': COLOURS.halo, 'text-halo-width': 2 } },
      // Water names sit above the district names in the stack so they win a collision,
      // and are drawn dark with a solid halo: pale blue text on blue water was hard to see.
      { id: 'label-water', type: 'symbol', source: 'labels', filter: ['in', ['get', 'kind'], ['literal', ['water', 'place']]],
        layout: { 'text-field': ['get', 'name'], 'text-font': FONT_BOLD, 'text-size': ['interpolate', ['linear'], ['zoom'], 10, 12, 14, 15],
          'text-letter-spacing': 0.08, 'text-padding': 1 },
        paint: { 'text-color': COLOURS.waterLabel, 'text-halo-color': COLOURS.halo, 'text-halo-width': 1.8 } },
      { id: 'label-station', type: 'symbol', source: 'stations', minzoom: 11.8,
        layout: { 'text-field': ['get', 'name'], 'text-font': FONT_BOLD, 'text-size': ['interpolate', ['linear'], ['zoom'], 12, 11, 16, 14],
          'text-anchor': 'top', 'text-offset': [0, 0.7], 'text-optional': true },
        paint: { 'text-color': COLOURS.label, 'text-halo-color': COLOURS.halo, 'text-halo-width': 2 } },
    ],
  };
}

// ---------------------------------------------------------------------------------------------
// Vehicle layer: deck.gl IconLayer interleaved in MapLibre, below the buildings, positions
// interpolated on the CPU each frame (specs/screens/map-viewer.md#vehicle-layer)

function markerAtlas() {
  const modes = Object.keys(MARKERS);
  const c = document.createElement('canvas');
  c.width = 64 * modes.length * 2;
  c.height = 64;
  const g = c.getContext('2d');
  const mapping = {};
  modes.forEach((mode, k) => {
    for (const [j, halo] of [[0, false], [1, true]]) {
      const x0 = (k * 2 + j) * 64;
      g.save();
      g.translate(x0 + 32, 32);
      g.scale(halo ? 0.8 : 0.66, halo ? 0.8 : 0.66);
      g.translate(-32, -32);
      g.fillStyle = '#ffffff';
      g.strokeStyle = '#ffffff';
      g.lineJoin = 'round';
      g.lineWidth = 12;
      for (const poly of MARKERS[mode]) {
        g.beginPath();
        poly.forEach(([x, y], i) => (i ? g.lineTo(x, y) : g.moveTo(x, y)));
        g.closePath();
        g.fill();
        if (halo) g.stroke();
      }
      g.restore();
      mapping[halo ? `${mode}-halo` : mode] = { x: x0, y: 0, width: 64, height: 64, mask: true };
    }
  });
  return { atlas: c.toDataURL(), mapping };
}

function markerSvg(mode, colour, opacity = 1) {
  const polys = MARKERS[mode].map((p) => `<polygon points="${p.map((q) => q.join(',')).join(' ')}" fill="${colour}" stroke="#fff" stroke-width="6" paint-order="stroke" stroke-linejoin="round"${opacity < 1 ? ` opacity="${opacity.toFixed(2)}"` : ''}/>`).join('');
  return `<svg width="16" height="16" viewBox="0 0 64 64" aria-hidden="true">${polys}</svg>`;
}

class VehicleLayer {
  constructor(map, fleet) {
    this.map = map;
    this.fleet = fleet;
    this.frameNo = 0;
    this.version = 0;
    const { atlas, mapping } = markerAtlas();
    this.atlas = atlas;
    this.mapping = mapping;
    this.overlay = new deck.MapboxOverlay({ interleaved: true, layers: [] });
    map.addControl(this.overlay);
  }

  frame(now) {
    const f = this.fleet;
    f.interpolate(now);
    const n = f.list.length;
    const pos = f.positions, ang = f.angles, col = f.colors, size = f.sizes, halo = f.halos, list = f.list;
    // Markers grow as the camera comes closer, up to two and a half times their size at the whole island.
    const sizeScale = Math.min(2.5, Math.max(1, 2 ** ((this.map.getZoom() - 12.5) * 0.45)));
    // Nothing drawn has changed (paused, or waiting for an update): give the layer nothing new, so it asks the map
    // for no frame and the map can stop drawing (specs/screens/map-viewer.md#vehicle-layer).
    if (!this.changed(f, sizeScale)) return;
    this.frameNo++;
    if (f.updates !== this.version) this.version = f.updates;
    const common = {
      data: { length: n }, iconAtlas: this.atlas, iconMapping: this.mapping, billboard: false, sizeUnits: 'pixels', sizeScale,
      beforeId: 'buildings',
      getPosition: (d, { index, target }) => { target[0] = pos[index * 2]; target[1] = pos[index * 2 + 1]; target[2] = 0; return target; },
      getAngle: (d, { index }) => -ang[index],
      getSize: (d, { index }) => size[index],
      updateTriggers: { getPosition: this.frameNo, getAngle: this.frameNo, getSize: this.version, getIcon: this.version, getColor: this.version },
    };
    this.overlay.setProps({ layers: [
      new deck.IconLayer({ ...common, id: 'vehicle-halos', getIcon: (d, { index }) => `${list[index].mode || 'bus'}-halo`,
        getColor: (d, { index, target }) => { target[0] = target[1] = target[2] = 255; target[3] = halo[index]; return target; } }),
      new deck.IconLayer({ ...common, id: 'vehicles', pickable: true,
        getIcon: (d, { index }) => list[index].mode || 'bus',
        getColor: (d, { index, target }) => { for (let k = 0; k < 4; k++) target[k] = col[index * 4 + k]; return target; } }),
    ] });
  }

  // Whether anything the layer draws differs from what it was last given: a vehicle, a position, an angle, a colour,
  // a size, a halo, or the markers' scale. Keeps a copy of what it compared.
  changed(f, sizeScale) {
    const now = [f.positions, f.angles, f.colors, f.sizes, f.halos];
    const last = this.last;
    let same = last && last.sizeScale === sizeScale && last.updates === f.updates && last.list.length === f.list.length
      && f.list.every((v, i) => v === last.list[i]);
    for (let k = 0; same && k < now.length; k++) {
      const a = now[k], b = last.arrays[k];
      if (a.length !== b.length) { same = false; break; }
      for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) { same = false; break; }
    }
    if (same) return false;
    this.last = { sizeScale, updates: f.updates, list: f.list.slice(), arrays: now.map((a) => a.slice()) };
    return true;
  }

  pick(point) {
    const info = this.overlay.pickObject({ x: point.x, y: point.y, radius: 6, layerIds: ['vehicles'] });
    return info && info.index >= 0 ? this.fleet.list[info.index] : null;
  }
}

// ---------------------------------------------------------------------------------------------
// Panel: clock, status, time form, legend, details

const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

function clockText(t) {
  const d = new Date(Math.floor(t) * 1000);
  const iso = d.toISOString();
  return `${WEEKDAYS[d.getUTCDay()]} ${iso.slice(0, 10)} ${iso.slice(11, 19)} UTC`;
}

function speedText() {
  return wantPlaying() ? `${T.speed}x` : 'paused';
}

// Whether the time runs, or will run once the first moment is shown when Pause was pressed while loading.
function wantPlaying() {
  return T.want !== null ? T.want : T.playing;
}

// ---------------------------------------------------------------------------------------------
// Time controls: step back, pause and resume, step forward, copy link
// (specs/screens/map-viewer.md#time-controls)

const HOLD_MS = 400, REPEAT_MS = 250;   // a held step button or key: first repeat, then every

const T = {
  playing: !FIXED,
  speed: RESUME,        // the speed while playing, and the speed Resume plays at
  moment: null,         // the paused moment, Unix seconds on the feed's step
  anchor: null,         // the feed's clock after a Resume: { at, speed, from }
  gen: 0,               // bumped to stop a polling loop
  seq: 0,               // the newest fixed-moment read; older answers are ignored
  abort: null,
  pending: false,       // a fixed-moment read is in flight
  hold: null,
  resumeTimer: null,
  want: null,           // Pause or Resume pressed before the first moment is shown: true to play, false to pause
};

function stepText(seconds) {
  return seconds % 60 === 0 ? `±${seconds / 60} min` : `±${seconds} s`;
}

// The address of what is on screen: paused, the moment and the speed to resume at; playing, the moment
// Resume was pressed and the speed. Keeps the path, profile, seed and camera.
function sessionPath() {
  const parts = T.playing
    ? [`at=${isoSecond(T.anchor.at)}`, `speed=${T.speed}`]
    : [`at=${isoSecond(T.moment)}`, ...(T.speed !== 1 ? [`resume=${T.speed}`] : [])];
  for (const name of KEEP) if (QS.has(name)) parts.push(`${name}=${encodeURIComponent(QS.get(name))}`);
  if (!DEADHEADS) parts.push('deadheads=0');
  return `${location.pathname}?${parts.join('&')}${location.hash}`;
}

function writeAddress() {
  history.replaceState(history.state, '', sessionPath());
}

// The link Copy link copies: the full address of the paused moment. Null while playing.
function momentLink() {
  return T.playing || T.moment === null ? null : `${location.origin}${sessionPath()}`;
}

let flashTimer = null;
function flash(text) {
  const el = $('flash');
  el.textContent = text;
  $('status-line').classList.add('flashing');
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => { $('status-line').classList.remove('flashing'); el.textContent = ''; }, 2000);
}

// Whether the first moment is shown, so the time controls can act on it.
function momentShown(state) {
  return Boolean(state.fleet && state.fleet.tCur !== null) && (T.playing || T.moment !== null);
}

function renderTime(state) {
  const ready = momentShown(state);
  const range = state.schedule ? state.schedule.range : [-Infinity, Infinity];
  const step = stepS(T.speed);
  const pp = $('play-pause');
  const playing = wantPlaying();
  pp.setAttribute('aria-pressed', String(!playing));
  pp.title = playing ? 'Pause (Space)' : 'Resume (Space)';
  // Pause and Resume are kept while loading and applied once the first moment is shown; never disabled.
  pp.disabled = false;
  $('step-back').disabled = !ready || (!T.playing && T.moment - step < range[0]);
  $('step-forward').disabled = !ready || (!T.playing && T.moment + step > range[1]);
  $('copy-link').disabled = !ready || T.playing;
  $('step-size').textContent = stepText(step);
  if (T.playing) $('link-box').hidden = true;
  if (state.report) setStatus(state.report);
  else $('status').textContent = T.want !== null ? speedText() : '';   // what a press while loading will do
  if (FEEDS.open) refreshFeeds(state);   // a step or a pause changes the moment the links name
}

function setStatus(r) {
  const s = $('status');
  s.textContent = (r.n ? `${r.n} vehicle${r.n === 1 ? '' : 's'} in service` : 'No vehicles in service at this time')
    + (r.out ? ` · ${r.out} not in service` : '') + ` · ${speedText()}${r.produced}`;
  // Positions that cannot be read once running (specs/screens/map-viewer.md#loading-and-failures).
  if (window.__viewer.reconnecting) {
    const w = document.createElement('span');
    w.className = 'reconnecting';
    w.innerHTML = ' · <span class="spinner small" aria-hidden="true"></span>Reconnecting';
    s.appendChild(w);
  }
  // A disruption feed that could not be read (specs/screens/map-viewer.md#reading-the-feeds).
  const D = window.__viewer.state && window.__viewer.state.disruptions;
  const warn = [];
  if (D && D.trouble['trip-updates']) warn.push('Trip updates not read: delays and detours may be out of date');
  if (D && D.trouble.alerts) warn.push('Alerts not read');
  const off = window.__viewer.state && window.__viewer.state.fleet ? window.__viewer.state.fleet.offPathCount() : 0;
  if (off) warn.push(`${off} vehicle${off === 1 ? '' : 's'} drawn where reported: ${off === 1 ? 'its path is' : 'their paths are'} not known`);
  if (warn.length) {
    const w = document.createElement('span');
    w.className = 'warn';
    w.textContent = ` · ${warn.join(' · ')}`;
    s.appendChild(w);
  }
}

// Read the feed at a fixed moment and show it, sliding every vehicle there. One request per call; a newer
// call cancels this one, and an answer that arrives after a newer call is ignored.
async function showMoment(state, t) {
  writeAddress();
  if (T.abort) T.abort.abort();
  const ctl = new AbortController(), seq = ++T.seq;
  T.abort = ctl;
  T.pending = true;
  try {
    // The moment's trip updates (for detours and delays) and, when the last read does not cover it, its alerts,
    // so the vehicles, detours and alerts of one moment show together.
    const q = feedQuery({ at: t });
    const tu = readDisruption(state, 'trip-updates', q, ctl.signal);
    const al = state.disruptions.alertsCover(t) ? null : readDisruption(state, 'alerts', q, ctl.signal);
    tu.catch(() => {});
    if (al) al.catch(() => {});
    const feed = await readFeed(q, ctl.signal);
    await tu;
    if (al) await al;
    if (seq !== T.seq || T.playing) return;
    state.fleet.place(feed, performance.now(), SLIDE_MS);
    report(state, feed);
    refreshDisruptions(state);
  } catch (e) {
    if (seq !== T.seq || T.playing || e.name === 'AbortError') return;
    // The service refused the moment: stay on the moment shown.
    T.moment = Math.floor(state.fleet.drawnTime(performance.now()) / STEP_S) * STEP_S;
    writeAddress();
    fail(String(e.message || e));
  } finally {
    if (seq === T.seq) { T.pending = false; T.abort = null; }
    renderTime(state);
  }
}

function pause(state) {
  if (!T.playing || !state.fleet || state.fleet.tCur === null) return;
  T.playing = false;
  T.gen++;
  const d = state.fleet.freeze(performance.now());
  const range = state.schedule.range;
  T.moment = Math.min(range[1], Math.max(range[0], Math.floor(d / STEP_S) * STEP_S));
  renderTime(state);
  showMoment(state, T.moment);
}

function resume(state) {
  if (T.playing || T.moment === null || !state.fleet) return;
  // Let a step's slide finish, so nothing jumps.
  const left = state.fleet.tweenLeft(performance.now());
  clearTimeout(T.resumeTimer);
  if (left > 0) { T.resumeTimer = setTimeout(() => resume(state), left + 1); return; }
  if (T.abort) T.abort.abort();
  T.seq++;
  T.pending = false;
  T.playing = true;
  T.anchor = { at: T.moment, speed: T.speed, from: new Date() };
  state.fleet.play(T.speed, performance.now());
  writeAddress();
  renderTime(state);
  startPolling(state);
}

function toggle(state) {
  if (!momentShown(state)) {
    // Loading: keep the press and apply it once the first moment is shown. A press is never lost.
    const want = !wantPlaying();
    T.want = want === T.playing ? null : want;
    renderTime(state);
    return;
  }
  if (T.playing) pause(state); else resume(state);
}

// A press of Pause or Resume kept while loading, applied once the first moment is shown.
function applyWanted(state) {
  if (T.want === null || !momentShown(state)) return;
  const want = T.want;
  T.want = null;
  if (want !== T.playing) toggle(state);
}

function step(state, dir) {
  if (!state.fleet || state.fleet.tCur === null) return;
  clearTimeout(T.resumeTimer);
  if (T.playing) pause(state);
  if (T.moment === null) return;
  const to = T.moment + dir * stepS(T.speed);
  const range = state.schedule.range;
  if (to < range[0] || to > range[1]) return;
  T.moment = to;
  renderTime(state);
  showMoment(state, to);
}

function hold(state, dir) {
  release();
  step(state, dir);
  T.hold = setTimeout(() => { T.hold = setInterval(() => step(state, dir), REPEAT_MS); }, HOLD_MS);
}

function release() {
  clearTimeout(T.hold);
  clearInterval(T.hold);
  T.hold = null;
}

async function copyLink() {
  const url = momentLink();
  if (!url) return;
  if (window.isSecureContext && navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(url);
      flash('Link copied');
      return;
    } catch (e) { /* refused: fall back to a field */ }
  }
  const field = $('link-field');
  $('link-box').hidden = false;
  field.value = url;
  field.focus();
  field.select();
  let copied = false;
  try { copied = document.execCommand('copy'); } catch (e) { copied = false; }
  flash(copied ? 'Link copied' : 'Copy the selected link');
}

function setupTimeControls(state) {
  $('play-pause').onclick = () => toggle(state);
  $('copy-link').onclick = () => copyLink();
  for (const [id, dir] of [['step-back', -1], ['step-forward', 1]]) {
    const b = $(id);
    let pressed = false;   // a pointer press already stepped; its click must not step again
    b.addEventListener('pointerdown', (e) => {
      if (b.disabled || e.button !== 0) return;
      pressed = true;
      hold(state, dir);
    });
    for (const ev of ['pointerup', 'pointerleave', 'pointercancel']) b.addEventListener(ev, release);
    b.addEventListener('contextmenu', (e) => e.preventDefault());
    b.addEventListener('click', () => {
      if (pressed) { pressed = false; return; }
      step(state, dir);
    });
  }
  // Keys: Space pauses and resumes; comma and full stop step; the arrows step only on the bar, since the map
  // pans with them. Never while typing in a form field, and Space keeps its meaning on other buttons.
  let held = null;
  addEventListener('keydown', (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const el = e.target instanceof Element ? e.target : null;
    const tag = el ? el.tagName : '';
    if (tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA' || (el && el.isContentEditable)) return;
    const onBar = Boolean(el && el.closest('#transport'));
    let dir = 0;
    if (e.key === ',') dir = -1;
    else if (e.key === '.') dir = 1;
    else if (onBar && e.key === 'ArrowLeft') dir = -1;
    else if (onBar && e.key === 'ArrowRight') dir = 1;
    if (dir) {
      e.preventDefault();
      if (e.repeat) return;   // the hold timer repeats, at its own pace
      held = e.key;
      hold(state, dir);
      return;
    }
    if (e.key === ' ' && !e.repeat && tag !== 'BUTTON' && tag !== 'A' && tag !== 'SUMMARY') {
      e.preventDefault();
      toggle(state);
    }
  });
  addEventListener('keyup', (e) => { if (e.key === held) { held = null; release(); } });
  addEventListener('blur', () => { held = null; release(); });
  renderTime(state);
}

function setupTimeForm(state) {
  const form = $('time-form'), toggle = $('time-toggle');
  toggle.onclick = () => {
    const open = form.hidden;
    form.hidden = !open;
    toggle.setAttribute('aria-expanded', String(open));
    if (open) {
      const t = state.fleet && state.fleet.drawnTime(performance.now());
      const d = new Date((t === null || t === undefined ? Date.now() / 1000 : t) * 1000).toISOString();
      $('time-date').value = d.slice(0, 10);
      $('time-time').value = d.slice(11, 16);
      const speed = T.playing ? T.speed : 0;
      $('time-speed').value = [...$('time-speed').options].some((o) => Number(o.value) === speed) ? String(speed) : '1';
    }
  };
  form.onsubmit = (e) => {
    e.preventDefault();
    const q = new URLSearchParams({ at: `${$('time-date').value}T${$('time-time').value}:00Z` });
    if ($('time-speed').value !== '0') q.set('speed', $('time-speed').value);
    for (const name of KEEP) if (QS.has(name)) q.set(name, QS.get(name));
    if (!DEADHEADS) q.set('deadheads', '0');
    location.assign(`${location.pathname}?${q}${location.hash}`);
  };
  // Now: the current moment at the form's speed, with no time parameters at the landing speed
  // (specs/screens/map-viewer.md#actions).
  $('time-now').onclick = () => {
    const q = new URLSearchParams();
    if (Number($('time-speed').value) !== LANDING_SPEED) q.set('speed', $('time-speed').value);
    for (const name of KEEP) if (QS.has(name)) q.set(name, QS.get(name));
    if (!DEADHEADS) q.set('deadheads', '0');
    location.assign(`${location.pathname}${q.toString() ? `?${q}` : ''}${location.hash}`);
  };
}

function setupLegend(schedule) {
  const toggle = $('legend-toggle'), legend = $('legend');
  const groups = { subway: [], rail: [], bus: [] };
  for (const r of schedule.routes.values()) (groups[r.mode] || groups.bus).push(r);
  const order = (a, b) => (Number(a.ref) - Number(b.ref)) || a.ref.localeCompare(b.ref);
  let html = '';
  for (const mode of ['subway', 'rail', 'bus']) {
    if (!groups[mode].length) continue;
    html += `<h2>${markerSvg(mode, mode === 'rail' ? '#2b2b2b' : '#666666')}${MODE_NAMES[mode]}</h2><ul>`;
    for (const r of groups[mode].sort(order)) {
      html += `<li><span class="swatch ${mode}" style="border-top-color:${esc(r.colour)}"></span><span class="ref">${esc(r.ref)}</span>${esc(r.name)}</li>`;
    }
    html += '</ul>';
  }
  html += '<div class="stops"><span class="dot"></span> station &nbsp; <span class="dot small"></span> bus stop (zoom in)</div>';
  // Vehicles not in service, ghosted, and the control that hides them (specs/behaviors/non-revenue.md#the-viewer).
  const ghosts = ['bus', 'subway', 'rail'].map((m) => markerSvg(m, `rgb(${GHOST[m].join(',')})`, GHOST_ALPHA / 255)).join('');
  html += `<label class="deadheads"><input type="checkbox" id="deadheads-toggle"${DEADHEADS ? ' checked' : ''}>`
    + `<span class="ghosts">${ghosts}</span>Deadheads</label>`
    + '<div class="stops hint">Vehicles not in service, going to or from a depot or laid over at a terminal, are drawn grey and faint.</div>';
  html += '<div class="stops">Subway lines are dashed: they run underground. Markers point the way each vehicle is going.</div>';
  legend.innerHTML = html;
  const wide = matchMedia('(min-width: 900px) and (min-height: 700px)').matches;
  legend.hidden = !wide;
  toggle.setAttribute('aria-expanded', String(wide));
  toggle.onclick = () => {
    legend.hidden = !legend.hidden;
    toggle.setAttribute('aria-expanded', String(!legend.hidden));
  };
}

// The Deadheads control: shows or hides vehicles not in service, kept in the address as `deadheads=0`, so a reload
// or a copied link keeps it. Hiding them takes them off the map at once; showing them reads the moment again
// while paused, and while playing the next update brings them.
function setupDeadheads(state) {
  const box = $('deadheads-toggle');
  state.fleet.showDeadheads = DEADHEADS;
  box.onchange = () => {
    DEADHEADS = box.checked;
    state.fleet.showDeadheads = DEADHEADS;
    const parts = location.search.slice(1).split('&').filter((x) => x && !x.startsWith('deadheads='));
    if (!DEADHEADS) parts.push('deadheads=0');
    history.replaceState(history.state, '', `${location.pathname}${parts.length ? `?${parts.join('&')}` : ''}${location.hash}`);
    if (!DEADHEADS) state.fleet.dropGhosts(performance.now());
    if (state.report) { state.report.out = state.fleet.notInService; setStatus(state.report); }
    if (state.renderCard) state.renderCard();
    if (!T.playing && T.moment !== null && state.fleet.tCur !== null) showMoment(state, T.moment);
  };
}

const STATUS_TEXT = { STOPPED_AT: 'Stopped at', IN_TRANSIT_TO: 'In transit to', INCOMING_AT: 'Arriving at' };

// A delay in plain words: `on time`, `40 s late`, `2 min late`, `1 min early`.
function delayText(s) {
  if (s === null || s === undefined || Number.isNaN(Number(s))) return '';
  const n = Math.round(Number(s)), a = Math.abs(n), word = n > 0 ? 'late' : 'early';
  if (n === 0) return 'on time';
  return a < 60 ? `${a} s ${word}` : `${Math.round(a / 60)} min ${word}`;
}

// What a route is called in a sentence: `Route 3`, `Headway Line`.
function routeWords(r) {
  return r.mode === 'bus' ? `Route ${r.ref}` : r.name;
}

// A vehicle not in service: its fleet number, its mode, `Not in service`, and what the feed gives for it, its speed
// and its id. Nothing about a trip, since it has none (specs/behaviors/non-revenue.md#the-viewer).
function ghostDetails(v) {
  const vp = v.vp, label = (vp.vehicle && vp.vehicle.label) || v.id;
  const speed = Number(vp.position.speed);
  const moving = vp.position.speed === undefined || !Number.isFinite(speed) ? ''
    : speed < 0.5 ? 'Standing' : `Moving at ${Math.round(speed * 3.6)} km/h`;
  return `<h2>${esc(label)}</h2>`
    + `<div>${esc(MODE_NAMES[v.mode] || 'Bus')} · <span class="ghost-line">Not in service</span></div>`
    + (moving ? `<div>${esc(moving)}</div>` : '')
    + `<div class="muted">vehicle ${esc(v.id)}</div>`;
}

function vehicleDetails(v, state) {
  if (v.ghost && !(v.next && v.next.trip)) return ghostDetails(v);
  if (v.ghost) v = { ...v, ...v.next, id: v.id };   // drawn on its way into service: the card is the feed's
  const vp = v.vp, r = v.route, schedule = state.schedule, D = state.disruptions;
  const stop = schedule.stops.get(vp.stopId);
  const stopName = stop ? stop.name : vp.stopId;
  const label = (vp.vehicle && vp.vehicle.label) || v.id;
  const key = `${vp.trip.tripId}@${vp.trip.startDate}`;
  const u = D.updates.get(key), detour = D.byTrip.get(key);
  const delay = u ? delayText(u.delay) : '';
  const lines = [];
  if (delay) lines.push(`<div class="delay${u.delay >= 60 ? ' late' : ''}">${esc(delay[0].toUpperCase() + delay.slice(1))}${u.modified ? ' on the detour timetable' : ''}</div>`);
  if (detour) lines.push(`<div class="disrupted">Detoured${detour.alert ? `: ${esc(detour.alert.header)}` : ''}</div>`);
  if (u && u.skipped && u.skipped.length && !detour) {
    const names = u.skipped.map((id) => { const m = D.marker(id); return m ? m.name : id; });
    lines.push(`<div class="disrupted">Skips ${esc([...new Set(names)].join(', '))}</div>`);
  }
  for (const a of D.inForce) {
    if (detour && a === detour.alert) continue;
    if ((r && a.routes.includes(r)) || a.trips.has(vp.trip.tripId)) lines.push(`<div class="alert-line">${esc(a.header)}</div>`);
  }
  return `<h2>${esc(label)}</h2>`
    + (r ? `<div><span class="badge" style="background:${esc(r.colour)}">${esc(r.ref)}</span>${esc(MODE_NAMES[r.mode])}, ${esc(r.name)}</div>` : '')
    + (v.trip.headsign ? `<div>To ${esc(v.trip.headsign)}</div>` : '')
    + (detour && u && u.next ? `<div>Next stop: ${esc(D.stopName(u.next))}</div>`
      : stopName ? `<div>${esc(STATUS_TEXT[vp.currentStatus] || 'Next')} ${esc(stopName)}</div>` : '')
    + lines.join('')
    + `<div class="muted">vehicle ${esc(v.id)}<br>trip ${esc(v.trip.id)}</div>`;
}

function stopDetails(props, state) {
  const schedule = state.schedule;
  const temp = state.disruptions.tempInForce.get(props.id);
  if (temp) {
    return `<h2>${esc(temp.stop.name)}</h2><div class="disrupted">Temporary stop while the detour is in force</div>`
      + `<div class="alert-line">${esc(temp.why)}</div><div class="muted">${esc(temp.stop.id)}</div>`;
  }
  const s = schedule.stops.get(props.id);
  const lines = s ? s.lines.map((l) => `<span class="badge" style="background:${esc(l.colour)}">${esc(l.ref)}</span>`).join('') : '';
  const closed = state.disruptions.notServed.get(props.id);
  return `<h2>${esc(props.name)}</h2>`
    + (lines ? `<div>${lines} ${esc(s.lines.map((l) => l.name).join(', '))}</div>` : '<div>Bus stop</div>')
    + (closed ? `<div class="disrupted">Not served now${closed.why.length ? `: ${esc(closed.why.join('; '))}` : ''}</div>` : '')
    + `<div class="muted">${esc(props.id)}</div>`;
}

// A stadium, from its name label: its name and seated capacity.
function stadiumDetails(props) {
  const seats = Number(props.capacity);
  return `<h2>${esc(props.name)}</h2>`
    + `<div>Stadium${seats > 0 ? `, ${esc(seats.toLocaleString('en-US'))} seats` : ''}</div>`
    + `<div class="muted">${esc(props.id)}</div>`;
}

// An airport, from its name label: its name, code, passengers and gates.
function airportDetails(props) {
  const n = (v) => esc(Number(v).toLocaleString('en-US'));
  const lines = [`<h2>${esc(props.name)}</h2>`, `<div>Airport${props.iata ? `, code ${esc(props.iata)}` : ''}</div>`];
  if (Number(props.year) > 0) lines.push(`<div>About ${n(props.year)} passengers a year${Number(props.day) > 0 ? `, ${n(props.day)} a day` : ''}</div>`);
  if (Number(props.gates) > 0) lines.push(`<div>${n(props.gates)} gates</div>`);
  return lines.join('') + `<div class="muted">${esc(props.id)}</div>`;
}

function setupDetails(state) {
  const box = $('details'), body = $('details-body');
  let pinned = null;   // { vehicle: id } or { html } while a card is pinned
  const show = (html) => { body.innerHTML = html; box.hidden = false; };
  const hide = () => { box.hidden = true; pinned = null; window.__viewer.card = null; };
  $('details-close').onclick = hide;
  const find = (point) => {
    const v = state.vehicles.pick(point);
    if (v) return { vehicle: v.id, html: vehicleDetails(v, state) };
    const box2 = [[point.x - 6, point.y - 6], [point.x + 6, point.y + 6]];
    const hits = state.map.queryRenderedFeatures(box2, { layers: ['temporary-stops', 'stations', 'bus-stops', 'not-served'] });
    if (hits.length) return { html: stopDetails(hits[0].properties, state) };
    const venue = state.map.queryRenderedFeatures(box2, { layers: ['label-stadium', 'label-airport'] });
    if (!venue.length) return null;
    return { html: venue[0].layer.id === 'label-airport' ? airportDetails(venue[0].properties) : stadiumDetails(venue[0].properties) };
  };
  state.map.on('click', (e) => {
    const hit = find(e.point);
    if (hit) { show(hit.html); pinned = hit; window.__viewer.card = hit.vehicle || null; } else hide();
  });
  state.map.on('mousemove', (e) => {
    if (pinned) return;
    const hit = find(e.point);
    state.map.getCanvas().style.cursor = hit ? 'pointer' : '';
    if (hit) show(hit.html); else box.hidden = true;
  });
  // A pinned vehicle card follows its vehicle: rewritten after each update and read, gone with the vehicle.
  state.renderCard = () => {
    if (!pinned || !pinned.vehicle) return;
    const v = state.fleet.byId.get(pinned.vehicle);
    if (v) show(vehicleDetails(v, state)); else hide();
  };
  state.showCard = (id) => {
    const v = state.fleet.byId.get(id);
    if (!v) return false;
    pinned = { vehicle: id };
    window.__viewer.card = id;
    show(vehicleDetails(v, state));
    return true;
  };
}

// ---------------------------------------------------------------------------------------------
// Disruptions on the map and in the panel (specs/screens/map-viewer.md#disruptions)

// Bring the map and the alerts list up to the drawn time. Called after every read and update, and every 200 ms
// of real time, never from the frame loop. Each is redrawn only when what it shows changed, so the list is not
// rebuilt under a pointer. With `card`, a pinned vehicle card is rewritten too.
function refreshDisruptions(state, card) {
  const D = state.disruptions, f = state.fleet;
  if (!D || !f || !state.vehicles) return;   // not before the map is drawn: main refreshes them then
  const d = f.drawnTime(performance.now());
  if (d === null) return;
  const changed = D.refresh(d);
  if (changed.map) drawDisruptions(state);
  if (changed.list) renderAlerts(state);
  if (card && state.renderCard) state.renderCard();
}

function drawDisruptions(state) {
  const D = state.disruptions, map = state.map;
  const sel = D.inForce.find((a) => a.id === D.selected) || null;
  const paths = [], closed = [];
  for (const x of D.detours) {
    if (!x.inForce || !x.split) continue;
    const hl = Boolean(sel && x.alert === sel);
    const props = { id: x.id, colour: x.route ? x.route.colour : '#666666', hl };
    paths.push({ type: 'Feature', properties: props, geometry: { type: 'LineString', coordinates: x.split.path } });
    closed.push({ type: 'Feature', properties: props, geometry: { type: 'LineString', coordinates: x.split.closed } });
  }
  const point = (st, props) => ({ type: 'Feature', properties: props, geometry: { type: 'Point', coordinates: [st.lon, st.lat] } });
  const notServed = [...D.notServed.values()].map((n) => point(n.stop, { id: n.stop.id, name: n.stop.name }));
  const hlStops = [];
  if (sel) for (const id of new Set(sel.stops.map((x) => D.marker(x)).filter(Boolean))) hlStops.push(point(id, { id: id.id }));
  map.getSource('detourPaths').setData({ type: 'FeatureCollection', features: paths });
  map.getSource('detourClosed').setData({ type: 'FeatureCollection', features: closed });
  map.getSource('notServed').setData({ type: 'FeatureCollection', features: notServed });
  map.getSource('highlightStops').setData({ type: 'FeatureCollection', features: hlStops });
  const temps = [...D.tempInForce.values()].map((t) => point(t.stop, { id: t.stop.id, name: t.stop.name, temporary: true }));
  map.getSource('temporaryStops').setData({ type: 'FeatureCollection', features: temps });
  map.setFilter('route-highlight-halo', ['in', ['get', 'id'], ['literal', sel ? sel.routes.map((r) => r.id) : []]]);
  window.__viewer.drawn = { detours: paths.map((x) => x.properties.id), closed: closed.length,
    notServed: notServed.map((x) => x.properties.id), temporary: temps.map((x) => x.properties.id), highlight: sel ? sel.id : null,
    highlightDetours: paths.filter((x) => x.properties.hl).map((x) => x.properties.id), highlightStops: hlStops.map((x) => x.properties.id) };
}

// The active period that holds the drawn time, in the clock's form.
function periodText(p) {
  const part = (t) => {
    const d = new Date(t * 1000), iso = d.toISOString();
    return { day: `${WEEKDAYS[d.getUTCDay()]} ${iso.slice(0, 10)}`, time: iso.slice(11, 16) };
  };
  const open0 = !Number.isFinite(p[0]), open1 = !Number.isFinite(p[1]);
  if (open0 && open1) return 'Until further notice';
  const a = open0 ? null : part(p[0]), b = open1 ? null : part(p[1]);
  if (open1) return `From ${a.day} ${a.time} UTC, no end set`;
  if (open0) return `Until ${b.day} ${b.time} UTC`;
  return a.day === b.day ? `${a.day} ${a.time} to ${b.time} UTC` : `${a.day} ${a.time} to ${b.day} ${b.time} UTC`;
}

function cancelText(state, routeId) {
  const r = state.schedule.routes.get(routeId);
  const [now, soon] = state.disruptions.counts.get(routeId) || [0, 0];
  const name = r ? routeWords(r) : routeId;
  const trips = (n) => `${n} trip${n === 1 ? '' : 's'}`;
  const parts = [now ? `${trips(now)} cancelled now` : 'no trip cancelled now'];
  if (soon) parts.push(`${soon} more in the next hour`);
  return `${name}: ${parts.join(', ')}`;
}

function chip(r) {
  return `<span class="badge" style="background:${esc(r.colour)}">${esc(r.ref)}</span>`;
}

function renderAlerts(state) {
  const D = state.disruptions;
  const entries = D.entries();
  const n = entries.length;
  const count = $('alerts-count'), toggle = $('alerts-toggle');
  if (count.textContent !== String(n)) count.textContent = String(n);
  count.classList.toggle('zero', n === 0);
  toggle.setAttribute('aria-label', n ? `Alerts, ${n} in force` : 'Alerts, none in force');
  window.__viewer.alerts = { count: n, ids: entries.map((e) => (e.alert ? e.alert.id : 'cancelled-trips')),
    cancelled: Object.fromEntries([...D.counts].map(([r, c]) => [r, c.slice()])) };
  const list = $('alerts');
  const focused = document.activeElement && list.contains(document.activeElement) ? document.activeElement.dataset.alert : null;
  let html = '';
  for (const { alert: a, cancels } of entries) {
    if (a) {
      const pressed = D.selected === a.id;
      html += `<li class="alert" data-id="${esc(a.id)}"><div class="alert-head">${a.routes.map(chip).join('')}<strong>${esc(a.header)}</strong></div>`
        + `<div class="alert-meta">${esc(EFFECT_TEXT[a.effect] || a.effect)} · ${esc(CAUSE_TEXT[a.cause] || a.cause)}</div>`
        + `<div class="alert-when">${esc(periodText(a.window))}</div>`
        + (a.description ? `<p class="alert-desc">${esc(a.description)}</p>` : '')
        + cancels.map((r) => `<div class="alert-cancel">${esc(cancelText(state, r))}</div>`).join('')
        + D.detours.filter((x) => x.alert === a && x.inForce).flatMap((x) => x.temporary)
          .map((t) => `<div class="alert-temp"><span class="temp-mark" aria-hidden="true">T</span>${esc(t.name)}</div>`).join('')
        + `<button type="button" class="show-on-map" data-alert="${esc(a.id)}" aria-pressed="${pressed}">Show on map</button></li>`;
    } else {
      html += `<li class="alert" data-id="cancelled-trips"><div class="alert-head"><strong>Cancelled trips</strong></div>`
        + cancels.map((r) => `<div class="alert-cancel">${esc(cancelText(state, r))}</div>`).join('') + '</li>';
    }
  }
  list.innerHTML = n ? `<ul>${html}</ul>` : '<p class="alert-none">No alerts in force at this time.</p>';
  if (focused) {
    const again = list.querySelector(`[data-alert="${CSS.escape(focused)}"]`);
    if (again) again.focus();
  }
}

// Show an alert on the map, or take it away: highlight what it informs and fit the camera to it.
function showAlert(state, id) {
  const D = state.disruptions;
  D.selected = D.selected === id ? null : id;
  refreshDisruptions(state, true);
  const a = D.inForce.find((x) => x.id === D.selected);
  if (!a) return;
  let w = Infinity, s = Infinity, e = -Infinity, n = -Infinity;
  const add = ([lon, lat]) => { w = Math.min(w, lon); e = Math.max(e, lon); s = Math.min(s, lat); n = Math.max(n, lat); };
  const walk = (c) => (typeof c[0] === 'number' ? add(c) : c.forEach(walk));
  for (const r of a.routes) { const f = state.alignments.get(r.id); if (f) walk(f.geometry.coordinates); }
  for (const id2 of a.stops) { const m = D.marker(id2); if (m) add([m.lon, m.lat]); }
  for (const x of D.detours) if (x.alert === a && x.split) walk(x.split.path);
  for (const x of D.detours) if (x.alert === a) for (const t of x.temporary) add([t.lon, t.lat]);
  if (!Number.isFinite(w)) return;
  const panel = $('panel').getBoundingClientRect();
  const wide = innerWidth >= 900;
  const padding = wide ? { top: 40, bottom: 60, left: Math.min(panel.right + 20, innerWidth / 2), right: 60 }
    : { top: Math.min(panel.bottom + 10, innerHeight / 2), bottom: 70, left: 20, right: 20 };
  state.map.fitBounds([[w, s], [e, n]], { padding, bearing: state.map.getBearing(), pitch: state.map.getPitch(), maxZoom: 16,
    duration: matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 600 });
}

function setupAlerts(state) {
  const toggle = $('alerts-toggle'), list = $('alerts');
  toggle.onclick = () => {
    list.hidden = !list.hidden;
    toggle.setAttribute('aria-expanded', String(!list.hidden));
  };
  list.addEventListener('click', (e) => {
    const b = e.target instanceof Element ? e.target.closest('.show-on-map') : null;
    if (b) showAlert(state, b.dataset.alert);
  });
  renderAlerts(state);
  setInterval(() => refreshDisruptions(state), 200);
}

// ---------------------------------------------------------------------------------------------
// The feeds list (specs/screens/map-viewer.md#feeds): the links to the data the map is drawn from. It reads; it
// changes nothing, and opening it starts no work on the map.

const FEED_GROUPS = [
  { name: 'Realtime', line: 'GTFS Realtime · new every 5 s', feeds: [
    { name: 'Vehicle positions', what: 'Where each vehicle is and which trip it runs.', path: '/gtfs-rt/vehicle-positions', realtime: true },
    { name: 'Trip updates', what: 'Predicted arrivals, delays, cancellations and detours.', path: '/gtfs-rt/trip-updates', realtime: true },
    { name: 'Alerts', what: 'Service alerts in force.', path: '/gtfs-rt/alerts', realtime: true },
  ] },
  { name: 'Schedule', line: 'Zip files · change with each build', feeds: [
    { name: 'GTFS Schedule', what: 'Stops, routes, trips and timetables.', path: '/gtfs/schedule.zip' },
    { name: 'TODS operations', what: 'Deadheads, depots, runs, the fleet and a week of vehicle assignments.', path: '/gtfs/tods.zip', dated: true },
  ] },
  { name: 'Map files', line: 'GeoJSON', feeds: [
    { name: 'Base map', what: 'Land, water, districts, roads and places.', path: '/world/map.geojson' },
    { name: 'Line alignments', what: 'The path of each line and route.', path: '/world/alignments.geojson' },
    { name: 'Street model', what: 'Every street segment and intersection, with ids.', path: '/world/streets.geojson' },
  ] },
];
const FEED_LIST = FEED_GROUPS.flatMap((g) => g.feeds);
const FEEDS = { open: false, now: false, timer: null, sized: false, state: null };

// The moment a "this time" link names, Unix seconds on the feed's step: the paused moment; playing, the drawn time
// rounded down to the step; before the first moment is shown, the page's own `at`; else null, no time.
function feedsMoment(state) {
  if (!T.playing && T.moment !== null) return T.moment;
  const t = T.playing && state && state.fleet ? state.fleet.drawnTime(performance.now()) : null;
  if (t !== null && Number.isFinite(t)) return Math.floor(t / STEP_S) * STEP_S;
  if (!QS.has('at')) return null;
  const at = QS.get('at');
  const s = /^\d+$/.test(at) ? Number(at) : Date.parse(at) / 1000;
  return Number.isFinite(s) ? Math.floor(s / STEP_S) * STEP_S : null;
}

// The page's own profile and seed, only as its query names them; under the prefix the profile is in the path.
function namedQuery() {
  return KEEP.filter((name) => QS.has(name)).map((name) => `${name}=${encodeURIComponent(QS.get(name))}`);
}

// The moment the list's links name: none under "now", else the moment on the clock. Taken once for the whole list
// each time it is written, so a row's path, its Copy link and its JSON link, and every row, name the same moment.
function linksMoment(state) {
  return FEEDS.now ? null : feedsMoment(state);
}

// A feed's link at moment `t` (from linksMoment), without the host: the page's prefix, the path, and the query the
// rules give it. Never `speed`, `from`, `non_revenue` or any other parameter of the page.
function feedPath(f, t, json = false) {
  const q = [];
  if (f.realtime) {
    if (t !== null) q.push(`at=${isoSecond(t)}`);
    q.push(...namedQuery());
    if (json) q.push('format=json');
  } else if (f.dated && t !== null) {
    q.push(`date=${isoSecond(t).slice(0, 10)}`);
  }
  return `${PREFIX}${f.path}${q.length ? `?${q.join('&')}` : ''}`;
}

function versionPath() {
  const q = namedQuery();
  return `${PREFIX}/version${q.length ? `?${q.join('&')}` : ''}`;
}

function buildFeeds() {
  const source = document.querySelector('#note a');
  const docs = `${source ? source.href.replace(/\/$/, '') : 'https://github.com/JarvusInnovations/null-island'}/blob/main/specs/api/endpoints.md`;
  let html = '<div class="feeds-mode" role="radiogroup" aria-label="Realtime links">Realtime links:'
    + '<label><input type="radio" name="feeds-mode" value="moment" checked> this time</label>'
    + '<label><input type="radio" name="feeds-mode" value="now"> now</label></div>';
  for (const g of FEED_GROUPS) {
    html += `<h2>${esc(g.name)}<span class="kind">${esc(g.line)}</span></h2><ul>`;
    for (const f of g.feeds) {
      const i = FEED_LIST.indexOf(f);
      const open = f.realtime
        ? `<a class="feed-open" target="_blank" rel="noopener" aria-label="${esc(f.name)} as JSON">JSON</a>`
        : `<a class="feed-open" download aria-label="Get ${esc(f.name)}">Get</a>`;
      html += `<li data-feed="${i}"><div class="feed-head"><span class="feed-name">${esc(f.name)}`
        + `${f.realtime ? '' : ' <span class="feed-size"></span>'}</span>`
        + `<button type="button" class="feed-copy" aria-label="Copy the ${esc(f.name)} link">Copy</button>${open}</div>`
        + `<div class="feed-what">${esc(f.what)}</div><code class="feed-path"></code></li>`;
    }
    html += '</ul>';
  }
  html += '<p class="feeds-foot">Other profiles are under <code>/p/&lt;profile&gt;/</code>: <code>/p/baseline/</code> runs exactly on'
    + ' schedule. <a class="feeds-version" target="_blank" rel="noopener"><code>/version</code></a> describes the running build.'
    + ` Every endpoint and parameter: <a href="${esc(docs)}" target="_blank" rel="noopener">the endpoints documentation</a>.</p>`
    + '<p id="feeds-said" class="sr-only" role="status" aria-live="polite"></p>';
  $('feeds').innerHTML = html;
}

// Rewrite the links shown where they changed: a step, the clock running on, or the mode. One moment for them all.
function refreshFeeds(state) {
  const list = $('feeds'), t = linksMoment(state);
  for (const li of list.querySelectorAll('li[data-feed]')) {
    const f = FEED_LIST[Number(li.dataset.feed)];
    const path = feedPath(f, t);
    if (li.dataset.path === path) continue;
    li.dataset.path = path;
    li.querySelector('.feed-path').textContent = path;
    li.querySelector('.feed-open').href = f.realtime ? feedPath(f, t, true) : path;
  }
  const v = list.querySelector('.feeds-version');
  if (v && v.getAttribute('href') !== versionPath()) v.href = versionPath();
}

// Each file's size, from one HEAD each, once for the life of the page. Nothing in the page holds a byte count.
function readFeedSizes(state) {
  if (FEEDS.sized) return;
  FEEDS.sized = true;
  const t = linksMoment(state);
  for (const li of $('feeds').querySelectorAll('li[data-feed]')) {
    const f = FEED_LIST[Number(li.dataset.feed)];
    if (f.realtime) continue;
    const init = { method: 'HEAD' };
    if (typeof AbortSignal !== 'undefined' && AbortSignal.timeout) init.signal = AbortSignal.timeout(LIMITS.stall);
    fetch(feedPath(f, t), init).then((r) => {
      const n = Number(r.headers.get('Content-Length'));
      if (!r.ok || !(n > 0)) return;
      const size = n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1000))} kB`;
      const gz = /\bgzip\b/.test(r.headers.get('Content-Encoding') || '');
      li.querySelector('.feed-size').textContent = gz ? `${size} gzipped` : size;
    }).catch(() => { /* no size */ });
  }
}

function setFeedsOpen(state, open) {
  const list = $('feeds');
  FEEDS.open = open;
  list.hidden = !open;
  $('feeds-toggle').setAttribute('aria-expanded', String(open));
  clearInterval(FEEDS.timer);
  FEEDS.timer = null;
  if (!open) return;
  // One list open at a time: the time form, the legend and the alerts list close.
  for (const [button, box] of [['time-toggle', 'time-form'], ['legend-toggle', 'legend'], ['alerts-toggle', 'alerts']]) {
    $(box).hidden = true;
    $(button).setAttribute('aria-expanded', 'false');
  }
  if (!list.firstChild) buildFeeds();
  refreshFeeds(state);
  readFeedSizes(state);
  // The links follow the clock, checked once a second outside the frame, only while the list is open.
  FEEDS.timer = setInterval(() => refreshFeeds(state), 1000);
}

// Copy and JSON take the moment at the press: the list is rewritten at it first, so what is copied or opened is
// the link the row then shows.
async function copyFeed(state, li, button) {
  const f = FEED_LIST[Number(li.dataset.feed)];
  refreshFeeds(state);
  const url = `${location.origin}${li.dataset.path}`;
  let copied = false;
  if (window.isSecureContext && navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(url);
      copied = true;
    } catch (e) { /* refused: select the link instead */ }
  }
  if (!copied) {
    // The link shown becomes the full link, selected, and the browser's copy command is tried.
    const code = li.querySelector('.feed-path');
    code.textContent = url;
    const range = document.createRange();
    range.selectNodeContents(code);
    const sel = getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    try { copied = document.execCommand('copy'); } catch (e) { copied = false; }
  }
  button.textContent = copied ? 'Copied' : 'Selected';
  clearTimeout(button.copyTimer);
  button.copyTimer = setTimeout(() => { button.textContent = 'Copy'; }, 2000);
  const said = $('feeds-said');
  said.textContent = '';
  setTimeout(() => { said.textContent = copied ? `${f.name} link copied` : `${f.name} link selected: copy it`; }, 50);
}

function setupFeeds(state) {
  FEEDS.state = state;
  const toggle = $('feeds-toggle'), list = $('feeds');
  toggle.onclick = () => setFeedsOpen(state, list.hidden);
  // Opening the time form, the legend or the alerts list closes the feeds list. Their own handlers run first.
  document.querySelector('#panel > .buttons').addEventListener('click', (e) => {
    const b = e.target instanceof Element ? e.target.closest('button') : null;
    if (b && b !== toggle && FEEDS.open && b.getAttribute('aria-expanded') === 'true') setFeedsOpen(state, false);
  });
  list.addEventListener('change', (e) => {
    if (e.target.name !== 'feeds-mode') return;
    FEEDS.now = e.target.value === 'now';
    refreshFeeds(state);
  });
  list.addEventListener('click', (e) => {
    const el = e.target instanceof Element ? e.target : null;
    const li = el && el.closest('li[data-feed]');
    if (!li) return;
    const copy = el.closest('.feed-copy');
    if (copy) { copyFeed(state, li, copy); return; }
    freshOpenLink(state, el);
  });
  // JSON takes the moment at the press, also from a middle click or the context menu.
  for (const ev of ['auxclick', 'contextmenu', 'focusin']) list.addEventListener(ev, (e) => freshOpenLink(state, e.target));
  window.__viewer.feeds = {
    get open() { return FEEDS.open; },
    get now() { return FEEDS.now; },
    path: (name, json = false) => feedPath(FEED_LIST.find((f) => f.name === name), linksMoment(state), json),
    version: versionPath,
  };
}

function freshOpenLink(state, target) {
  const a = target instanceof Element ? target.closest('.feed-open') : null;
  if (a && a.closest('li[data-feed]')) refreshFeeds(state);
}

// ---------------------------------------------------------------------------------------------
// The page

function defaultCamera(map) {
  // The whole island, tilted. On a wide screen the panel sits on the left, so leave room for it.
  const wide = innerWidth >= 900;
  map.fitBounds([[-0.053, -0.05], [0.055, 0.052]], { padding: { top: wide ? 40 : 150, bottom: 40, left: wide ? 300 : 12, right: wide ? 60 : 12 }, animate: false });
  // Tilting shrinks the far half and grows the near one; a tall screen has room to come closer.
  map.jumpTo({ pitch: PITCH, bearing: 0, zoom: map.getZoom() + (innerWidth > innerHeight ? 0.15 : 0.3) });
}

// What the status line and the headless check read after an update or a fixed moment is shown.
function report(state, feed) {
  state.feedCount = (feed.entity || []).length;
  window.__viewer.updates = state.fleet.updates;
  window.__viewer.feedCount = state.feedCount;
  window.__viewer.tCur = state.fleet.tCur;
  const p = feed.producedBy;
  window.__viewer.producedBy = p;
  $('status').classList.remove('error');
  // Vehicles in service are counted apart from those drawn ghosted, which are not in service.
  state.report = { n: state.fleet.inService, out: state.fleet.notInService, produced: p.profile ? ` · profile ${p.profile}, seed ${p.seed}` : '' };
  setStatus(state.report);
  if (state.fleet.skipped) fail(`${state.fleet.skipped} vehicles name a trip the schedule does not have`);
  if (state.renderCard) state.renderCard();
}

// Read one of the disruption feeds and keep what it says. A failure keeps what was last read and says so in
// the status line; it never touches the vehicles (specs/screens/map-viewer.md#reading-the-feeds).
async function readDisruption(state, kind, query, signal) {
  const D = state.disruptions;
  const seq = ++D.seq[kind];
  try {
    const feed = await readFeed(query, signal, kind);
    if (seq < D.applied(kind)) return;
    D.applied(kind, seq);
    if (kind === 'alerts') D.takeAlerts(feed); else D.takeTripUpdates(feed);
    D.trouble[kind] = false;
  } catch (e) {
    if (e.name === 'AbortError') throw e;
    if (seq < D.applied(kind)) return;
    D.trouble[kind] = true;
  }
  if (state.report) setStatus(state.report);
  refreshDisruptions(state, true);
}

async function poll(state, gen) {
  const D = state.disruptions, f = state.fleet;
  const q = feedQuery(T.anchor);
  // The moment this poll will show, about one update interval past the newest.
  const est = f.tCur === null ? null : f.tCur + intervalS(T.playing ? T.speed : 0);
  const first = f.tCur === null;
  const now = performance.now();
  const wantTu = first || D.tuAt === null || D.trouble['trip-updates'] || est < D.tuAt || Boolean(window.__viewer.card)
    || (est - D.tuAt >= TU_EVERY_S && now - (D.tuSent || 0) >= TU_EVERY_MS);
  if (wantTu) D.tuSent = now;
  const wantAlerts = first || D.trouble.alerts || !D.alertsCover(est);
  // One controller for the poll's reads, so hiding the page or restarting the cadence gives them up.
  const ctl = new AbortController();
  state.pollAbort = ctl;
  const tu = wantTu ? readDisruption(state, 'trip-updates', q, ctl.signal).catch(() => {}) : null;
  const al = wantAlerts ? readDisruption(state, 'alerts', q, ctl.signal).catch(() => {}) : null;
  try {
    const positions = readFeed(q, ctl.signal);
    positions.catch(() => {});   // awaited below; a failure is reported there
    // The first poll draws once its trip updates and alerts are read or failed, so a detoured bus is on its
    // detour from the first frame. After that the positions never wait for them. Each read gives up when it
    // stalls, so this wait has an end.
    if (first) await Promise.all([tu, al]);
    const feed = await positions;
    if (gen !== T.gen) return;
    state.fleet.ingest(feed, performance.now());
    if (!T.playing && T.moment === null) T.moment = state.fleet.tCur;   // loaded on a fixed moment
    if (state.firstT === null) state.firstT = state.fleet.tCur;
    pollOk(state);
    report(state, feed);
    renderTime(state);
    refreshDisruptions(state);
    applyWanted(state);
    // While the map is still being drawn the line keeps saying so.
    if (!window.__viewer.running && T.playing && state.vehicles) showLoading('Starting the clock');
  } catch (e) {
    if (gen !== T.gen || ctl.signal.aborted) return;
    pollFailed(state, e);
  } finally {
    if (state.pollAbort === ctl) state.pollAbort = null;
  }
}

// A positions read that worked: clears Reconnecting and a failure the polling itself showed.
function pollOk(state) {
  if (state.pollProblem) { state.pollProblem = false; showProblem(null); }
  if (window.__viewer.reconnecting) {
    window.__viewer.reconnecting = false;
    if (state.report) setStatus(state.report);
  }
}

// A positions read that failed, was refused or stalled (specs/screens/map-viewer.md#loading-and-failures).
// Before the clock has run it is a failure with Retry; after, Reconnecting, unless the service refused it.
function pollFailed(state, e) {
  if (!window.__viewer.running) {
    state.pollProblem = true;
    const why = e instanceof LoadError ? e.reason : String(e.message || e);
    showProblem(`Could not read the first vehicle positions: ${why}.`, () => { state.pollProblem = false; pollNow(state); });
    return;
  }
  if (e instanceof LoadError && e.status >= 400 && e.status < 500) {
    fail(String(e.message || e));
    return;
  }
  window.__viewer.reconnecting = true;
  if (state.report) setStatus(state.report);
}

// Read at once: restart the cadence while playing, else read the moment once.
function pollNow(state) {
  if (!state.polling) return;
  startPolling(state);
}

function startPolling(state) {
  const gen = ++T.gen;
  state.polling = true;
  if (state.pollAbort) state.pollAbort.abort();
  if (!T.playing) { poll(state, gen); return; }
  // Polls on a fixed cadence from the start. After a slow response it skips the polls it missed and waits
  // for the next one on the cadence, rather than sending them back to back. Stops when paused.
  const ms = pollMs(T.speed);
  const start = performance.now();
  let k = 0;
  const next = async () => {
    if (gen !== T.gen) return;
    await poll(state, gen);
    if (gen !== T.gen) return;
    k = Math.max(k + 1, Math.ceil((performance.now() - start) / ms));
    setTimeout(next, Math.max(0, start + k * ms - performance.now()));
  };
  next();
}

// The loading line goes once the clock runs, or a paused moment is shown, and does not come back.
function checkRunning(state, t) {
  if (window.__viewer.running || window.__viewer.problem) return;
  const running = T.playing ? (t !== null && state.firstT !== null && t > state.firstT)
    : (T.moment !== null && !T.pending && state.fleet.tCur !== null);
  if (!running || T.want !== null) return;
  window.__viewer.running = true;
  showLoading(null);
  if (LANDING && T.playing && T.speed === 60) showLandingNote();
}

// Island time to the minute on a 12-hour clock, by hand from the UTC hour and minute, never the visitor's locale:
// 00:05 is `12:05 am`, 09:50 `9:50 am`, 12:05 `12:05 pm`, 21:50 `9:50 pm` (specs/screens/map-viewer.md#the-landing-note).
function twelveHour(t) {
  const d = new Date(Math.floor(t) * 1000), h = d.getUTCHours();
  return `${h % 12 || 12}:${String(d.getUTCMinutes()).padStart(2, '0')} ${h < 12 ? 'am' : 'pm'}`;
}

// The landing note (specs/screens/map-viewer.md#the-landing-note): the moment a landing at 60 times started from, its
// `from`, however far the clock has run before the note shows, and a way to the real time. Shown once, never focused,
// closed by its buttons, Escape, or its time, which does not run while the pointer is over it or the focus is inside
// it. One timer, four ticks a second while it shows; nothing in the frame.
function showLandingNote() {
  const note = $('landing-note');
  $('landing-text').textContent = `Starting from ${twelveHour(LOADED_AT.getTime() / 1000)} island time @ ${T.speed}x`;
  let left = LIMITS.note, last = performance.now(), timer = null;
  const close = () => {
    clearInterval(timer);
    removeEventListener('keydown', onKey);
    if (note.hidden || note.classList.contains('closing')) return;
    note.classList.add('closing');
    const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
    setTimeout(() => { note.hidden = true; note.classList.remove('closing'); }, reduce ? 0 : 400);
  };
  // Read from the page itself, not from events, so a held note never misses a pointer or focus that came first.
  const tick = () => {
    const now = performance.now();
    if (!note.matches(':hover') && !note.contains(document.activeElement)) left -= now - last;
    last = now;
    if (left <= 0) close();
  };
  const onKey = (e) => { if (e.key === 'Escape') close(); };
  $('landing-close').onclick = close;
  $('landing-real').onclick = () => {
    close();
    const q = new URLSearchParams({ speed: '1' });
    for (const name of KEEP) if (QS.has(name)) q.set(name, QS.get(name));
    if (!DEADHEADS) q.set('deadheads', '0');
    location.assign(`${location.pathname}?${q}${location.hash}`);
  };
  addEventListener('keydown', onKey);
  note.hidden = false;
  timer = setInterval(tick, 250);
}

// Hidden: stop polling and give up the read in flight. Shown again, back from the back-forward cache or back
// online: read at once, and try again a step that failed (specs/screens/map-viewer.md#loading-and-failures).
function setupForeground(state) {
  const back = () => {
    if (document.hidden) return;
    if (retryWith) { retryNow(); return; }
    if (state.suspended || window.__viewer.reconnecting) {
      state.suspended = false;
      if (state.polling && T.playing) startPolling(state);
    }
  };
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) { back(); return; }
    if (state.polling && T.playing) {
      state.suspended = true;
      T.gen++;
      if (state.pollAbort) state.pollAbort.abort();
    }
  });
  addEventListener('pageshow', (e) => { if (e.persisted) back(); });
  addEventListener('online', back);
}

function loop(state) {
  let last = performance.now(), clockShown = '';
  const frame = (now) => {
    state.vehicles.frame(now);
    const t = state.fleet.drawnTime(now);
    if (t !== null) {
      const text = clockText(t);
      if (text !== clockShown) { $('clock').textContent = text; clockShown = text; }
    }
    checkRunning(state, t);
    const ms = window.__viewer.frameMs;
    ms.push(now - last);
    if (ms.length > 600) ms.shift();
    last = now;
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
}

// The base map, the buildings, the schedule and the feed format, read together. The loading line names those
// still on their way. A failure names every file that failed, and Retry reads only those again.
async function loadFiles() {
  const files = [
    { name: 'the base map', run: () => Promise.all([getOk('/world/map.geojson', 'json'), getOk('/world/alignments.geojson', 'json')]) },
    { name: 'the buildings', run: () => getOk(ASSETS.buildings, 'json') },
    { name: 'the schedule', run: () => getOk(ASSETS.schedule) },
    { name: 'the feed format', run: () => loadDecoder() },
  ];
  const got = new Map();
  for (;;) {
    const failed = [];
    let why = null;
    const say = () => {
      const left = files.filter((f) => !got.has(f.name) && !failed.includes(f));
      if (left.length) showLoading(`Loading ${listText(left.map((f) => f.name))}`);
    };
    say();
    await Promise.all(files.filter((f) => !got.has(f.name)).map((f) => f.run().then(
      (value) => { got.set(f.name, value); say(); },
      (e) => { failed.push(f); why = why || e; say(); })));
    if (!failed.length) return files.map((f) => got.get(f.name));
    const reason = why instanceof LoadError ? why.reason : 'the answer could not be read';
    await new Promise((resolve) => {
      showProblem(`Could not load ${listText(files.filter((f) => failed.includes(f)).map((f) => f.name))}: ${reason}.`, resolve);
    });
  }
}

// Wait for MapLibre's load. After MAP_DRAW_MS say so, with Retry to reload; keep waiting, and carry on if it comes.
function mapLoaded(map) {
  return new Promise((resolve) => {
    const message = 'The map did not finish drawing.';
    const timer = setTimeout(() => showProblem(message, () => location.reload()), MAP_DRAW_MS);
    map.once('load', () => {
      clearTimeout(timer);
      if (window.__viewer.problem === message) showProblem(null);
      resolve();
    });
  });
}

// The browser can take the map's drawing context away (on a phone, often after the page was in the background).
// Given back within CONTEXT_MS it is not a failure; otherwise say so, with Retry to reload.
function watchContext(map) {
  let timer = null;
  map.on('webglcontextlost', () => {
    clearTimeout(timer);
    timer = setTimeout(() => showProblem('The map stopped drawing. Reload to draw it again.', () => location.reload()), CONTEXT_MS);
  });
  map.on('webglcontextrestored', () => clearTimeout(timer));
}

async function main() {
  addEventListener('error', (e) => window.__viewer.errors.push(String(e.message)));
  $('retry').onclick = retryNow;
  if (typeof maplibregl === 'undefined' || typeof deck === 'undefined' || typeof protobuf === 'undefined' || typeof fflate === 'undefined') {
    showLoading(null);
    fail("The viewer's libraries are not installed on this server. Run null-island viewer-assets, then restart null-island serve.");
    $('clock').textContent = '';
    return;
  }
  const state = { map: null, schedule: null, fleet: null, vehicles: null, feedCount: null, disruptions: null, alignments: null,
    firstT: null, polling: false, pollAbort: null, pollProblem: false, suspended: false };
  window.__viewer.state = state;
  window.__viewer.time = T;
  window.__viewer.link = momentLink;
  window.__viewer.stepS = () => stepS(T.speed);
  window.__viewer.refresh = () => refreshDisruptions(state);
  setupTimeForm(state);
  setupTimeControls(state);   // Pause and Space are kept from here on, applied once the first moment is shown
  setupFeeds(state);
  setupForeground(state);
  const [[world, alignments], buildings, zip] = await loadFiles();
  showLoading('Drawing the map');
  state.schedule = readSchedule(zip);
  state.disruptions = new Disruptions(state.schedule);
  state.alignments = new Map(alignments.features.map((f) => [f.id, f]));
  window.__viewer.disruptions = state.disruptions;
  $('note-buildings').hidden = !buildings.features.some((f) => f.properties && f.properties.provisional);
  setupLegend(state.schedule);
  // The first read of the feeds goes out now, beside drawing the map, so its answer is in when the map is drawn. What
  // it brings is drawn once the map is (specs/screens/map-viewer.md#loading-and-failures).
  state.fleet = new Fleet(state.schedule, FIXED ? 0 : SPEED, state.disruptions);
  renderTime(state);
  startPolling(state);
  state.map = new maplibregl.Map({
    container: 'map', style: style(world, alignments, buildings, state.schedule), hash: true,
    center: [0, 0], zoom: 12, pitch: PITCH, maxPitch: 70, attributionControl: false,
    maxBounds: [[-0.2, -0.2], [0.2, 0.2]], minZoom: 10,
    // Labels come and go at once. With MapLibre's 300 ms fade its label placement can keep alternating a label's
    // copies in two tiles below its layer's minzoom (the gate labels at zoom 16), and the map never goes idle
    // (specs/screens/map-viewer.md#map).
    fadeDuration: 0,
  });
  // The default camera before the first frame, so the map is laid out once, at the camera it shows.
  if (!HAD_HASH) defaultCamera(state.map);
  state.map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), 'top-right');
  watchContext(state.map);
  await mapLoaded(state.map);
  state.vehicles = new VehicleLayer(state.map, state.fleet);
  MAP_DRAWN.open();
  setupDetails(state);
  setupDeadheads(state);
  setupAlerts(state);
  refreshDisruptions(state);
  renderTime(state);
  if (state.fleet.tCur === null) showLoading('Waiting for the first vehicle positions');
  else if (!window.__viewer.running && T.playing) showLoading('Starting the clock');
  loop(state);
  window.__viewer.ready = true;
}

main().catch((e) => {
  showProblem(`The viewer failed to start: ${e.message || e}`, () => location.reload());
  console.error(e);
});
