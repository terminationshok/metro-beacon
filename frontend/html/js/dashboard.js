
  (async () => {
    const root = document.getElementById('bay-events');
    if (location.protocol !== 'file:') await loadDashboard(root);
    root.querySelectorAll('.event').forEach(tile => {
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
        (showBack ? close : open).focus();
      }
      open.addEventListener('click', () => flip(true));
      close.addEventListener('click', () => flip(false));
      tile.addEventListener('keydown', e => { if (e.key === 'Escape' && tile.classList.contains('is-flipped')) flip(false); });
    });

    const observer = new ResizeObserver(entries => {
      for (const { target: tile } of entries) {
        const { clientWidth: w, clientHeight: h } = tile;
        tile.style.setProperty('--photo-width', Math.max(w, h * 1.5) + 'px');
        tile.style.setProperty('--photo-height', Math.max(h, w / 1.5) + 'px');
      }
    });
    root.querySelectorAll('.event').forEach(tile => observer.observe(tile));
  })();
