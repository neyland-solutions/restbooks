// The page a bank link opens on (ledger/web/bank_link.html). Asks this server for a Plaid address made now, for this
// signed-in person, and goes there.
(function () {
  const box = document.getElementById('bank-link');
  if (!box || box.hidden) return;
  const status = document.getElementById('bank-link-status');
  const go = document.getElementById('bank-link-open');

  go.addEventListener('click', async () => {
    go.disabled = true;
    status.hidden = false;
    status.textContent = 'Opening Plaid…';
    try {
      const r = await fetch(box.dataset.action, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-Ledger-Token': box.dataset.token },
        body: JSON.stringify({ dry_run: false }),
      });
      const body = await r.json();
      if (r.ok && body.result && body.result.url) {
        window.location.assign(body.result.url);
        return;
      }
      if (r.ok && body.result && body.result.finished) {
        status.textContent = 'This is already done: the bank is connected.';
        return;
      }
      if (body.signed_out || body.mfa_needed) {
        window.location.reload();       // the sign-in or code page, and back here afterwards
        return;
      }
      status.textContent = body.error || 'That did not work. Reload the page and try again.';
    } catch (e) {
      status.textContent = 'That did not work. Check the connection and try again.';
    }
    go.disabled = false;
  });
})();
