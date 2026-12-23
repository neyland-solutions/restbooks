// Firm settings: what belongs to the firm, not to one client. For now the firm's logo, shown in the top left corner
// of every page (GET /api/firm/logo; set_firm_logo and remove_firm_logo, the tools of the same names).

import { api } from '/static/api.js';
import { h, add, fill, card, pageHeader, button, toast, load, confirmDialog, fmtDateTime } from '/static/ui.js';
import { setLogo } from '/static/app.js';

export const title = 'Firm settings';

const TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'];
const MAX_BYTES = 2 * 1024 * 1024;

const readAsDataUrl = (file) => new Promise((resolve, reject) => {
  const r = new FileReader();
  r.onload = () => resolve(r.result);
  r.onerror = () => reject(new Error('The file could not be read.'));
  r.readAsDataURL(file);
});

export async function render(el, ctx) {
  const s = ctx.session;
  const logoBody = h('div');

  function drawLogo() {
    return load(logoBody, () => api.get('/api/firm/logo', { info: 1 }), (info) => {
      const firm = (s.firm || '').trim();
      const shown = h('div', { class: 'logo-now' },
        info && s.logo
          ? h('img', { src: `/api/firm/logo?v=${s.logo}`, alt: `${firm} logo` })
          : h('span', { class: 'logo-letter' }, (firm.charAt(0) || 'R').toUpperCase()));
      const file = h('input', { type: 'file', accept: TYPES.join(','), hidden: true, 'aria-label': 'Logo image file' });
      const upload = button(info ? 'Replace logo' : 'Upload logo', { kind: 'primary', onClick: () => file.click() });
      file.addEventListener('change', async () => {
        const f = file.files[0];
        file.value = '';
        if (!f) return;
        if (!TYPES.includes(f.type)) { toast('The logo must be a PNG, JPEG, GIF or WebP image.', { kind: 'error' }); return; }
        if (f.size > MAX_BYTES) { toast(`The logo is ${(f.size / 1048576).toFixed(2)} MB; it can be 2 MB at most.`, { kind: 'error' }); return; }
        upload.disabled = true;
        try {
          await api.post('/api/firm/logo', { data: await readAsDataUrl(f), dry_run: false });
          const now = await api.get('/api/session');
          setLogo(now.logo);
          toast('Logo saved.');
          drawLogo();
        } catch (e) {
          toast(e.message, { kind: 'error' });
          upload.disabled = false;
        }
      });
      const remove = info && button('Remove', {
        onClick: async () => {
          const ok = await confirmDialog({ title: 'Remove the logo?', message: "The corner will show the firm's first letter again.", confirmLabel: 'Remove', danger: true });
          if (!ok) return;
          try {
            await api.post('/api/firm/logo/remove', { dry_run: false });
            setLogo(null);
            toast('Logo removed.');
            drawLogo();
          } catch (e) { toast(e.message, { kind: 'error' }); }
        },
      });
      add(logoBody, h('div', { class: 'logo-row' }, shown,
        h('div', { class: 'logo-side' },
          h('p', null, 'Shown in the top left corner of every page. PNG, JPEG, GIF or WebP, 2 MB at most. A square logo looks best.'),
          info ? h('p', { class: 'muted small' }, `Set ${fmtDateTime(info.updated_at)} by ${info.updated_by}, ${Math.max(1, Math.round(info.size / 1024))} KB.`)
            : h('p', { class: 'muted small' }, "No logo yet: the corner shows the firm's first letter."),
          h('div', { class: 'logo-actions' }, file, upload, remove))));
    });
  }

  fill(el, pageHeader({ title: 'Firm settings', subtitle: s.firm }),
    h('div', { class: 'dash' }, card('Firm logo', logoBody, { class: 'span-8' })));
  drawLogo();
}
