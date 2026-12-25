(() => {
  const root = document.querySelector('#bay-events');
  const grid = root.querySelector('.events-grid');
  const template = document.querySelector('#alert-tile');
  const placeholder = root.querySelector('.placeholder');
  const status = root.querySelector('.feed-status span');
  const retry = root.querySelector('.feed-status button');
  const format = options => new Intl.DateTimeFormat('en-US', { timeZone: 'America/Los_Angeles', ...options }).format;
  const date = format({ weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' });
  const stamp = format({ month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  const time = format({ hour: 'numeric', minute: '2-digit', timeZoneName: 'short' });
  const refreshMs = 120000;
  let alerts = [];
  let checked = 0;
  let failed = false;
  let busy = false;
  let expiryTimer;

  function paginate(tile, step = 0) {
    const pages = tile.querySelector('.pages');
    const pager = tile.querySelector('.pager');
    const width = pages.clientWidth;
    if (!width) return;
    const count = Math.round(pages.scrollWidth / width);
    const page = Math.max(0, Math.min(count - 1, Number(pager.dataset.page || 0) + step));
    pages.scrollLeft = page * width;
    pager.dataset.page = page;
    pager.hidden = count <= 1;
    pager.firstElementChild.disabled = page === 0;
    pager.lastElementChild.disabled = page === count - 1;
    pager.querySelector('span').textContent = (page + 1) + ' / ' + count;
  }

  const observer = new ResizeObserver(entries => {
    for (const { target: tile } of entries) {
      const { clientWidth: w, clientHeight: h } = tile;
      tile.style.setProperty('--photo-width', Math.max(w, h * 1.5) + 'px');
      tile.style.setProperty('--photo-height', Math.max(h, w / 1.5) + 'px');
      if (tile.classList.contains('is-flipped')) paginate(tile);
    }
  });
  observer.observe(placeholder);

  function makeTile(alert) {
    const tile = template.content.firstElementChild.cloneNode(true);
    const find = selector => tile.querySelector(selector);
    tile.dataset.id = alert.id;
    tile.classList.add(alert.coastal ? 'surf' : 'storm');
    find('.event-type span').textContent = alert.coastal ? 'Coast & Surf' : 'Weather';
    find('.front h2').textContent = find('.back h2').textContent = alert.title;
    find('.front .area').textContent = find('.back .area').textContent = alert.area;
    find('.summary').textContent = alert.summary;
    find('.event-bottom span').textContent = alert.onset > Date.now() ? 'Starts ' + stamp(alert.onset)
      : alert.openEnded ? 'Bulletin expires ' + stamp(alert.expires) : 'Ends ' + stamp(alert.end);
    find('.back-time').textContent = 'Issued ' + stamp(alert.sent) + ' · Effective ' + stamp(alert.effective) +
      (alert.onset ? ' · Starts ' + stamp(alert.onset) : '') +
      (alert.openEnded ? '' : ' · Ends ' + stamp(alert.end)) +
      ' · Bulletin expires ' + stamp(alert.expires) + ' PT';
    find('.description').textContent = alert.bulletin;
    find('a').href = alert.url;

    const front = find('.front');
    const back = find('.back');
    const open = find('.detail-action');
    const close = find('.return');
    open.setAttribute('aria-label', 'Details for ' + alert.title + ' in ' + alert.area);
    function flip(show) {
      tile.classList.toggle('is-flipped', show);
      front.inert = show;
      back.inert = !show;
      front.setAttribute('aria-hidden', String(show));
      back.setAttribute('aria-hidden', String(!show));
      if (show) paginate(tile);
      (show ? close : open).focus({ preventScroll: true });
    }
    open.onclick = () => flip(true);
    close.onclick = () => flip(false);
    find('.pager button:first-child').onclick = () => paginate(tile, -1);
    find('.pager button:last-child').onclick = () => paginate(tile, 1);
    tile.addEventListener('keydown', event => {
      if (!front.inert) return;
      if (event.key === 'Escape') flip(false);
      if (event.key === 'ArrowRight') paginate(tile, 1);
      if (event.key === 'ArrowLeft') paginate(tile, -1);
    });
    observer.observe(tile);
    return tile;
  }

  function render() {
    const now = Date.now();
    root.querySelector('.date').textContent = date(now);
    alerts = alerts.filter(alert => alert.end > now && alert.expires > now);
    const visible = alerts.slice(0, 4);
    // Retain unchanged nodes so a refresh doesn't interrupt reading a bulletin.
    for (const tile of [...grid.children]) {
      if (!visible.some(alert => alert.id === tile.dataset.id)) {
        observer.unobserve(tile);
        tile.remove();
      }
    }
    visible.forEach((alert, index) => {
      const tile = [...grid.children].find(item => item.dataset.id === alert.id) || makeTile(alert);
      if (grid.children[index] !== tile) grid.insertBefore(tile, grid.children[index] || null);
    });

    const count = alerts.length;
    const message = count > 4 ? 'Showing 4 of ' + count + ' alerts' :
      count + (count === 1 ? ' alert' : ' alerts');
    retry.hidden = !failed;
    status.textContent = failed ? (checked ? 'Update failed · Last checked ' + stamp(checked) + ' PT' : 'NWS unavailable')
      : checked ? message + ' · Checked ' + time(checked) : 'Checking NWS alerts…';
    grid.hidden = !count;
    placeholder.hidden = !!count;
    placeholder.querySelector('h2').textContent = failed ? 'Couldn’t refresh weather alerts' :
      checked ? 'No active Bay Area weather alerts' : 'Checking NWS alerts…';

    clearTimeout(expiryTimer);
    if (count) {
      const next = Math.min(...alerts.map(alert => Math.min(alert.end, alert.expires)));
      expiryTimer = setTimeout(render, Math.min(next - now, 2147483647));
    }
  }

  async function refresh() {
    if (busy) return;
    busy = true;
    retry.disabled = true;
    try {
      alerts = await BeaconFeeds.load();
      checked = Date.now();
      failed = false;
    } catch {
      failed = true;
    } finally {
      busy = false;
      retry.disabled = false;
      render();
    }
  }

  retry.onclick = refresh;
  render();
  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, refreshMs);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) return;
    render();
    if (Date.now() - checked >= refreshMs) refresh();
  });
})();
