(() => {
  const root = document.getElementById('bay-events');
  const menu = root.querySelector('.site-menu');
  if (menu) {
    document.addEventListener('click', event => {
      if (!menu.contains(event.target)) menu.open = false;
    });
    menu.addEventListener('keydown', event => {
      if (event.key === 'Escape' && menu.open) {
        menu.open = false;
        menu.querySelector('summary').focus();
      }
    });
  }
  const observer = new ResizeObserver(entries => {
    for (const { target: tile } of entries) {
      const { clientWidth: w, clientHeight: h } = tile;
      tile.style.setProperty('--photo-width', Math.max(w, h * 1.5) + 'px');
      tile.style.setProperty('--photo-height', Math.max(h, w / 1.5) + 'px');
    }
  });

  function bindTile(tile) {
    const front = tile.querySelector('.front');
    const back = tile.querySelector('.back');
    const open = front.querySelector('.detail-action');
    const close = back.querySelector('.return');
    function flip(showBack) {
      tile.classList.toggle('is-flipped', showBack);
      front.inert = showBack;
      back.inert = !showBack;
      front.setAttribute('aria-hidden', String(showBack));
      back.setAttribute('aria-hidden', String(!showBack));
      (showBack ? close : open).focus({ preventScroll: true });
    }
    open.addEventListener('click', () => flip(true));
    close.addEventListener('click', () => flip(false));
    tile.addEventListener('keydown', e => {
      if (e.key === 'Escape' && tile.classList.contains('is-flipped')) flip(false);
    });
    observer.observe(tile);
  }

  if (location.protocol === 'file:') root.querySelectorAll('.event').forEach(bindTile);
  else loadDashboard(root, bindTile, tile => observer.unobserve(tile));
})();
