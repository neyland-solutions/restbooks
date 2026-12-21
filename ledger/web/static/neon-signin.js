/* The sign-in page of the hosted app (LEDGER_NEON_AUTH_URL). Runs "Sign in with Google" and the two small
 * forms for signing in with a code sent by email. Ported from practice management, written by hand.
 *
 * Neon's own client (window.NeonAuth, from neon-auth.bundle.js) does the talking to Neon Auth: the trip to
 * Google and the session verifier on the way back, sending and checking the emailed code, and fetching
 * the token. Nothing of that is redone here.
 *
 *   Google   1. Click: signIn.social sends the browser to Google, to come back to this page.
 *            2. Back here (the address carries neon_auth_session_verifier): go to "then".
 *   Code     1. Email, "Email me a code": emailOtp.sendVerificationOtp. Neon Auth sends the code.
 *            2. Code, "Sign in": signIn.emailOtp. Neon Auth checks it and counts wrong tries.
 *   Then     3. Get the Neon Auth session and its JWT.
 *            4. Sign out of Neon Auth. Its session has done its job; ours carries on from here.
 *            5. POST the JWT to /auth/neon. The server checks it and starts our session.
 *
 * A Neon Auth session found lying about is never used on its own: a token is only handed in straight
 * after Google or a right code. Otherwise our session limits would mean nothing.
 *
 * Nothing on this page says whether an address belongs to a staff member: asking for a code always gets
 * the same answer, here and from Neon Auth.
 */
(function () {
  "use strict";
  var box = document.getElementById("neon-signin");
  if (!box) return;
  var button = document.getElementById("neon-google");
  var status = document.getElementById("neon-status");
  var next = box.dataset.next || "/";
  var sendForm = document.getElementById("neon-code-send");
  var checkForm = document.getElementById("neon-code-check");
  var emailBox = document.getElementById("neon-email");
  var codeBox = document.getElementById("neon-code");
  var TRY_AGAIN = "Sign-in did not complete. Try again.";
  var UNREACHABLE = "The sign-in service could not be reached. Try again in a minute.";
  var SENT = "If that address can sign in here, a code is on its way to it. It can take a minute. The code works for a few minutes.";
  var WRONG_CODE = "That code is not right. Check the email and try again.";
  var OLD_CODE = "That code has run out. Ask for a new one.";
  var LOCKED_CODE = "Too many wrong tries with that code. Ask for a new one.";
  var SLOW_DOWN = "Too many tries. Wait a minute, then try again.";
  var sentTo = "";

  function say(text) { status.textContent = text; status.hidden = !text; }
  function busy(on) {
    var all = box.querySelectorAll("button");
    for (var i = 0; i < all.length; i++) all[i].disabled = on;
  }
  function stop(text) { busy(false); say(text); document.body.classList.remove("returning"); }

  if (!window.NeonAuth) { button.disabled = true; say("Sign-in could not load. Reload the page."); return; }
  var client = window.NeonAuth.createAuthClient(box.dataset.authUrl);
  var query = new URLSearchParams(window.location.search);
  var back = query.has("neon_auth_session_verifier");     // read now: the client takes it out of the address

  async function leaveNeon() {
    try { await client.signOut(); } catch (e) { /* nothing to sign out of, or unreachable */ }
  }

  async function token() {
    var got = await client.getSession();
    var session = got && got.data && got.data.session;
    if (!session) return null;
    if (session.token) return session.token;
    var made = await client.token();
    return (made && made.data && made.data.token) || null;
  }

  // Steps 3 to 5: Neon Auth says who it is; our server decides whether that gets a session.
  async function finish() {
    busy(true);
    say("Signing you in...");
    var jwt = null;
    try { jwt = await token(); } catch (e) { jwt = null; }
    if (!jwt) { await leaveNeon(); return stop(TRY_AGAIN); }
    await leaveNeon();
    var answer;
    try {
      answer = await fetch("/auth/neon", {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: jwt, next: next })
      });
    } catch (e) { return stop(TRY_AGAIN); }
    var said = null;
    try { said = await answer.json(); } catch (e) { said = null; }
    if (answer.ok) {
      window.location.replace(said && typeof said.next === "string" && said.next.charAt(0) === "/" ? said.next : "/");
      return;
    }
    // Refused, with one sentence. The page stays as it is, ready for another try.
    stop(said && typeof said.message === "string" ? said.message : TRY_AGAIN);
  }

  button.addEventListener("click", async function () {
    busy(true);
    say("Going to Google...");
    var here = box.dataset.baseUrl + "/login" + (next === "/" ? "" : "?next=" + encodeURIComponent(next));
    try {
      var went = await client.signIn.social({ provider: "google", callbackURL: here });
      if (went && went.error) stop(UNREACHABLE);     // otherwise the browser is on its way to Google
    } catch (e) { stop(UNREACHABLE); }
  });

  // ---- a code by email

  // What Neon Auth said about a code or a request for one, as a sentence for the person.
  function why(e, fallback) {
    var inner = (e && e.error) || {};
    var status = (e && e.status) || inner.status;
    var code = String(inner.code || (e && e.code) || "").toUpperCase();
    if (status === 429) return SLOW_DOWN;
    if (code === "TOO_MANY_ATTEMPTS") return LOCKED_CODE;
    if (code === "OTP_EXPIRED") return OLD_CODE;
    if (code === "INVALID_OTP" || code === "OTP_NOT_FOUND") return WRONG_CODE;
    if (status >= 400 && status < 500) return fallback;
    return UNREACHABLE;
  }

  // Neon's client answers {data, error} for some failures and throws for others; both end up here.
  async function ask(call) {
    try {
      var got = await call();
      return got && got.error ? { error: got.error } : { data: got && got.data };
    } catch (e) { return { error: e || {} }; }
  }

  function showStep(checking) {
    sendForm.hidden = checking;
    checkForm.hidden = !checking;
    (checking ? codeBox : emailBox).focus();
  }

  sendForm.addEventListener("submit", async function (e) {
    e.preventDefault();
    var email = emailBox.value.trim();
    if (!email || !emailBox.checkValidity()) { say("Type your email address first."); emailBox.focus(); return; }
    busy(true);
    say("Sending...");
    var sent = await ask(function () { return client.emailOtp.sendVerificationOtp({ email: email, type: "sign-in" }); });
    if (sent.error) return stop(why(sent.error, "That does not look like an email address."));
    sentTo = email;
    codeBox.value = "";
    stop(SENT);
    showStep(true);
  });

  checkForm.addEventListener("submit", async function (e) {
    e.preventDefault();
    var code = codeBox.value.replace(/\s+/g, "");
    if (!code) { say("Type the code from the email."); codeBox.focus(); return; }
    busy(true);
    say("Checking the code...");
    var signed = await ask(function () { return client.signIn.emailOtp({ email: sentTo, otp: code }); });
    if (signed.error) {
      var text = why(signed.error, WRONG_CODE);
      stop(text);
      if (text === OLD_CODE || text === LOCKED_CODE) { showStep(false); } else { codeBox.select(); }
      return;
    }
    finish();
  });

  document.getElementById("neon-code-back").addEventListener("click", function () { say(""); showStep(false); });

  sendForm.hidden = false;      // the forms only show once this script can run them

  // Coming back to this page with the browser's Back button: the button works again.
  window.addEventListener("pageshow", function (e) { if (e.persisted) stop(""); });

  if (back) finish();
  else if (query.has("error")) { say(TRY_AGAIN); leaveNeon(); }
  else if (box.dataset.signedOut) leaveNeon();      // signed out of this site: out of Neon Auth too
})();
