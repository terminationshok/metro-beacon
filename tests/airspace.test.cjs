const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { runInNewContext } = require('node:vm');

const script = readFileSync(require.resolve('../frontend/html/js/airspace.js'), 'utf8');

function page(secure = true) {
  const elements = new Map();
  const urls = [];
  const positions = [];
  const listeners = {};
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      hidden: false, disabled: false, textContent: '',
      addEventListener: (event, fn) => { listeners[id + event] = fn; }
    });
    return elements.get(id);
  }
  element('origin').textContent = 'San Francisco · Default location';
  runInNewContext(script, {
    window: { isSecureContext: secure },
    navigator: { geolocation: {
      getCurrentPosition: (success, error, options) => positions.push({ success, error, options })
    } },
    document: {
      hidden: false,
      getElementById: element,
      addEventListener: (event, fn) => { listeners[event] = fn; }
    },
    URLSearchParams,
    fetch: async url => {
      urls.push(url);
      return { ok: true, json: async () => ({ status: 'empty' }) };
    },
    setTimeout: () => 1,
    clearTimeout() {}
  });
  return { urls, positions, element, click: listeners.locateclick, refresh: listeners.visibilitychange };
}

test('location request begins on click and subsequent queries use the selected coordinates', () => {
  const { urls, positions, element, click, refresh } = page();
  assert.deepEqual(urls, ['/api/airspace']);
  assert.equal(positions.length, 0);

  click();
  assert.equal(positions.length, 1);
  assert.equal(element('locate').disabled, true);
  assert.equal(positions[0].options.enableHighAccuracy, true);
  assert.equal(positions[0].options.maximumAge, 0);
  positions[0].success({ coords: { latitude: 40.123, longitude: -71.456 } });

  assert.equal(element('locate').disabled, false);
  assert.equal(element('locate').hidden, false);
  assert.equal(element('origin').textContent, 'Near your location');
  assert.equal(urls.at(-1), '/api/airspace?lat=40.123&lon=-71.456');
  refresh();
  assert.equal(urls.at(-1), '/api/airspace?lat=40.123&lon=-71.456');

  click();
  positions[1].success({ coords: { latitude: 41, longitude: -72 } });
  assert.equal(urls.at(-1), '/api/airspace?lat=41&lon=-72');
});

test('denied or failed location requests retain the last selected location and permit retry', () => {
  const { urls, positions, element, click, refresh } = page();
  click();
  positions[0].error({ code: 1 });
  assert.match(element('location-status').textContent, /denied/);
  assert.match(element('origin').textContent, /San Francisco/);
  assert.deepEqual(urls, ['/api/airspace']);
  assert.equal(element('locate').disabled, false);

  click();
  positions[1].success({ coords: { latitude: 40, longitude: -71 } });
  assert.equal(element('location-status').textContent, '');
  click();
  positions[2].error({ code: 3 });
  assert.match(element('location-status').textContent, /timed out/);
  assert.equal(element('origin').textContent, 'Near your location');
  assert.equal(element('locate').disabled, false);
  refresh();
  assert.equal(urls.at(-1), '/api/airspace?lat=40&lon=-71');
});

test('insecure pages explain the HTTPS requirement', () => {
  const { urls, positions, element, click } = page(false);
  click();
  assert.equal(positions.length, 0);
  assert.match(element('location-status').textContent, /HTTPS/);
  assert.deepEqual(urls, ['/api/airspace']);
});
