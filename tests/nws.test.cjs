// Run with node --test tests/nws.test.cjs. No network or dependencies needed.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { weatherAlerts, load } = require('../frontend/html/js/feeds.js');

const now = Date.parse('2026-12-25T18:00:00Z');
const stamp = offset => new Date(now + offset * 60000).toISOString();
const alert = (id, minutes, extra = {}) => ({ properties: {
  id, event: 'Wind Advisory', areaDesc: 'San Francisco', sent: stamp(minutes),
  expires: stamp(60), status: 'Actual', messageType: 'Alert', geocode: { UGC: ['CAZ006'] },
  ...extra
}});
const queue = (...features) => weatherAlerts({ features }, now);
const ids = (...features) => queue(...features).map(a => a.id);

test('oldest first, retaining overflow and ignoring severity', () => {
  const events = [2, 5, 3, 1, 4].map(n => alert(String(n), -n, { severity: n === 1 ? 'Extreme' : 'Minor' }));
  assert.deepEqual(ids(...events, events[0]), ['5', '4', '3', '2', '1']);
});
test('county, forecast zone, affected zone URL, and SAME filters', () => {
  assert.deepEqual(ids(
    alert('a', -1, { geocode: { UGC: ['CAC001'] } }),
    alert('b', -1, { geocode: { SAME: ['006097'] } }),
    alert('c', -1, { geocode: { UGC: ['CAZ155'] } }),
    alert('d', -1, { geocode: null, affectedZones: ['https://api.weather.gov/zones/forecast/CAZ509'] }),
    alert('other', -1, { geocode: { SAME: ['006037'], UGC: ['CAZ530'] } })
  ), ['a', 'b', 'c', 'd']);
});
test('empty, invalid, tests, ended, expired and cancelled', () => {
  assert.throws(() => weatherAlerts({}), /Invalid/);
  assert.deepEqual(queue(), []);
  assert.deepEqual(ids(null, alert('a', -4), alert('b', -2, { status: 'Test' }),
    alert('c', -2, { ends: stamp(-1) }), alert('d', -2, { expires: stamp(0), ends: stamp(5) }),
    alert('e', -1, { messageType: 'Cancel', references: [{ identifier: 'a' }] })), []);
});
test('updates keep queue position, even when only the latest version is supplied', () => {
  const old = alert('old', -20);
  const next = alert('next', -10);
  const update = alert('updated', -2, { messageType: 'Update', references: [{ identifier: 'old', sent: stamp(-20) }] });
  assert.deepEqual(ids(update, next, old), ['updated', 'next']);
  assert.deepEqual(ids(update, next), ['updated', 'next']);
});
test('VTEC updates replace the same segment and preserve distinct segments', () => {
  const parameters = { VTEC: ['/O.NEW.KMTR.SU.Y.0001.261225T1800Z-261225T1900Z/'] };
  assert.deepEqual(ids(alert('a', -4, { parameters }), alert('b', -3, { parameters, geocode: { UGC: ['CAZ509'] } }),
    alert('c', -1, { parameters, messageType: 'Update' })), ['c', 'b']);
});
test('coastal bulletins keep instructions and literal source text', () => {
  const [item] = queue(alert('a', -1, { event: 'High Surf Advisory', description: '* WHAT...High waves.\n* WHERE...Coast.', instruction: 'More details.' }));
  assert.equal(item.coastal, true);
  assert.equal(item.summary, 'High waves.');
  assert.match(item.bulletin, /WHERE\.\.\.Coast\.\n\nMore details\./);
});
test('multi-hazard descriptions and bulletin expiration are distinct from hazard times', () => {
  const description = '* WHAT...For the Coastal Flood Warning, flooding expected. For the High Surf Advisory, large waves. * WHEN...Tomorrow.';
  const [item] = queue(alert('a', -1, { event: 'High Surf Advisory', description,
    onset: stamp(60), expires: stamp(60), ends: stamp(1440) }));
  assert.equal(item.summary, 'large waves.');
  assert.equal(item.onset, now + 60 * 60000);
  assert.equal(item.expires, now + 60 * 60000);
  assert.equal(item.end, now + 1440 * 60000);
  assert.match(item.bulletin, /Coastal Flood Warning/);
});
test('only calls NWS, distinguishing empty results from failed requests', async t => {
  const original = global.fetch;
  t.after(() => { global.fetch = original; });
  global.fetch = async url => {
    assert.equal(url, 'https://api.weather.gov/alerts/active?area=CA');
    return { ok: true, json: async () => ({ features: [] }) };
  };
  assert.deepEqual(await load(), []);
  global.fetch = async () => ({ ok: false, status: 503 });
  await assert.rejects(load(), /503/);
  global.fetch = async () => { throw new Error('offline'); };
  await assert.rejects(load(), /offline/);
});
