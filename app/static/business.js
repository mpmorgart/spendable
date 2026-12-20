/* Business settings: live preview of the brand color.
   Colors are set through the CSSOM, which the Content-Security-Policy allows (inline styles are not). */
(() => {
  const form = document.querySelector('.biz-settings');
  const preview = document.getElementById('brand-preview');
  if (!form || !preview) return;
  const custom = form.querySelector('[data-custom-color]');

  const rgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255);
  const lum = (h) => {
    const [r, g, b] = rgb(h).map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const contrast = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
  const toHex = (v) => '#' + v.map((c) => Math.round(Math.max(0, Math.min(1, c)) * 255).toString(16).padStart(2, '0')).join('');
  const mix = (a, b, t) => toHex(rgb(a).map((x, i) => x + (rgb(b)[i] - x) * t));
  const dark = matchMedia('(prefers-color-scheme: dark)');

  function current() {
    const picked = form.querySelector('input[name=color]:checked');
    if (!picked) return null;
    return picked.value === 'custom' ? custom.value : picked.value;
  }

  function paint() {
    const c = current();
    if (!c || !/^#[0-9a-f]{6}$/i.test(c)) return;
    const bg = dark.matches ? '#141b1e' : '#f2f6f7';
    let ink = c;
    for (let t = 0; contrast(ink, bg) < 4.5 && t < 1; t += 0.04) ink = mix(c, dark.matches ? '#ffffff' : '#000000', t);
    const text = contrast('#ffffff', c) >= 4.5 || contrast('#ffffff', c) >= contrast('#0f172a', c) ? '#ffffff' : '#0f172a';
    preview.style.setProperty('--pv', c);
    preview.style.setProperty('--pv-text', text);
    preview.style.setProperty('--pv-ink', ink);
  }

  form.addEventListener('change', paint);
  custom?.addEventListener('input', () => {
    const r = form.querySelector('input[name=color][value=custom]');
    if (r) r.checked = true;
    paint();
  });
  dark.addEventListener?.('change', paint);
  paint();
})();
