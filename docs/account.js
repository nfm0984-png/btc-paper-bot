/* Kalshi BTC account tracker (read-only display). Data: docs/live.json, AES-GCM encrypted with the same
   passcode gate as Noel's other dashboards (docs/live_gate.json). Nothing here can place an order. */
(function () {
  var LS_KEY = "kalshi-scanner-gate"; // shared with the other scanners on this origin, so an unlocked phone opens automatically
  var KEY = null;
  function hx(h) { var o = new Uint8Array(h.length / 2); for (var i = 0; i < o.length; i++) o[i] = parseInt(h.substr(i * 2, 2), 16); return o; }
  function toHex(b) { return Array.from(new Uint8Array(b)).map(function (x) { return (x + 256).toString(16).slice(-2); }).join(""); }
  function b64(s) { var bin = atob(s), u = new Uint8Array(bin.length); for (var i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i); return u; }
  function tob64(buf) { var u = new Uint8Array(buf), s = ""; for (var i = 0; i < u.length; i++) s += String.fromCharCode(u[i]); return btoa(s); }
  function cat(a, b) { var o = new Uint8Array(a.length + b.length); o.set(a); o.set(b, a.length); return o; }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function usd(n) { if (n == null || isNaN(n)) return "—"; return (n < 0 ? "-$" : "$") + Math.abs(n).toFixed(2); }
  function sgn(n) { if (n == null || isNaN(n)) return "—"; return (n > 0 ? "+" : n < 0 ? "-" : "") + "$" + Math.abs(n).toFixed(2); }
  function cls(n) { return n > 0 ? "pos" : n < 0 ? "neg" : ""; }
  function pt(iso) { if (!iso) return "—"; try { return new Intl.DateTimeFormat("en-US", { timeZone: "America/Los_Angeles", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }).format(new Date(iso)) + " PT"; } catch (e) { return iso; } }
  function win(tk) { var m = /KXBTC15M-(\d\d)([A-Z]{3})(\d\d)(\d\d)(\d\d)/.exec(tk || ""); if (!m) return tk; var h = (+m[4] + 21) % 24; return m[2].charAt(0) + m[2].slice(1).toLowerCase() + " " + (+m[3]) + " · 15-min to " + (h % 12 || 12) + ":" + m[5] + (h >= 12 ? " PM" : " AM") + " PT"; }

  async function fetchJson(p) { var r = await fetch(p + "?t=" + Date.now(), { cache: "no-store" }); if (!r.ok) throw new Error(p + " " + r.status); return r.json(); }
  async function decrypt(raw, key) {
    var plain = await crypto.subtle.decrypt({ name: "AES-GCM", iv: b64(raw.iv) }, key, cat(b64(raw.ct), b64(raw.tag)));
    return JSON.parse(new TextDecoder().decode(plain));
  }
  async function keyFromCode(code, gate) {
    var dig = await crypto.subtle.digest("SHA-256", cat(cat(hx(gate.salt), new Uint8Array([0])), new TextEncoder().encode(code)));
    if (toHex(dig) !== gate.hash) throw new Error("That passcode is incorrect.");
    var base = await crypto.subtle.importKey("raw", new TextEncoder().encode(code), "PBKDF2", false, ["deriveKey"]);
    var k = await crypto.subtle.deriveKey({ name: "PBKDF2", salt: hx(gate.salt), iterations: gate.iters || 100000, hash: "SHA-256" }, base, { name: "AES-GCM", length: 256 }, true, ["decrypt"]);
    try { localStorage.setItem(LS_KEY, JSON.stringify({ h: gate.hash, k: tob64(await crypto.subtle.exportKey("raw", k)) })); } catch (e) {}
    return k;
  }

  function lockView(el, gate, raw) {
    el.innerHTML = '<article class="card"><div class="card-kicker">Kalshi account</div><div class="card-title">Locked</div>' +
      '<p class="note">Enter your scanner passcode to see your real balance and trades.</p>' +
      '<form id="acct-lock" class="acct-lock"><input id="acct-code" type="password" autocomplete="current-password" placeholder="Passcode" aria-label="Passcode"><button type="submit" class="cta">Unlock</button></form><div id="acct-err" class="note neg"></div></article>';
    el.querySelector("#acct-lock").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      var c = el.querySelector("#acct-code").value; el.querySelector("#acct-code").value = "";
      try { KEY = await keyFromCode(c, gate); render(el, await decrypt(raw, KEY)); }
      catch (e) { el.querySelector("#acct-err").textContent = e.message || "That passcode is incorrect."; }
    });
  }

  function tile(l, v, sub, c) { return '<div class="stat"><div class="lbl">' + l + '</div><div class="val ' + (c || "") + '">' + v + '</div><div class="sub">' + (sub || "") + "</div></div>"; }

  function render(el, d) {
    var a = d.account || {}, s = a.summary || {}, tt = d.totals || {}, ds = d.daily_stop || {}, auth = d.auth || {};
    var on = d.mode === "on" && !d.dry_run;
    var stopUsed = Math.max(0, -(ds.realized_today || 0));
    var html = "";
    if (!auth.ok) {
      html += '<div class="acct-banner bad">Not connected to Kalshi: ' + esc(auth.error || "waiting for first check") + ". Nothing is traded while this shows.</div>";
    }
    html += '<div class="acct-mode ' + (on ? "on" : "off") + '"><b>' + (on ? "LIVE TRADING ON" : "LIVE TRADING OFF") + "</b> · " +
      (on ? "Version 2 places real $3–$6 limit orders on its signals." : "Version 2 signals are checked and orders are built, but nothing is sent.") + "</div>";
    html += '<div class="stats">' +
      tile("Kalshi balance", d.balance != null ? usd(d.balance) : "—", d.balance_at ? "as of " + pt(d.balance_at) : "not read yet") +
      tile("Today (BTC)", sgn(s.pnl_today), (s.wins_today || 0) + "W–" + (s.losses_today || 0) + "L settled today", cls(s.pnl_today)) +
      tile("All-time (BTC)", sgn(s.pnl_all), (s.settled_count || 0) + " settled BTC markets", cls(s.pnl_all)) +
      tile("Record", (s.wins || 0) + "–" + (s.losses || 0), s.wins + s.losses ? Math.round(100 * s.wins / (s.wins + s.losses)) + "% wins" : "no settled bets yet") + "</div>";
    html += '<article class="card"><div class="card-head"><div><div class="card-kicker">Daily loss stop · PT day</div><div class="card-title">' +
      (ds.hit ? "STOPPED for today" : usd(stopUsed) + " of $" + (ds.limit || 10).toFixed(0) + " used") + '</div><div class="card-range">Bot bankroll ' + usd(tt.bankroll) +
      " ($50 start " + sgn(tt.realized) + ") · bot record " + (tt.wins || 0) + "–" + (tt.losses || 0) + " · open at risk " + usd(tt.open_risk) + '</div></div><div class="pill ' + (ds.hit || !auth.ok ? "CUT_LOSS" : "LIVE") + '">' + (ds.hit ? "Stopped" : !auth.ok ? "Not connected" : on ? "Trading allowed" : "Off") + "</div></div>" +
      '<div class="acct-bar"><span style="width:' + Math.min(100, stopUsed * 10) + '%"></span></div>' +
      '<p class="note">Flat $3–$6 per trade (no doubling), one entry per 15-minute window, limit orders only. After $10 of BTC losses in a PT day no more bot trades until midnight PT.</p></article>';
    var op = a.open || [];
    html += '<article class="card"><div class="card-kicker">Open BTC positions</div>' + (op.length ? '<div class="tw"><table class="acct-t"><thead><tr><th>Market</th><th>Side</th><th>Qty</th><th>Cost</th><th>Value now</th></tr></thead><tbody>' +
      op.map(function (p) { return "<tr><td>" + esc(win(p.ticker)) + (p.bot ? ' <span class="pill V2 mini">bot</span>' : "") + "</td><td>" + esc((p.side || "").toUpperCase()) + "</td><td>" + p.contracts + "</td><td>" + usd(p.cost) + "</td><td>" + usd(p.value) + "</td></tr>"; }).join("") +
      "</tbody></table></div>" : '<p class="note">No open Bitcoin positions.</p>') + "</article>";
    var sets = Object.keys(a.settlements || {}).map(function (k) { return a.settlements[k]; }).sort(function (x, y) { return (y.settled_time || "").localeCompare(x.settled_time || ""); });
    var fills = Object.keys(a.fills || {}).map(function (k) { return a.fills[k]; }).sort(function (x, y) { return (y.time || "").localeCompare(x.time || ""); });
    html += '<article class="card"><div class="card-kicker">Settled BTC bets</div>' + (sets.length ? '<div class="tw"><table class="acct-t"><thead><tr><th>Settled</th><th>Market</th><th>Result</th><th>P&amp;L</th></tr></thead><tbody>' +
      sets.map(function (x, i) { return "<tr" + (i >= 25 ? ' class="more" hidden' : "") + "><td>" + pt(x.settled_time) + "</td><td>" + esc(win(x.ticker)) + "</td><td>" + esc((x.result || "").toUpperCase()) + '</td><td class="' + cls(x.pnl) + '">' + sgn(x.pnl) + "</td></tr>"; }).join("") +
      "</tbody></table></div>" + (sets.length > 25 ? '<button class="view-all acct-more" type="button">Show all ' + sets.length + "</button>" : "") : '<p class="note">No settled Bitcoin bets yet.</p>') + "</article>";
    html += '<article class="card"><div class="card-kicker">Full BTC trade log (fills)</div>' + (fills.length ? '<div class="tw"><table class="acct-t"><thead><tr><th>Time</th><th>Market</th><th>Trade</th><th>Price</th><th>Fee</th></tr></thead><tbody>' +
      fills.map(function (f, i) { return "<tr" + (i >= 25 ? ' class="more" hidden' : "") + "><td>" + pt(f.time) + "</td><td>" + esc(win(f.ticker)) + (f.bot ? ' <span class="pill V2 mini">bot</span>' : "") + "</td><td>" + esc((f.action || "buy").toUpperCase() + " " + (f.side || "").toUpperCase() + " × " + f.count) + "</td><td>" + (f.price != null ? Math.round(f.price * 100) + "¢" : "—") + "</td><td>" + usd(f.fee) + "</td></tr>"; }).join("") +
      "</tbody></table></div>" + (fills.length > 25 ? '<button class="view-all acct-more" type="button">Show all ' + fills.length + "</button>" : "") : '<p class="note">No Bitcoin fills yet.</p>') + "</article>";
    var ch = (d.checks || []).slice(-12).reverse();
    html += '<article class="card"><div class="card-kicker">Version 2 live checks</div><ul class="acct-checks">' +
      ch.map(function (c) { return "<li><b>" + esc(c.action) + "</b> · " + esc(c.at_pt) + " · " + esc(c.reason) + (c.total ? " (ticket $" + c.total.toFixed(2) + ")" : "") + "</li>"; }).join("") + "</ul>" +
      '<p class="note">Updated ' + esc(d.updated_at_pt || "—") + ". Read-only view; balances and trades come from your Kalshi API key.</p></article>";
    el.innerHTML = html;
    el.querySelectorAll(".acct-more").forEach(function (b) { b.addEventListener("click", function () { b.previousElementSibling.querySelectorAll("tr.more").forEach(function (r) { r.hidden = false; }); b.remove(); }); });
  }

  async function load() {
    var el = document.getElementById("account-root");
    if (!el) return;
    try {
      var raw = await fetchJson("live.json");
      if (!raw || raw.enc !== 1) { render(el, raw || {}); return; }
      var gate = await fetchJson("live_gate.json");
      if (!KEY) {
        var saved = null;
        try { saved = JSON.parse(localStorage.getItem(LS_KEY) || "null"); } catch (e) {}
        if (saved && saved.h === gate.hash && saved.k) KEY = await crypto.subtle.importKey("raw", b64(saved.k), { name: "AES-GCM" }, true, ["decrypt"]);
      }
      if (!KEY) return lockView(el, gate, raw);
      render(el, await decrypt(raw, KEY));
    } catch (e) {
      el.innerHTML = '<article class="card"><div class="card-kicker">Kalshi account</div><p class="note">No live account data yet. It appears after the next bot run.</p></article>';
    }
  }
  load();
  setInterval(load, 60000);
})();
