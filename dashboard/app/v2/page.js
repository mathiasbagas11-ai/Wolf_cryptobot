import { wolf, fmt, signed, price } from "../../lib/wolf";
import EquityCurve from "../EquityCurve";
import VelaChart from "./VelaChart";

export const dynamic = "force-dynamic";

const tone = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
const clamp = (v, min = 0, max = 100) => Math.max(min, Math.min(max, v));
const when = (iso) => (iso ? iso.slice(0, 16).replace("T", " ") : "—");
const short = (iso) => (iso ? iso.slice(5, 16).replace("T", " ") : "—");

function Pulse({ lp, now }) {
  if (!lp) {
    return (
      <div className="empty-state">
        Belum ada pass tercatat sejak deploy ini — job v2 belum jalan.
      </div>
    );
  }
  const ageH = (now - Date.parse(lp.at)) / 3600000;
  const stale = ageH > 1; // the job runs every 15 minutes
  const b = lp.btc || {};

  return (
    <>
      <div className={stale ? "pulse-bar stale" : "pulse-bar"}>
        <span className="pulse-status">
          <span className={stale ? "status-dot stale" : "status-dot ok"} aria-hidden="true" />
          {stale ? "STALE — cek Railway" : "AKTIF"}
        </span>
        <span className="mono">
          {when(lp.at)} UTC · {ageH.toFixed(1)} jam lalu
        </span>
        <span className="mono">
          Data {lp.fetched}/{lp.of} koin
          {lp.missing?.length ? ` · gagal: ${lp.missing.join(", ")}` : ""}
        </span>
      </div>

      {lp.skipped ? (
        <p className="err">Pass dilewati: {lp.skipped}</p>
      ) : (
        <>
          <div className="scroll">
            <table className="tbl">
              <thead>
                <tr>
                  <th>Koin</th>
                  <th className="num">Close 4h</th>
                  <th className="num">Level breakout</th>
                  <th className="num">Masih kurang</th>
                </tr>
              </thead>
              <tbody>
                {lp.coins.map((c) => {
                  const hit = c.gap_pct <= 0;
                  const proxPct = hit ? 100 : Math.max(6, Math.min(100, 100 - c.gap_pct * 10));
                  return (
                    <tr key={c.symbol}>
                      <td className="sym-cell">
                        {c.symbol}{" "}
                        {c.open && <span className="badge info">pegang</span>}
                      </td>
                      <td className="num">{price(c.close)}</td>
                      <td className="num">{price(c.level)}</td>
                      <td className={`num ${hit ? "pos" : ""}`}>
                        <div className="prox-wrap">
                          <div className="prox-bar" aria-hidden="true">
                            <div
                              className={hit ? "prox-fill hit" : "prox-fill"}
                              style={{ width: `${proxPct}%` }}
                            />
                          </div>
                          <span>{hit ? "tembus" : `${fmt(c.gap_pct, 2)}%`}</span>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="sub" style={{ marginTop: 10, marginBottom: 0 }}>
            &ldquo;Masih kurang&rdquo; = seberapa jauh candle 4h harus tutup lagi biar jadi sinyal{" "}
            <b>{b.side || "—"}</b>. Sepi sinyal + pass jalan + data lengkap = pasarnya memang lagi ga breakout,
            bukan bot mati.
          </p>
        </>
      )}
    </>
  );
}

function Tile({ label, value, hint, cls = "", primary = false, meter = null }) {
  return (
    <div className={primary ? "kpi kpi-primary" : "kpi"}>
      <div className="kpi-label">{label}</div>
      <div className={`kpi-val ${cls}`}>{value}</div>
      {meter && (
        <div className="mini-meter" aria-hidden="true">
          <div
            className={`mini-meter-fill ${meter.cls || ""}`}
            style={{ width: `${clamp(meter.pct)}%` }}
          />
        </div>
      )}
      {hint && <div className="kpi-hint">{hint}</div>}
    </div>
  );
}

export default async function V2() {
  const d = await wolf("/v2");
  if (d.error) {
    return (
      <>
        <div className="page-head">
          <h1>Strategi v2</h1>
        </div>
        <p className="err">
          {/404/.test(d.error)
            ? "Bot di Railway belum punya v2. Merge & deploy commit terbaru, lalu refresh."
            : `Bot: ${d.error}`}
        </p>
      </>
    );
  }
  if (!d.enabled) {
    return (
      <>
        <div className="page-head">
          <h1>Strategi v2</h1>
        </div>
        <div className="empty-state">v2 sedang dimatikan (V2_ENABLED=false).</div>
      </>
    );
  }

  const r = d.rules;
  const btc = d.last_pass?.btc || {};
  const progressPct = d.kill_after ? (d.n / d.kill_after) * 100 : 0;

  return (
    <>
      <div className="page-head">
        <div className="page-title-row">
          <h1>Strategi v2</h1>
          <span className="page-sub">Trend breakout · 4h · paper</span>
        </div>
        <div className="meta-strip">
          <span>Mulai <span className="mono">{when(d.started)} UTC</span></span>
          <span className="meta-sep">·</span>
          <span>Saldo awal <span className="mono">{fmt(d.start_balance, 0)}</span></span>
          <span className="meta-sep">·</span>
          <span>Risk <span className="mono">{d.risk_pct}%</span> / trade</span>
          <span className="meta-sep">·</span>
          <span>Setelah biaya <span className="mono">{d.cost_bps}bps</span></span>
        </div>
      </div>

      <p className="callout">
        <b>Belum lolos tes.</b> Di backtest 6 tahun aturan ini ngalahin 95% versi acak, syaratnya 97.5%.
        Dijalanin di data baru buat dicek, bukan buat diikuti. Jangan pakai uang beneran.
      </p>

      <div className="kpi-grid cols-4">
        <Tile
          primary
          label="Saldo paper"
          value={fmt(d.balance)}
          cls={tone(d.return_pct)}
          hint={`${signed(d.return_pct)}% dari ${fmt(d.start_balance, 0)}`}
        />
        <Tile
          label="Hasil per trade"
          value={d.net_r === null ? "—" : `${signed(d.net_r, 3)}R`}
          cls={tone(d.net_r)}
          hint={d.gross_r === null ? "belum ada trade selesai" : `sebelum biaya ${signed(d.gross_r, 3)}R`}
        />
        <Tile
          label="Win rate"
          value={d.n ? `${fmt((d.wins / d.n) * 100, 0)}%` : "—"}
          hint="wajar rendah (30–40%): tren menang jarang tapi besar"
        />
        <Tile
          label="Trade selesai"
          value={`${d.n} / ${d.kill_after}`}
          cls={d.killed ? "neg" : ""}
          meter={{ pct: progressPct, cls: d.killed ? "neg" : "" }}
          hint={d.killed ? "aturan stop kena — v2 berhenti" : `cek di ${d.kill_after}: rata-rata < 0 → berhenti`}
        />
      </div>

      <section className="card">
        <h2>
          Kurva saldo
          <small>% dari saldo awal</small>
        </h2>
        {d.curve.length ? (
          <EquityCurve points={d.curve} />
        ) : (
          <div className="empty-state">Belum ada trade yang selesai.</div>
        )}
        <div className="stat-strip">
          <span>
            <b>LONG</b> <span className="mono">{d.long.n}</span> trade
            {d.long.net_r !== null && (
              <> · rata-rata <span className={`mono ${tone(d.long.net_r)}`}>{signed(d.long.net_r, 3)}R</span></>
            )}
          </span>
          <span>
            <b>SHORT</b> <span className="mono">{d.short.n}</span> trade
            {d.short.net_r !== null && (
              <> · rata-rata <span className={`mono ${tone(d.short.net_r)}`}>{signed(d.short.net_r, 3)}R</span></>
            )}
          </span>
          {d.by_label && (
            <>
              <span>
                <b>PERSIST</b> <span className="mono">{d.by_label.PERSIST.n}</span> trade
                {d.by_label.PERSIST.net_r !== null && (
                  <> · <span className={`mono ${tone(d.by_label.PERSIST.net_r)}`}>{signed(d.by_label.PERSIST.net_r, 3)}R</span></>
                )}
              </span>
              <span>
                <b>NOT</b> <span className="mono">{d.by_label.NOT.n}</span> trade
                {d.by_label.NOT.net_r !== null && (
                  <> · <span className={`mono ${tone(d.by_label.NOT.net_r)}`}>{signed(d.by_label.NOT.net_r, 3)}R</span></>
                )}
              </span>
            </>
          )}
        </div>
      </section>

      <div className="split-even">
        <section className="card">
          <h2>
            Aturannya
            <small>dikunci selama uji forward</small>
          </h2>
          <div className="rule-grid">
            <div className="rule-cell">
              <div className="rule-label">Arah pasar</div>
              <div className="rule-text">BTC di atas rata-rata ~50 hari → cuma long. Di bawah → cuma short.</div>
            </div>
            <div className="rule-cell">
              <div className="rule-label">Entry</div>
              <div className="rule-text">
                Candle 4h tutup di luar high/low {r.breakout_bars} candle, masuk di open candle berikutnya.
              </div>
            </div>
            <div className="rule-cell">
              <div className="rule-label">Stop &amp; Exit</div>
              <div className="rule-text">
                SL {r.stop_atr}×ATR. Trailing {r.trail_atr}×ATR dari harga terbaik, tanpa TP, maks {r.hold_days} hari.
              </div>
            </div>
            <div className="rule-cell">
              <div className="rule-label">Universe</div>
              <div className="rule-text">10 koin besar. Satu posisi terbuka per koin.</div>
            </div>
          </div>
        </section>

        <section className="card">
          <h2>
            Arah pasar sekarang
            <small>BTC 4h · SMA {r.regime_bars || 300} candle (~50 hari)</small>
          </h2>
          <div className="regime-summary">
            {btc.sma ? (
              <div className="regime-nums">
                <span>
                  BTC <b className="mono">{price(btc.close)}</b> vs SMA <b className="mono">{price(btc.sma)}</b>{" "}
                  <span className={`mono ${tone(btc.close - btc.sma)}`}>
                    ({signed((btc.close / btc.sma - 1) * 100, 1)}%)
                  </span>
                </span>
                <span className={`badge ${btc.side === "LONG" ? "long" : "short"}`}>
                  Mode: {btc.side}
                </span>
              </div>
            ) : (
              <p className="sub" style={{ margin: 0 }}>Menunggu data regime BTC dari pass berikutnya.</p>
            )}
            <p className="sub" style={{ margin: 0 }}>
              Harga di atas garis SMA → v2 cuma ambil long. Di bawah → cuma short.
            </p>
          </div>
          <details className="drawer">
            <summary>Lihat chart BTC &amp; SMA</summary>
            <div className="chart-frame">
              <VelaChart symbol="BTCUSDT" mode="regime" rules={r} />
            </div>
          </details>
        </section>
      </div>

      <section className="card">
        <h2>
          Status mesin
          <small>kenapa belum ada sinyal?</small>
        </h2>
        <Pulse lp={d.last_pass} now={Date.now()} />
      </section>

      <div className="section-bar">
        <h2>
          Posisi terbuka
          <small>{d.open.length} aktif</small>
        </h2>
      </div>
      {d.open.length === 0 && (
        <div className="empty-state" style={{ marginBottom: 18 }}>
          Tidak ada posisi terbuka. Nunggu breakout yang searah regime BTC.
        </div>
      )}
      {d.open.map((p, idx) => (
        <article className="sig-card" key={p.symbol}>
          <div className="sig-head">
            <div className="sig-title-group">
              <span className="sig-symbol">{p.symbol}</span>
              <span className={`badge ${p.direction === "LONG" ? "long" : "short"}`}>
                {p.direction}
              </span>
              <span className="badge">4h</span>
              {p.persist && (
                <span className="badge info">
                  {p.persist.label} · VR {fmt(p.persist.vr, 2)}
                </span>
              )}
            </div>
            <div className="sig-meta">
              <span>Masuk <span className="mono">{when(p.opened)} UTC</span></span>
            </div>
          </div>

          <div className="level-grid">
            <div className="level-cell">
              <div className="level-label">Entry</div>
              <div className="level-val">{price(p.entry)}</div>
            </div>
            <div className="level-cell">
              <div className="level-label">Stop sekarang</div>
              <div className="level-val neg">{price(p.stop)}</div>
            </div>
            <div className="level-cell">
              <div className="level-label">Stop awal (1R)</div>
              <div className="level-val muted">{price(p.initial_stop)}</div>
              <div className="level-sub mono">1R = {fmt(p.risk_pct, 2)}%</div>
            </div>
            <div className="level-cell">
              <div className="level-label">Level breakout</div>
              <div className="level-val warn">{price(p.level)}</div>
              <div className="level-sub">Donchian {r.breakout_bars}</div>
            </div>
          </div>

          <details className="drawer" open={idx === 0}>
            <summary>Lihat chart Donchian &amp; ATR</summary>
            <div className="chart-frame">
              <VelaChart symbol={p.symbol} rules={r} pos={p} />
            </div>
            <div className="chart-legend">
              <span className="legend-item">
                <i className="swatch" style={{ background: "var(--blue)" }} />Entry
              </span>
              <span className="legend-item">
                <i className="swatch dash" style={{ borderTopColor: "var(--red)" }} />Stop sekarang
              </span>
              <span className="legend-item">
                <i className="swatch dot" style={{ borderTopColor: "var(--muted)" }} />Stop awal
              </span>
              <span className="legend-item">
                <i className="swatch dot" style={{ borderTopColor: "var(--amber)" }} />Level breakout
              </span>
              <span className="muted">Pita = Donchian {r.breakout_bars} · Panel bawah = ATR 14 · Ikon S = sinyal, E = entry</span>
            </div>
          </details>
        </article>
      ))}

      <section className="card" style={{ marginTop: 22 }}>
        <h2>
          Trade selesai
          <small>terbaru dulu</small>
        </h2>
        {d.closed.length === 0 ? (
          <div className="empty-state">Belum ada trade yang selesai.</div>
        ) : (
          <div className="scroll">
            <table className="tbl">
              <thead>
                <tr>
                  <th>Koin</th>
                  <th>Arah</th>
                  <th>Tutup</th>
                  <th>Cara</th>
                  <th>Label</th>
                  <th className="num">R</th>
                  <th className="num">R net</th>
                </tr>
              </thead>
              <tbody>
                {d.closed.map((t, i) => (
                  <tr key={i}>
                    <td className="sym-cell">{t.symbol}</td>
                    <td>
                      <span className={`badge ${t.direction === "LONG" ? "long" : "short"}`}>
                        {t.direction}
                      </span>
                    </td>
                    <td className="mono muted" style={{ whiteSpace: "nowrap" }}>{short(t.exit_time)}</td>
                    <td>
                      <span className="badge">{t.how === "stop" ? "trailing" : "15 hari"}</span>
                    </td>
                    <td className="sub">{t.label || "—"}</td>
                    <td className="num">{signed(t.r, 2)}</td>
                    <td className={`num ${tone(t.net_r)}`}>{signed(t.net_r, 2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
