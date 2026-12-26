function frontCopy(event, group = [event]) {
  const { title, summary } = event;
  if (event.floodRoute && group.length > 1) {
    const counties = group.flatMap(report => report.area.split(','))
      .map(area => area.trim().replace(/ County$/i, '')).filter(Boolean);
    const areas = [...new Set(counties)].sort().map(name => name + ' County');
    return [event.floodRoute + ' Flooding', areas.join(' · ')];
  }
  if (event.kind === 'muni' && !summary) {
    const shuttle = title.match(/^Bus shuttles providing (.+?) service all day(?: today)?\.?$/i);
    if (shuttle) return [shuttle[1] + ' bus shuttles', 'Buses provide service all day.'];
  }
  if (event.kind === 'alert' && summary) {
    return [title, summary[0].toUpperCase() + summary.slice(1)];
  }
  if (event.kind === 'traffic') return [title, summary.replace(/^(?:CHP|Caltrans)\s*:\s*/i, '')];
  return [title, summary];
}

const eventStamp = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/Los_Angeles', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'
});
const validTime = time => Number.isFinite(time) && time > 0;
const withTime = (label, time) => validTime(time) ? label + ' ' + eventStamp.format(time) : '';

function reportTiming(event, sources = {}) {
  if (!event.syntheticSent && validTime(event.sent)) {
    const label = event.kind === 'air' ? 'Measured' : event.kind === 'alert' ? 'Issued' : 'Reported';
    return withTime(label, event.sent);
  }
  const feed = { alert: 'NWS alerts', muni: 'Muni', traffic: 'Traffic', air: 'PurpleAir' }[event.kind];
  return withTime('Checked', sources[feed]?.checked);
}

function frontTiming(group, sources = {}) {
  const event = group[0];
  if (event.floodRoute && group.length > 1) {
    const reports = group.filter(e => !e.syntheticSent && validTime(e.sent));
    if (reports.length) return withTime('Latest report', Math.max(...reports.map(e => e.sent)));
  }
  return (event.planned && withTime('Starts', event.start))
    || (!event.openEnded && withTime('Until', event.end))
    || withTime('Since', event.start)
    || reportTiming(event, sources) || 'Time unavailable';
}

function detailTiming(event, sources = {}) {
  return [
    withTime(event.planned ? 'Starts' : 'Since', event.start),
    !event.openEnded && withTime('Until', event.end),
    reportTiming(event, sources)
  ].filter(Boolean).join(' · ') || 'Time unavailable';
}

// A visible dashboard supplies its own heartbeat. No polling in the background.
function pollVisible(task, doc = document, schedule = setTimeout, cancel = clearTimeout) {
  let timer, pending = false;
  async function refresh() {
    cancel(timer);
    if (doc.hidden || pending) return;
    pending = true;
    let delay = 60000;
    try {
      delay = await task();
    } finally {
      pending = false;
      if (!doc.hidden) timer = schedule(refresh, delay);
    }
  }
  doc.addEventListener('visibilitychange', () => {
    if (doc.hidden) cancel(timer);
    else refresh();
  });
  return refresh();
}

// Render agency content as plain text. Selection and grouping come from the server.
function loadDashboard(root, bindTile, unbindTile) {
  root.classList.add('live');
  const grid = root.querySelector('.events-grid');
  const templates = new Map([...grid.children].map(tile => [[...tile.classList].find(name => name !== 'event'), tile]));
  const status = root.querySelector('.current');
  const date = options => new Intl.DateTimeFormat('en-US', { timeZone: 'America/Los_Angeles', ...options });
  const day = date({ dateStyle: 'full' });
  grid.replaceChildren();
  status.setAttribute('role', 'status');
  status.textContent = 'San Francisco · Checking sources…';

  const category = event => event.kind === 'traffic' ? 'Traffic'
    : templates.get(event.theme).querySelector('.event-type').textContent.trim();

  function render(group, overflow, previous, feedStates) {
    const event = group[0];
    const tile = templates.get(event.theme).cloneNode(true);
    const find = selector => tile.querySelector(selector);
    const label = category(event);
    find('.event-type').lastChild.textContent = ' ' + label;
    if (event.kind === 'traffic') {
      tile.classList.replace('transit', 'road');
      find('.event-type svg')?.remove();
      find('.photo-credit')?.remove();
    }
    const [title, summary] = frontCopy(event, group);
    find('.front h2').textContent = title;
    find('.event-copy p').textContent = summary;
    find('.event-bottom > span').textContent = frontTiming(group, feedStates);
    const button = find('.detail-action');
    const count = group.length + overflow.flat().length;
    const action = count === 1 ? 'Details' : count + (overflow.length ? ' notices' : event.floodRoute ? ' reports' : ' alerts');
    button.replaceChildren(action + ' ', button.lastElementChild);
    find('.back-head span').textContent = label;
    find('.return').setAttribute('aria-label', 'Return to ' + label + ' tile');
    const detail = document.createElement('p');
    detail.className = 'live-detail';
    detail.tabIndex = 0;
    const sources = find('.back-sources');
    const link = sources.querySelector('a');
    sources.querySelectorAll(':scope > a:not(:first-child)').forEach(extra => extra.remove());
    const pages = group.concat(overflow.flat());
    const next = document.createElement('button');
    next.type = 'button';
    next.className = 'next-event';
    function show(index) {
      const member = pages[index];
      tile.dataset.member = member.key;
      find('.back h2').textContent = member.title;
      find('.back-time').textContent = detailTiming(member, feedStates);
      find('.back-head span').textContent = category(member);
      detail.textContent = member.floodRoute && member.area
        ? member.area + ' · ' + member.detail : member.detail;
      detail.scrollTop = 0;
      link.textContent = member.source + ' ↗';
      link.href = member.url;
      next.textContent = (index + 1) + ' / ' + pages.length + ' · Next ›';
      next.onclick = () => show((index + 1) % pages.length);
    }
    const back = find('.back');
    back.replaceChildren(find('.back-head'), find('.back h2'), find('.back-time'), detail, sources);
    if (pages.length > 1) sources.prepend(next);
    const sameMember = pages.findIndex(e => e.key === previous?.dataset.member);
    show(Math.max(0, sameMember));
    tile.dataset.lead = event.key;
    bindTile(tile);
    if (previous?.classList.contains('is-flipped') && sameMember >= 0) {
      tile.classList.add('is-flipped');
      find('.front').inert = true;
      find('.front').setAttribute('aria-hidden', 'true');
      back.inert = false;
      back.setAttribute('aria-hidden', 'false');
    }
    return tile;
  }

  function update({ events, sources, failed, board }) {
    const { groups, overflow } = BeaconRanking.board(events, board);
    const forecast = events.find(event => event.kind === 'forecast');
    const heading = ['San Francisco', forecast?.period, forecast?.temperature, forecast?.title];
    if (sources.Muni.status === 'disabled' && sources.PurpleAir.status === 'disabled') heading.push('NWS only');
    for (const name of failed) heading.push(name + ' unavailable');
    status.title = failed.map(name => {
      const state = sources[name];
      return name + ' · ' + (state.http ? 'HTTP ' + state.http : state.reason || 'unavailable');
    }).join(' · ');
    if (overflow.length) heading.push(overflow.length + ' more in tile 4');
    if (!groups.length) heading.push(Object.values(sources).some(s => s.status === 'ok')
      ? 'No current events from reporting sources' : 'No live data');
    status.textContent = heading.filter(Boolean).join(' · ');
    root.querySelector('.date').textContent = day.format(new Date());

    const old = new Map([...grid.children].map(tile => [tile.dataset.lead, tile]));
    const tiles = groups.map((group, i) => {
      const extra = i === groups.length - 1 ? overflow : [];
      const previous = old.get(group[0].key);
      const version = JSON.stringify([group, extra, frontTiming(group, sources),
        group.concat(extra.flat()).map(event => detailTiming(event, sources))]);
      if (previous?.version === version) return previous;
      const tile = render(group, extra, previous, sources);
      tile.version = version;
      return tile;
    });
    for (const tile of old.values()) {
      if (!tiles.includes(tile)) {
        unbindTile(tile);
        tile.remove();
      }
    }
    tiles.forEach((tile, index) => {
      if (grid.children[index] !== tile) grid.insertBefore(tile, grid.children[index] || null);
    });
  }

  async function refresh() {
    try {
      const response = await fetch('/api/events?view=1', { signal: AbortSignal.timeout(12000) });
      if (!response.ok && response.status !== 503) throw new Error('Unavailable');
      const data = await response.json();
      update(data);
      return data.board?.refreshing ? 5000 : 60000;
    } catch {
      status.textContent = 'San Francisco · Live data unavailable';
      for (const tile of grid.children) unbindTile(tile);
      grid.replaceChildren();
      return 60000;
    }
  }
  return pollVisible(refresh);
}

if (typeof module !== 'undefined') module.exports = { frontCopy, frontTiming, detailTiming, pollVisible };
