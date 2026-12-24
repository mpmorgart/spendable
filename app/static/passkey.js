/* Passkeys: "Sign in with Face ID", the keyboard's passkey suggestion, and adding a passkey on Account. */
(function () {
  'use strict';
  const $ = (s) => document.querySelector(s);
  const supported = !!(window.PublicKeyCredential && navigator.credentials);
  const ua = navigator.userAgent;
  const apple = /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
  const mac = /Macintosh/.test(ua) && !apple;

  // ---- base64url <-> bytes
  function toBuf(s) {
    s = s.replace(/-/g, '+').replace(/_/g, '/');
    while (s.length % 4) s += '=';
    const bin = atob(s);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out.buffer;
  }
  function fromBuf(buf) {
    const bytes = new Uint8Array(buf);
    let bin = '';
    for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }
  const descs = (list) => (list || []).map((c) => Object.assign({}, c, { id: toBuf(c.id) }));

  function credentialJSON(cred) {
    const r = cred.response;
    const out = {
      id: cred.id, rawId: fromBuf(cred.rawId), type: cred.type,
      clientExtensionResults: cred.getClientExtensionResults ? cred.getClientExtensionResults() : {},
      response: { clientDataJSON: fromBuf(r.clientDataJSON) },
    };
    if (cred.authenticatorAttachment) out.authenticatorAttachment = cred.authenticatorAttachment;
    if (r.attestationObject) {
      out.response.attestationObject = fromBuf(r.attestationObject);
      if (r.getTransports) out.response.transports = r.getTransports();
    } else {
      out.response.authenticatorData = fromBuf(r.authenticatorData);
      out.response.signature = fromBuf(r.signature);
      if (r.userHandle) out.response.userHandle = fromBuf(r.userHandle);
    }
    return JSON.stringify(out);
  }

  async function post(url, data) {
    let res;
    try {
      res = await fetch(url, { method: 'POST', body: new URLSearchParams(data), credentials: 'same-origin',
                               headers: { Accept: 'application/json' } });
    } catch (e) {
      throw new Error("Couldn't reach the server. Check your connection and try again.");
    }
    const json = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(json.error || 'That didn’t work. Try again.');
    return json;
  }

  function why(err) {
    if (err && err.name === 'NotAllowedError') return 'Cancelled, or it took too long. Try again.';
    if (err && err.name === 'InvalidStateError') return 'This device already has a passkey here.';
    if (err && err.name === 'SecurityError') return 'Passkeys only work at this site’s secure (https) address.';
    return (err && err.message) || 'That didn’t work. Try again.';
  }

  // ---- sign in
  const signin = $('#passkey-signin');
  if (signin) {
    const msg = $('#passkey-msg');
    const csrf = () => ($('input[name=csrf_token]') || {}).value || '';
    let pending = null;   // the keyboard-suggestion request, cancelled when the button is used

    async function run(mediation) {
      const ctl = new AbortController();
      const opts = await post('/login/passkey/options', { csrf_token: csrf() });
      opts.challenge = toBuf(opts.challenge);
      opts.allowCredentials = descs(opts.allowCredentials);
      const req = { publicKey: opts, signal: ctl.signal };
      if (mediation) req.mediation = mediation;
      if (mediation === 'conditional') pending = ctl;
      const cred = await navigator.credentials.get(req);
      if (!cred) return;
      signin.disabled = true;
      const done = await post('/login/passkey', { csrf_token: csrf(), credential: credentialJSON(cred) });
      location.replace(done.redirect || '/');
    }

    if (supported) {
      signin.hidden = false;
      const wrap = $('#passkey-or');
      if (wrap) wrap.hidden = false;
      const label = $('#passkey-label');
      if (label) label.textContent = apple ? 'Sign in with Face ID' : mac ? 'Sign in with Touch ID or passkey' : 'Sign in with a passkey';
      signin.addEventListener('click', async () => {
        if (pending) { pending.abort(); pending = null; }
        msg.textContent = '';
        try { await run(null); } catch (e) { signin.disabled = false; msg.textContent = why(e); }
      });
      if (PublicKeyCredential.isConditionalMediationAvailable) {
        PublicKeyCredential.isConditionalMediationAvailable().then((ok) => {
          // Runs quietly in the background: its errors never show (the button reports its own).
          if (ok) run('conditional').catch(() => {});
        });
      }
    }
  }

  // ---- add a passkey (Account)
  const add = $('#passkey-add');
  if (add) {
    if (!supported) { const n = $('#passkey-unsupported'); if (n) n.hidden = false; return; }
    add.hidden = false;
    const name = add.querySelector('input[name=name]');
    if (name && !name.value) name.value = /iPhone/.test(ua) ? 'iPhone' : /iPad/.test(ua) || apple ? 'iPad' : mac ? 'Mac' : 'This device';
    const msg = $('#passkey-add-msg');
    add.addEventListener('submit', async (e) => {
      e.preventDefault();
      const btn = add.querySelector('button[type=submit]');
      btn.disabled = true; msg.textContent = '';
      const csrf = add.querySelector('input[name=csrf_token]').value;
      try {
        const opts = await post('/account/passkeys/options', { csrf_token: csrf, password: add.querySelector('input[name=password]').value });
        opts.challenge = toBuf(opts.challenge);
        opts.user.id = toBuf(opts.user.id);
        opts.excludeCredentials = descs(opts.excludeCredentials);
        const cred = await navigator.credentials.create({ publicKey: opts });
        const done = await post('/account/passkeys', { csrf_token: csrf, name: name.value, credential: credentialJSON(cred) });
        location.replace(done.redirect || '/account');
      } catch (err) {
        btn.disabled = false;
        msg.textContent = why(err);
      }
    });
  }
})();
