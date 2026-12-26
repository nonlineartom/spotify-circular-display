'use strict';

const symbols = {
  player:
    '<circle cx="12" cy="12" r="9.2"/><circle cx="12" cy="12" r="3"/><path d="M6 11a6.4 6.4 0 0 1 5-5m7 7a6.4 6.4 0 0 1-5 5"/>',
  play: '<path d="M6 4.8a1.3 1.3 0 0 1 2-1.2l12 7.2a1.4 1.4 0 0 1 0 2.4L8 20.4a1.3 1.3 0 0 1-2-1.2Z" fill="currentColor" stroke="none"/>',
  pause:
    '<path fill="currentColor" stroke="none" d="M5 4a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1zm9 0a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1h-3a1 1 0 0 1-1-1z"/>',
  skip: '<path d="M3 5a1 1 0 0 1 1.55-.9l11.3 7.02a1.03 1.03 0 0 1 0 1.76L4.55 19.9A1 1 0 0 1 3 19Zm14.6-.2c0-.54.45-1 .99-1h1.45c.55 0 .96.46.96 1v14.4c0 .54-.41 1-.96 1h-1.45c-.54 0-.99-.46-.99-1Z" stroke="none" fill="currentColor"/>',
  records: '<path d="M3.5 3.5v17m4-17v17m4-17v17m3.5-17 5.5 16.6" stroke-width="2.2"/>',
  menu: '<path d="M3 5.8h18M3 12h18M3 18.2h18" stroke-width="2.1"/>',
  search: '<circle cx="10.6" cy="10.6" r="7.2"/><path d="m16 16 5.2 5.2"/>',
  levels:
    '<path d="M3 6h5m4 0h9M3 12h10m4 0h4M3 18h3m4 0h11"/><circle cx="10" cy="6" r="2"/><circle cx="15" cy="12" r="2"/><circle cx="8" cy="18" r="2"/>',
  tracks:
    '<path d="M8.8 5.5H21M8.8 12H21M8.8 18.5H21m-18-13h.8M3 12h.8M3 18.5h.8" stroke-width="2.15"/>',
  volume: '<path d="M3 9h4l5-4v14l-5-4H3Zm12.5 0a4.5 4.5 0 0 1 0 6M18 5.3a8.7 8.7 0 0 1 0 13.4"/>',
  stack: '<path d="m2.5 8 9.5-5L21.5 8 12 13zm.1 4.5 9.4 5 9.4-5m-18.8 4.4 9.4 5 9.4-5"/>',
  clock: '<circle cx="12" cy="12" r="9.4"/><path d="M12 6.2v6l4 2.2"/>',
  timer:
    '<path d="M3.9 7V3.5m16.2 3.6V3.5M7 2h10M7 22h10M6 2v3.3c0 4.4 12 9.1 12 13.5v3.1M18 2v3.3c0 4.4-12 9.1-12 13.5v3.1"/>',
  plus: '<path d="M4.5 12h15M12 4.5v15"/>',
  minus: '<path d="M4.5 12h15"/>',
  grid: '<g fill="currentColor" stroke="none"><rect x="3" y="3" width="7.8" height="7.8" rx="1"/><rect x="13.2" y="3" width="7.8" height="7.8" rx="1"/><rect x="3" y="13.2" width="7.8" height="7.8" rx="1"/><rect x="13.2" y="13.2" width="7.8" height="7.8" rx="1"/></g>',
  back: '<path d="m14.5 5-7 7 7 7"/>',
  arrow: '<path d="M3 12h17m-7-7 7 7-7 7"/>',
  down: '<path d="m5 9 7 7 7-7"/>',
  close: '<path d="m5.6 5.6 12.8 12.8m0-12.8L5.6 18.4"/>',
  ok: '<path d="m4 12 5.2 5.2L20 6.4" stroke-width="2.2"/>',
  light:
    '<circle cx="12" cy="12" r="5"/><path d="M12 1.5v2m0 17v2M1.5 12h2m17 0h2M4.6 4.6 6 6m12 12 1.4 1.4m0-14.8L18 6M6 18l-1.4 1.4"/>',
  bulb: '<path d="M9 18h6c0-4 3.8-4.2 3.8-9a6.8 6.8 0 1 0-13.6 0C5.2 13.8 9 14 9 18zm.7 3.1h4.6"/>',
  moon: '<path d="M20.8 14.2A9.1 9.1 0 0 1 9.8 3.1a9.1 9.1 0 1 0 11 11.1Z"/>',
  info: '<circle cx="12" cy="12" r="9.4"/><path d="M12 11v5m0-9v.3" stroke-width="2.1"/>',
  reset: '<path d="M3.4 4v5.5H9M3.5 9A8.8 8.8 0 1 1 5 17.5"/>',
  erase: '<path d="M9 5h12v14H9l-7-7Z"/><path d="m12 9.4 5.2 5.2m0-5.2L12 14.6"/>',
  home: '<path d="m3 10 9-7 9 7v11h-6v-7H9v7H3Z"/>',
  person: '<circle cx="12" cy="7.6" r="4.5"/><path d="M4 20.5a8 7 0 0 1 16 0"/>',
  screen: '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M12 17v3m-4 0h8"/>',
  picture:
    '<path d="M21 15V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-4l-5.6-5.6L4 20.6"/><circle cx="8.4" cy="8.4" r="1.7"/>',
  edit: '<path d="M4 20l5-.8L21 7.1l-4.1-4.2L5 15zM14.3 5.8l4 4"/>',
  shuffle:
    '<path d="M3 6h2c5.5 0 7.5 12 13 12h3m-4-4 4 4-4 4M3 18h2c2 0 3.5-1.6 5-3.4m4-5.2C15.4 7.6 16 6 19 6h2m-4-4 4 4-4 4"/>',
  mark: '<circle cx="12" cy="12" r="10.9" fill="currentColor" stroke="none"/><g stroke="var(--mark-paper,#eae7dd)" stroke-width="1.15"><path d="M3.9 12A8.1 8.1 0 0 1 12 3.9M6.65 12A5.35 5.35 0 0 1 12 6.65M20.1 12a8.1 8.1 0 0 1-8.1 8.1M17.35 12A5.35 5.35 0 0 1 12 17.35"/></g><circle cx="12" cy="12" r="3" fill="#ff5a28" stroke="none"/><circle cx="12" cy="12" r=".83" fill="#171714" stroke="none"/>',
  expand: '<path d="M9 3H3v6m12-6h6v6M3 15v6h6m12-6v6h-6"/>',
  wave: '<path d="M3 14v-4m4.5 9V5M12 16V8m4.5 13V3M21 15V9" stroke-width="2.3"/>',
  pin: '<path d="M19.5 10c0 5.8-7.5 12-7.5 12s-7.5-6.2-7.5-12a7.5 7.5 0 1 1 15 0Z"/><circle cx="12" cy="10" r="2.6"/>',
};
function ico(name, extra = '') {
  let shape = symbols[name];
  if (name === 'prev') shape = '<g transform="translate(24 0) scale(-1 1)">' + symbols.skip + '</g>';
  if (name === 'next') shape = '<g transform="translate(24 0) scale(-1 1)">' + symbols.back + '</g>';
  if (name === 'up') shape = '<g transform="translate(0 24) scale(1 -1)">' + symbols.down + '</g>';
  return (
    '<svg class="ico ' +
    extra +
    '" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">' +
    shape +
    '</svg>'
  );
}
