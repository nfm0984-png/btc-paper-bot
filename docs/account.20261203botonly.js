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
      '<p class="note">Enter your scanner passcode to see the bot bankroll and trades.</p>' +
      '<form id="acct-lock" class="acct-lock"><input id="acct-code" type="password" autocomplete="current-password" placeholder="Passcode" aria-label="Passcode"><button type="submit" class="cta">Unlock</button></form><div id="acct-err" class="note neg"></div></article>';
    el.querySelector("#acct-lock").addEventListener("submit", async function (ev) {
      ev.preventDefault();
      var c = el.querySelector("#acct-code").value; el.querySelector("#acct-code").value = "";
      try { KEY = await keyFromCode(c, gate); render(el, await decrypt(raw, KEY)); }
      catch (e) { el.querySelector("#acct-err").textContent = e.message || "That passcode is incorrect."; }
    });
  }

  function tile(l, v, sub, c) { return '<div class="stat"><div class="lbl">' + l + '</div><div class="val ' + (c || "") + '">' + v + '</div><div class="sub">' + (sub || "") + "</div></div>"; }

  // Display baseline: $50.00 start, Dec 3, 3:11 PM PT. Ledger start_balance wins when present.
  // Bot bankroll = that start + the bot's own settled P&L. Never use d.balance (whole-account Kalshi total).
  var LIVE_START_FALLBACK = 50.00;
  var LIVE_START_AT_PT_FALLBACK = "Dec 3, 3:11 PM PT";

  function startBal(d) {
    return (d.start_balance != null) ? d.start_balance : LIVE_START_FALLBACK;
  }

  function botStats(d) {
    var day = (d.daily_stop || {}).day || "";
    var settled = (d.trades || []).filter(function (t) { return t.status === "settled"; });
    var today = settled.filter(function (t) { return t.pt_day === day; });
    function rec(rows) {
      var w = rows.filter(function (t) { return (t.pnl || 0) > 0; }).length;
      var l = rows.filter(function (t) { return (t.pnl || 0) <= 0; }).length;
      var pnl = 0;
      rows.forEach(function (t) { pnl += (t.pnl || 0); });
      return { wins: w, losses: l, pnl: Math.round(pnl * 100) / 100, n: rows.length };
    }
    var all = rec(settled), tod = rec(today);
    var realized = (d.totals && d.totals.realized != null) ? d.totals.realized : all.pnl;
    var bank = Math.round((startBal(d) + (realized || 0)) * 100) / 100;
    return { today: tod, all: all, realized: realized, bank: bank };
  }

  function render(el, d) {
    var a = d.account || {}, tt = d.totals || {}, ds = d.daily_stop || {}, auth = d.auth || {};
    var bot = botStats(d);
    var on = d.mode === "on" && !d.dry_run;
    var stopUsed = Math.max(0, -(ds.realized_today || 0));
    var html = "";
    if (!auth.ok) {
      html += '<div class="acct-banner bad">Not connected to Kalshi: ' + esc(auth.error || "waiting for first check") + ". Nothing is traded while this shows.</div>";
    }
    html += '<div class="acct-head"><div class="card-kicker">Live trading</div><h1 class="acct-title">Kalshi BTC Account</h1></div>';
    html += '<div class="acct-mode ' + (on ? "on" : "off") + '"><b>' + (on ? "LIVE TRADING ON" : "LIVE TRADING OFF") + "</b> · " +
      (on ? "Version 2 places real $6 limit orders on its signals (up to 3¢ above the paper price)." : "Version 2 signals are checked and orders are built, but nothing is sent.") + "</div>";
    var pot = d.crypto_pot;
    html += '<div class="stats">' +
      tile("Bot bankroll", usd(bot.bank), "bot P&amp;L " + sgn(bot.realized) + " · from $" + startBal(d).toFixed(2) + " start, " + (d.start_at_pt || LIVE_START_AT_PT_FALLBACK), cls(bot.realized)) +
      tile("Today", sgn(bot.today.pnl), bot.today.wins + "W–" + bot.today.losses + "L settled today", cls(bot.today.pnl)) +
      tile("Record", bot.all.wins + "–" + bot.all.losses, bot.all.n ? Math.round(100 * bot.all.wins / bot.all.n) + "% wins" : "no live-bot trades yet", "") +
      tile("Kalshi Crypto pot", pot != null ? usd(pot) : "—", (d.crypto_pot_at ? "as of " + pt(d.crypto_pot_at) + " · " : "") + "the only pot this bot can trade") + "</div>";
    html += '<article class="card"><div class="card-head"><div><div class="card-kicker">Daily loss stop · PT day</div><div class="card-title">' +
      (ds.hit ? "STOPPED for today" : usd(stopUsed) + " of $" + (ds.limit || 12).toFixed(0) + " used") + '</div><div class="card-range">Bankroll ' + usd(startBal(d) + (tt.realized || 0)) +
      " · bot P&L " + sgn(tt.realized) + " · bot record " + (tt.wins || 0) + "–" + (tt.losses || 0) + " · open at risk " + usd(tt.open_risk) + '</div></div><div class="pill ' + (ds.hit || !auth.ok ? "CUT_LOSS" : "LIVE") + '">' + (ds.hit ? "Stopped" : !auth.ok ? "Not connected" : on ? "Trading allowed" : "Off") + "</div></div>" +
      '<div class="acct-bar"><span style="width:' + Math.min(100, stopUsed * (100 / (ds.limit || 12))) + '%"></span></div>' +
      '<p class="note">Flat $6 per trade (no doubling), one entry per 15-minute window, limit orders up to 3¢ above the signal. After $12 of BTC losses in a PT day no more bot trades until midnight PT.</p></article>';
    var op = (a.open || []).filter(function (p) { return p.bot; });
    if (!op.length) {
      op = (d.trades || []).filter(function (t) { return t.status === "filled" || t.status === "partial" || t.status === "sent"; }).map(function (t) {
        return { ticker: t.ticker, side: t.side, contracts: t.fill_count || t.contracts, cost: t.total, value: null, bot: true };
      });
    }
    html += '<article class="card"><div class="card-kicker">Open live-bot positions</div>' + (op.length ? '<div class="tw"><table class="acct-t"><thead><tr><th>Market</th><th>Side</th><th>Qty</th><th>Cost</th><th>Value now</th></tr></thead><tbody>' +
      op.map(function (p) { return "<tr><td>" + esc(win(p.ticker)) + "</td><td>" + esc((p.side || "").toUpperCase()) + "</td><td>" + p.contracts + "</td><td>" + usd(p.cost) + "</td><td>" + usd(p.value) + "</td></tr>"; }).join("") +
      "</tbody></table></div>" : '<p class="note">No open live-bot positions.</p>') + "</article>";
    var liveTrades = (d.trades || []).slice().sort(function (x, y) { return (y.placed_at || y.settled_at || "").localeCompare(x.placed_at || x.settled_at || ""); });
    function notFilled(t) { return t.status === "unfilled" || t.status === "rejected" || (t.status !== "sent" && t.status !== "filled" && t.status !== "partial" && t.status !== "settled" && !(t.fill_count > 0)); }
    var nUnf = liveTrades.filter(notFilled).length, nFil = liveTrades.length - nUnf;
    function tradeRow(t, i) {
      var nf = notFilled(t);
      var tr;
      if (i >= 25) tr = "<tr class=\"more" + (nf ? " not-filled" : "") + "\" hidden";
      else if (nf) tr = '<tr class="not-filled"';
      else tr = "<tr";
      var px = t.signal_price != null ? Math.round(t.signal_price * 100) + "¢" : "—";
      var lim = t.limit_price != null ? " (limit " + Math.round(t.limit_price * 100) + "¢)" : "";
      var what = nf ? esc((t.side || "").toUpperCase()) + " × 0 contracts @ " + px + lim : esc((t.side || "").toUpperCase()) + " × " + (t.fill_count || "") + " @ " + px + lim;
      var status = nf ? "Not filled, $0 spent" : (t.closed_early ? "sold early" : esc(t.status || ""));
      if (t.label) status = esc(t.label) + " · " + status;
      return tr + "><td>" + pt(t.placed_at || t.settled_at) + "</td><td>" + esc(win(t.ticker)) + "</td><td>" + what + "</td><td>" + status + '</td><td class="' + (nf ? "" : cls(t.pnl)) + '">' + (t.status === "settled" ? sgn(t.pnl) : "—") + "</td></tr>";
    }
    html += '<article class="card"><div class="card-kicker">Live bot trades</div>' + (liveTrades.length ? '<p class="note">' + nFil + " filled trade" + (nFil === 1 ? "" : "s") + (nUnf ? " · " + nUnf + " order" + (nUnf === 1 ? "" : "s") + " not filled (no money spent, not counted in the record)" : "") + '</p><div class="tw"><table class="acct-t"><thead><tr><th>Time</th><th>Market</th><th>Trade</th><th>Status</th><th>P&amp;L</th></tr></thead><tbody>' +
      liveTrades.map(tradeRow).join("") +
      "</tbody></table></div>" + (liveTrades.length > 25 ? '<button class="view-all acct-more" type="button">Show all ' + liveTrades.length + "</button>" : "") : '<p class="note">No live-bot trades yet. This list only includes orders the bot placed after live trading was turned on.</p>') + "</article>";
    html += '<p class="note">Updated ' + esc(d.updated_at_pt || "—") + ". This tab shows the bot’s own money only, starting at $" + startBal(d).toFixed(2) + " on " + esc(d.start_at_pt || LIVE_START_AT_PT_FALLBACK) + ". It is not your whole Kalshi account.</p>";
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
