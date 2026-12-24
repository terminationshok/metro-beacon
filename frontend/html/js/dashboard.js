
  (() => {
    const root = document.getElementById('bay-events');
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
  })();


(()=>{const tiles=document.querySelectorAll('#bay-events .event');const fit=(tile)=>{const {clientWidth:w,clientHeight:h}=tile;const ratio=1.5;tile.style.setProperty('--photo-width',Math.max(w,h*ratio)+'px');tile.style.setProperty('--photo-height',Math.max(h,w/ratio)+'px')};const observer=new ResizeObserver(entries=>entries.forEach(e=>fit(e.target)));tiles.forEach(tile=>{fit(tile);observer.observe(tile)})})();
