/* Coin bots + Combos tabs (paper only). Reads coins.json written by coins.py. */
(function () {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const money = (v) => (v == null ? "—" : (v < 0 ? "−$" : "$") + Math.abs(Number(v)).toFixed(2));
  const signed = (v) => (v == null ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "") + "$" + Math.abs(Number(v)).toFixed(2));
  const cls = (v) => (v > 0.004 ? "up" : v < -0.004 ? "down" : "");
  const cents = (v) => (v == null ? "—" : Math.round(Number(v) * 100) + "¢");
  const px = (v) => {
    if (v == null) return "—";
    const n = Number(v), a = Math.abs(n);
    const d = a >= 1000 ? 2 : a >= 10 ? 2 : a >= 1 ? 4 : a >= 0.1 ? 4 : 6;
    return "$" + n.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
  };
  const short = (s) => (s || "").replace(/, 2026,? /, ", ").replace(/ PST| PDT/, " PT");
  const vol = (v) => (v == null ? "—" : Number(v) >= 1000 ? Math.round(Number(v) / 1000) + "k" : String(Math.round(Number(v))));

  function tradeRow(t) {
    const open = t.status === "open";
    const res = open ? '<span class="cb-tag cb-open">OPEN</span>'
      : (Number(t.pnl) > 0 ? '<span class="cb-tag cb-win">WON</span>' : '<span class="cb-tag cb-loss">LOST</span>');
    return '<div class="cb-trade">' +
      '<div class="cb-trade-top">' + res + ' <b>' + esc((t.side || "").toUpperCase()) + '</b> ' + esc(t.contracts) + '× @ <b>' + cents(t.entry_price) + '</b>' +
      '<span class="cb-trade-pnl ' + cls(t.pnl) + '">' + (t.pnl == null ? money(t.total_in) + " in" : signed(t.pnl)) + '</span></div>' +
      '<div class="cb-trade-sub">Entered ' + esc(short(t.entry_time_pt)) + ' · window ' + esc(t.window || "—") +
      (t.strike != null ? ' · strike ' + px(t.strike) : '') +
      (t.kalshi_url ? ' · <a href="' + esc(t.kalshi_url) + '" target="_blank" rel="noopener">' + esc(t.ticker) + '</a>' : ' · ' + esc(t.ticker)) + '</div></div>';
  }

  function coinCard(c) {
    const st = c.stats || {};
    const m = c.market || {};
    const a = c.activity || {};
    const chk = (c.checks || [])[0] || {};
    const pos = c.position;
    const pill = c.error ? '<span class="cb-pill cb-pill-bad">Data error</span>'
      : a.thin ? '<span class="cb-pill cb-pill-bad">Too thin · skipped</span>'
      : pos ? '<span class="cb-pill cb-pill-hot">In a trade</span>' : '<span class="cb-pill">Watching</span>';
    const trades = (c.trades || []).filter((t) => t.status === "closed").slice(0, 4);
    return '<article class="card cb-card">' +
      '<div class="cb-card-head"><div><div class="cb-sym">' + esc(c.coin) + '</div><div class="cb-name">' + esc(c.name) + ' · ' + esc(c.series) + '</div></div>' + pill + '</div>' +
      '<div class="cb-kpis">' +
        '<div><span>Record</span><b>' + (st.wins || 0) + '–' + (st.losses || 0) + '</b></div>' +
        '<div><span>P&amp;L</span><b class="' + cls(c.pnl) + '">' + signed(c.pnl) + '</b></div>' +
        '<div><span>Bankroll</span><b>' + money(c.equity != null ? c.equity : c.cash) + '</b></div>' +
        '<div><span>Spot</span><b>' + px(c.price) + '</b></div>' +
      '</div>' +
      '<div class="cb-mkt">' +
        '<div><span>Kalshi window</span><b>' + esc(m.window || "—") + '</b></div>' +
        '<div><span>Strike</span><b>' + px(m.strike) + '</b></div>' +
        '<div><span>Yes / No ask</span><b>' + cents(m.yes_ask) + ' / ' + cents(m.no_ask) + '</b></div>' +
        '<div><span>Volume · spread</span><b>' + vol(a.live_volume) + ' · ' + (a.spread == null ? "—" : Math.round(a.spread * 100) + "¢") + '</b></div>' +
      '</div>' +
      (pos ? '<div class="cb-pos"><b>Open:</b> ' + esc((pos.side || "").toUpperCase()) + ' ' + pos.contracts + '× @ ' + cents(pos.entry_price) +
        ' · in ' + money(pos.total_in) + (pos.pnl != null ? ' · now <span class="' + cls(pos.pnl) + '">' + signed(pos.pnl) + '</span>' : '') +
        '<div class="cb-trade-sub">Entered ' + esc(short(pos.entry_time_pt)) + ' · window ' + esc(pos.window || "—") + '</div></div>' : '') +
      '<div class="cb-signal"><div class="cb-signal-lbl">Last check · ' + esc(short(chk.t_pt)) + '</div><b>' + esc(chk.label || "—") + '</b>' +
        '<p>' + esc((chk.reason || c.error || "").slice(0, 220)) + '</p>' + (chk.fill ? '<p class="cb-fill">' + esc(chk.fill) + '</p>' : '') + '</div>' +
      (trades.length ? '<div class="cb-trades-h">Recent trades</div>' + trades.map(tradeRow).join("") : '<div class="cb-empty">No settled trades yet.</div>') +
      '</article>';
  }

  function comboCard(c) {
    const open = c.status === "open";
    const tag = open ? '<span class="cb-tag cb-open">OPEN</span>' : c.status === "won" ? '<span class="cb-tag cb-win">WON</span>' : '<span class="cb-tag cb-loss">LOST</span>';
    const legs = (c.legs || []).map((l) => {
      const hit = l.hit == null ? "" : l.hit ? ' <span class="cb-tag cb-win">✓</span>' : ' <span class="cb-tag cb-loss">✗</span>';
      return '<div class="cb-leg"><b>' + esc(l.coin) + ' ' + esc((l.side || "").toUpperCase()) + '</b> @ ' + cents(l.entry_price) + hit +
        '<div class="cb-trade-sub">Entered ' + esc(short(l.entry_time_pt)) + ' · ' +
        (l.kalshi_url ? '<a href="' + esc(l.kalshi_url) + '" target="_blank" rel="noopener">' + esc(l.ticker) + '</a>' : esc(l.ticker)) + '</div></div>';
    }).join("");
    return '<article class="card cb-combo"><div class="cb-trade-top">' + tag + ' <b>' + esc(c.window || "—") + '</b>' +
      '<span class="cb-trade-pnl ' + cls(c.pnl) + '">' + (open ? "pays " + money(c.potential_payout) : signed(c.pnl)) + '</span></div>' +
      legs + '<div class="cb-trade-sub">Combo price ' + (Number(c.price) * 100).toFixed(1) + '¢ (legs multiplied) · ' + c.contracts + ' contracts · in ' + money(c.total_in) + ' incl. fee ' + money(c.fee) + '</div></article>';
  }

  function summary(items) {
    return items.map(([l, v, k]) => '<div class="cb-sum"><span>' + l + '</span><b class="' + (k || "") + '">' + v + '</b></div>').join("");
  }

  async function load() {
    let d;
    try {
      const r = await fetch("coins.json?t=" + Date.now(), { cache: "no-store" });
      if (!r.ok) throw new Error("HTTP " + r.status);
      d = await r.json();
    } catch (e) {
      $("coins-sub").textContent = "Coin bots haven’t posted data yet.";
      $("combos-sub").textContent = "Combos haven’t posted data yet.";
      return;
    }
    const coins = d.coins || [];
    let w = 0, l = 0, pnl = 0, open = 0;
    coins.forEach((c) => { w += (c.stats || {}).wins || 0; l += (c.stats || {}).losses || 0; pnl += Number(c.pnl || 0); if (c.position) open++; });
    $("coins-sub").textContent = coins.length + " paper bots · $50 each · updated " + short(d.generated_at_pt);
    $("coins-summary").innerHTML = summary([["Record", w + "–" + l], ["Total P&L", signed(pnl), cls(pnl)], ["Open bets", String(open)], ["Started with", money(coins.length * 50)]]);
    $("coins-grid").innerHTML = coins.map(coinCard).join("");
    $("coins-skipped").innerHTML = '<b>Not included:</b> ' + (d.skipped || []).map((s) => esc(s.coin) + ' (' + esc(s.reason) + ')').join("; ") + '. <br><b>Rules:</b> ' + esc(d.rules || "");
    const cb = d.combos || {};
    $("combos-sub").textContent = "$50 paper book · $5 per combo · up to 2 combos per window · updated " + short(cb.updated_at_pt || d.generated_at_pt);
    $("combos-note").innerHTML = '<b>Heads up:</b> ' + esc(cb.note || "");
    $("combos-summary").innerHTML = summary([["Record", (cb.wins || 0) + "–" + (cb.losses || 0)], ["P&L", signed(cb.pnl), cls(cb.pnl)], ["Bankroll", money(cb.equity != null ? cb.equity : cb.cash)], ["Open", String((cb.open || []).length)]]);
    $("combos-open").innerHTML = (cb.open || []).length ? cb.open.map(comboCard).join("") : '<div class="cb-empty card">No open combos. A combo opens when two coin bots buy in the same 15-minute window.</div>';
    $("combos-closed").innerHTML = (cb.closed || []).length ? cb.closed.map(comboCard).join("") : '<div class="cb-empty card">No settled combos yet.</div>';
  }

  document.querySelectorAll("[data-cb-refresh]").forEach((b) => b.addEventListener("click", () => {
    b.disabled = true; b.textContent = "Refreshing…";
    load().finally(() => { b.disabled = false; b.textContent = "Refresh"; });
  }));
  load();
  setInterval(() => { load().catch(() => {}); }, 60 * 1000);
})();
