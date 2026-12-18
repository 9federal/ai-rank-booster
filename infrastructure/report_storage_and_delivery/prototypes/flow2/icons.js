const mark = `<svg aria-hidden="true" viewBox="0 0 36 36" class="mark">
  <path fill="currentColor" fill-rule="evenodd" d="M18 1 35 10 18 19 1 10ZM13.6 10a4.4 2.55 0 1 0 8.8 0 4.4 2.55 0 1 0-8.8 0"/>
  <path fill="currentColor" opacity=".8" d="M1 18 5.5 15.6 18 22.2 30.5 15.6 35 18 18 27Z"/>
  <path fill="currentColor" opacity=".6" d="M1 26 5.5 23.6 18 30.2 30.5 23.6 35 26 18 35Z"/>
</svg>`;

function service(index) {
  const shape = [
    Array.from({length:6}, (_, i) => `<path transform="rotate(${60*i} 16 16)" d="M16 11.6 22 15v7.5a7.25 7.25 0 0 1-13.55 3.6" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>`).join(''),
    '<path d="M26.6 8.1A13 13 0 0 0 5 22.9l-3.1 6.7 12.5-13-7.9 5A10 10 0 0 1 24.7 10zm-21 16A13 13 0 0 0 27 9.1l3.1-6.7-12.5 13 7.9-5A10 10 0 0 1 7.3 22z" fill="currentColor"/><path d="M10 22 32 0 22 16Z" fill="currentColor"/>',
    '<g fill="none" stroke-width="5.6"><path stroke="#e64638" d="M5 10.4A12.35 12.35 0 0 1 24.6 7"/><path stroke="#f8b818" d="M5 21.6a12.35 12.35 0 0 1 0-11.2"/><path stroke="#36a557" d="M24.4 25a12.35 12.35 0 0 1-19.4-3.4"/><path stroke="#4684ec" d="M22.8 26.2q5.3-3.4 5.1-10H16"/></g>'
  ][index];
  return `<svg class="provider" viewBox="0 0 32 32" aria-hidden="true">${shape}</svg>`;
}

const signs = {
  flow: 'M3 5h3c6 0 6 14 12 14h3M3 19h3c6 0 6-14 12-14h3M3 12h18',
  read: 'M3 4h18v13H9l-6 4zM7 9h10M7 12.5h6',
  edit: 'M14 5l5 5M4 20l5-1L21 7a2.1 2.1 0 0 0 0-3l-1-1a2.1 2.1 0 0 0-3 0L5 15zM13 20h8',
  info: 'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM12 11v5m0-9v.25',
  down: 'M6 9l6 6 6-6',
  right: 'M9 6l6 6-6 6',
  left: 'M15 6l-6 6 6 6',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
  up: 'M5 19 19 5M7 5h12v12',
  close: 'M6 6l12 12M6 18 18 6',
  check: 'M4 12l5 5L20 6',
  site: 'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM2 12h20M12 2C6 7 6 17 12 22 18 17 18 7 12 2Z',
  replay: 'M3 10a9 9 0 1 1 1 7M3 4v6h6M12 7v5l3 2',
  search: 'M17.5 10.5a7 7 0 1 1-14 0 7 7 0 0 1 14 0ZM16 16l5 5',
  list: 'M4 6h1m4 0h11M4 12h1m4 0h11M4 18h1m4 0h11',
  source: 'M9 15l6-6m-2-3 2-2a4 4 0 0 1 6 6l-4 4a4 4 0 0 1-5 0M11 18l-2 2a4 4 0 0 1-6-6l4-4a4 4 0 0 1 5 0',
  filter: 'M3 6h8m4 0h6M3 18h4m4 0h10M11 4v4h4V4zM7 16v4h4v-4z',
};
function icon(key) {
  return '<svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="' + signs[key] + '"/></svg>';
}
