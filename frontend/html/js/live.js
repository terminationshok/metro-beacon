// Use the existing photo tiles as templates. Feed content is always plain text.
async function loadDashboard(root) {
  root.classList.add('live');
  const grid = root.querySelector('.events-grid');
  const templates = new Map([...grid.children].map(tile => [tile.classList[1], tile]));
  const status = root.querySelector('.current');
  const date = options => new Intl.DateTimeFormat('en-US', { timeZone: 'America/Los_Angeles', ...options });
  const stamp = date({ month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  root.querySelector('.date').textContent = date({ dateStyle: 'full' }).format(new Date());
  grid.replaceChildren();
  status.setAttribute('role', 'status');
  status.textContent = 'San Francisco · Checking sources…';

  function render(event) {
    const tile = templates.get(event.theme).cloneNode(true);
    const find = selector => tile.querySelector(selector);
    const label = event.kind === 'traffic' ? 'Traffic' : find('.event-type').textContent.trim();
    find('.event-type').lastChild.textContent = ' ' + label;
    find('.front h2').textContent = find('.back h2').textContent = event.title;
    find('.event-copy p').textContent = event.summary;
    const timing = event.planned ? 'Starts ' + stamp.format(event.start)
      : event.openEnded ? event.area || event.source : 'Until ' + stamp.format(event.end);
    find('.event-bottom > span').textContent = timing;
    const button = find('.detail-action');
    button.replaceChildren('Details ', button.lastElementChild);
    find('.back-head span').textContent = label;
    find('.return').setAttribute('aria-label', 'Return to ' + label + ' tile');
    const time = find('.back-time');
    time.textContent = event.kind === 'muni'
      ? (event.start ? 'Starts ' + stamp.format(event.start) : 'Muni service advisory') +
        (event.openEnded ? '' : ' · Until ' + stamp.format(event.end))
      : event.source + ' · ' + stamp.format(event.sent);
    const detail = document.createElement('p');
    detail.className = 'live-detail';
    detail.textContent = event.detail;
    const sources = find('.back-sources');
    const link = sources.querySelector('a');
    link.textContent = event.source + ' ↗';
    link.href = event.url;
    sources.querySelectorAll(':scope > a:not(:first-child)').forEach(extra => extra.remove());
    find('.back').replaceChildren(find('.back-head'), find('.back h2'), time, detail, sources);
    return tile;
  }

  try {
    const response = await fetch('/api/events', { signal: AbortSignal.timeout(12000) });
    if (!response.ok) throw new Error('Unavailable');
    const { events, sources, failed } = await response.json();
    const { ranked } = BeaconRanking.prepare(events);
    // Use routine sensor readings to fill space after local disruptions.
    const air = ranked.find(event => event.kind === 'air');
    if (air) {
      ranked.splice(ranked.indexOf(air), 1);
      ranked.splice(ranked.filter(event => event.local && event.kind !== 'forecast').length, 0, air);
    }
    const forecast = ranked.find(event => event.kind === 'forecast');
    const heading = ['San Francisco', forecast?.period, forecast?.temperature, forecast?.title];
    if (sources.Muni.status === 'disabled' && sources.PurpleAir.status === 'disabled') heading.push('NWS only');
    if (failed.length) heading.push('Unavailable · ' + failed.join(', '));
    status.textContent = heading.filter(Boolean).join(' · ');
    if (!ranked.length) status.textContent += ' · No current events from reporting sources';
    grid.replaceChildren(...ranked.slice(0, BeaconRanking.limit).map(render));
  } catch {
    status.textContent = 'San Francisco · Live data unavailable';
  }
}
