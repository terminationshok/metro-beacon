'use strict';

const el = id => document.getElementById(id);
const locate = el('locate');
const timeFormat = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' });
let query = '';
let requestId = 0;
let refreshTimer;

function showReading(data) {
  const { sensors } = data;
  el('aqi').textContent = data.aqi;
  el('category').textContent = data.category;
  el('concentration').textContent = data.pm25.toFixed(1) + ' µg/m³ PM2.5 · 10-minute average';
  el('stations-title').textContent = sensors.length === 4 ? 'Four-sensor average' : 'Closest sensor';
  el('method').textContent = sensors.length === 4
    ? 'The four closest reporting PurpleAir sensors are all within 10 miles.'
    : 'Fewer than four reporting PurpleAir sensors are within 10 miles. This reading comes from the closest one.';
  const rows = sensors.map(sensor => {
    const row = document.createElement('li');
    const link = document.createElement('a');
    link.href = 'https://map.purpleair.com/?select=' + encodeURIComponent(sensor.id);
    link.textContent = sensor.name;
    const detail = document.createElement('span');
    detail.textContent = sensor.miles.toFixed(1) + ' mi · ' + sensor.pm25.toFixed(1)
      + ' µg/m³ · ' + timeFormat.format(sensor.seen);
    row.append(link, detail);
    return row;
  });
  el('sensors').replaceChildren(...rows);
  el('status').textContent = '';
  el('result').hidden = false;
  el('stations').hidden = false;
}

async function refresh() {
  clearTimeout(refreshTimer);
  const id = ++requestId;
  try {
    const response = await fetch('/api/airspace' + query);
    const data = await response.json();
    if (id !== requestId) return;
    if (response.ok && data.status === 'ok') {
      showReading(data);
    } else {
      const messages = {
        empty: 'No outdoor PurpleAir sensors have a current reading.',
        disabled: 'PurpleAir is not configured on this Metro Beacon server.',
        busy: 'PurpleAir lookups are busy. Try again in a few minutes.'
      };
      throw new Error(messages[data.status] || 'PurpleAir readings are temporarily unavailable.');
    }
  } catch (error) {
    if (id !== requestId) return;
    el('result').hidden = true;
    el('stations').hidden = true;
    el('status').textContent = error instanceof TypeError || error instanceof SyntaxError
      ? 'Unable to reach the Metro Beacon air quality API.' : error.message;
  } finally {
    if (id === requestId && !document.hidden) refreshTimer = setTimeout(refresh, 60000);
  }
}

function useLocation() {
  locate.disabled = true;
  navigator.geolocation.getCurrentPosition(position => {
    query = '?' + new URLSearchParams({ lat: position.coords.latitude, lon: position.coords.longitude });
    el('origin').textContent = 'Near your location';
    el('result').hidden = true;
    el('stations').hidden = true;
    el('status').textContent = 'Loading nearby PurpleAir readings…';
    locate.hidden = true;
    refresh();
  }, () => {
    el('origin').textContent = 'San Francisco · Your location is unavailable';
    locate.disabled = false;
  }, { maximumAge: 300000, timeout: 8000 });
}

document.addEventListener('visibilitychange', () => {
  if (document.hidden) clearTimeout(refreshTimer);
  else refresh();
});
refresh();
if (navigator.geolocation) {
  locate.hidden = false;
  locate.addEventListener('click', useLocation);
  useLocation();
}
