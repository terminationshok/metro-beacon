function sameFloodRoute(event, group) {
  return event.floodRoute && group.length > 1 && group.every(e => e.floodRoute === event.floodRoute);
}

function frontCopy(event, group = [event]) {
  const { title } = event;
  const summary = event.summary || event.detail || title;
  if (event.kind === 'muni' && !event.summary) {
    const shuttle = title.match(/^Bus shuttles providing (.+?) service all day(?: today)?\.?$/i);
    if (shuttle) return [shuttle[1] + ' bus shuttles', 'Buses provide service all day.'];
  }
  if (event.kind === 'alert' && summary) {
    return [title, summary[0].toUpperCase() + summary.slice(1)];
  }
  if (event.kind === 'traffic') return [sameFloodRoute(event, group) ? event.floodRoute + ' Flooding' : title, summary.replace(/^(?:CHP|Caltrans)\s*:\s*/i, '')];
  return [title, summary];
}

function cardLocation(event, group = [event]) {
  if (sameFloodRoute(event, group)) {
    const counties = group.flatMap(report => (report.area || '').split(','))
      .map(area => area.trim().replace(/ County$/i, '')).filter(Boolean);
    const areas = [...new Set(counties)].sort().map(name => name + ' County');
    if (areas.length) return areas.join(' · ');
  }
  return event.area || (event.local ? 'San Francisco' : 'Location unavailable');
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
  const feed = { alert: 'NWS alerts', muni: 'Muni', bart: 'BART', traffic: 'Traffic', air: 'PurpleAir' }[event.kind];
  return withTime('Checked', sources[feed]?.checked);
}

function frontTiming(group, sources = {}) {
  const event = group[0];
  if (sameFloodRoute(event, group)) {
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
function pollVisible(task, doc = document, schedule = setTimeout, cancel = clearTimeout, changeTarget) {
  let timer, pending = false, queued = false;
  async function refresh() {
    cancel(timer);
    if (doc.hidden) return;
    if (pending) {
      queued = true;
      return;
    }
    pending = true;
    queued = false;
    let delay = 60000;
    try {
      delay = await task();
    } finally {
      pending = false;
      if (!doc.hidden) timer = schedule(refresh, queued ? 0 : delay);
    }
  }
  doc.addEventListener('visibilitychange', () => {
    if (doc.hidden) cancel(timer);
    else refresh();
  });
  changeTarget?.addEventListener('change', refresh);
  return refresh();
}

// Render agency content as plain text. Selection and grouping come from the server.
function loadDashboard(root, bindTile, unbindTile) {
  root.classList.add('live');
  const grid = root.querySelector('.events-grid');
  const templates = new Map([...grid.children].map(tile => [[...tile.classList].find(name => name !== 'event'), tile]));
  const status = root.querySelector('.current');
  const aiSwitch = root.querySelector('.ai-switch');
  const aiStatus = root.querySelector('.ai-status');
  let lastData;
  const aiEnabled = () => aiSwitch?.checked ?? true;
  if (aiSwitch) {
    try { aiSwitch.checked = localStorage.getItem('metro-beacon-ai') !== '0'; } catch {}
    aiSwitch.disabled = false;
    aiSwitch.addEventListener('change', () => {
      try { localStorage.setItem('metro-beacon-ai', aiEnabled() ? '1' : '0'); } catch {}
      if (lastData) update(lastData);
    });
  }

  function showAIStatus(active) {
    if (!aiStatus) return;
    const message = active ? 'AI suggestions active' : 'AI suggestions inactive';
    aiStatus.classList.toggle('active', active);
    if (aiStatus.title !== message) {
      aiStatus.title = message;
      aiStatus.firstElementChild.textContent = message;
    }
  }

  const date = options => new Intl.DateTimeFormat('en-US', { timeZone: 'America/Los_Angeles', ...options });
  const day = date({ dateStyle: 'full' });
  grid.replaceChildren();
  status.setAttribute('role', 'status');
  status.textContent = 'San Francisco · Checking sources…';

  const category = event => event.kind === 'traffic' ? (event.highways?.length ? 'Freeways' : 'Traffic')
    : event.theme === 'transit' ? 'Transit' : templates.get(event.theme).querySelector('.event-type').textContent.trim();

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
    find('.front .card-location').textContent = cardLocation(event, group);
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
      find('.back .card-location').textContent = cardLocation(member);
      find('.back-time').textContent = detailTiming(member, feedStates);
      find('.back-head span').textContent = category(member);
      detail.textContent = member.detail || member.summary || member.title;
      detail.scrollTop = 0;
      link.textContent = member.source + ' ↗';
      link.href = member.url;
      next.textContent = (index + 1) + ' / ' + pages.length + ' · Next ›';
      next.onclick = () => show((index + 1) % pages.length);
    }
    const back = find('.back');
    back.replaceChildren(find('.back-head'), find('.back h2'), find('.back .card-location'), find('.back-time'), detail, sources);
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

  function update({ events, sources, failed, board, localBoard }) {
    if (!aiEnabled() && board?.mode === 'ai') board = localBoard;
    const { groups, overflow } = BeaconRanking.board(events, board);
    const forecast = events.find(event => event.kind === 'forecast');
    const heading = ['San Francisco', forecast?.period, forecast?.temperature, forecast?.title];
    const air = events.find(event => event.kind === 'air' && Number.isFinite(event.aqi));
    if (air) heading.push(`AQI ${air.aqi}`);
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
    showAIStatus(board?.mode === 'ai');
  }

  async function refresh() {
    const useAI = aiEnabled();
    try {
      const url = useAI ? '/api/events?view=1' : '/api/events?ai=0';
      const response = await fetch(url, { signal: AbortSignal.timeout(12000) });
      if (!response.ok && response.status !== 503) throw new Error('Unavailable');
      const data = await response.json();
      if (useAI !== aiEnabled()) return 0;
      update(data);
      lastData = data;
      return data.board?.refreshing ? 5000 : 60000;
    } catch {
      if (useAI !== aiEnabled()) return 0;
      lastData = undefined;
      status.textContent = 'San Francisco · Live data unavailable';
      for (const tile of grid.children) unbindTile(tile);
      grid.replaceChildren();
      showAIStatus(false);
      return 60000;
    }
  }
  return pollVisible(refresh, document, setTimeout, clearTimeout, aiSwitch);
}

if (typeof module !== 'undefined') module.exports = { cardLocation, frontCopy, frontTiming, detailTiming, pollVisible };
