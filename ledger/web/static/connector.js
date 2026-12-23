// The consent page of a connector (ledger/web/connector.html). Posts Allow or Deny to /oauth/allow with the
// session's write token, then sends the browser to the address the server answers with (back to the app).
(function () {
  const box = document.getElementById('connector');
  if (!box || box.hidden) return;
  const status = document.getElementById('connector-status');
  const buttons = box.querySelectorAll('button');

  async function answer(allow) {
    buttons.forEach(b => { b.disabled = true; });
    status.hidden = false;
    status.textContent = allow ? 'Allowing…' : 'Saying no…';
    try {
      const r = await fetch('/oauth/allow', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-Ledger-Token': box.dataset.token },
        body: JSON.stringify({ request: JSON.parse(box.dataset.request), allow: allow }),
      });
      const body = await r.json();
      if (r.ok && body.redirect) {
        status.textContent = 'Going back…';
        window.location.assign(body.redirect);
        return;
      }
      status.textContent = body.error || 'That did not work. Reload the page and try again.';
    } catch (e) {
      status.textContent = 'That did not work. Check the connection and try again.';
    }
    buttons.forEach(b => { b.disabled = false; });
  }

  document.getElementById('connector-allow').addEventListener('click', () => answer(true));
  document.getElementById('connector-deny').addEventListener('click', () => answer(false));
})();
