import { wolf, fmt, price } from "../../lib/wolf";
import Chart from "./Chart";
import { STRATEGY, ENTRY_MODE, parts } from "../../lib/explain";

export const dynamic = "force-dynamic";

const age = (iso) => {
  if (!iso) return "";
  const h = (Date.now() - new Date(iso).getTime()) / 36e5;
  return h < 1 ? `${Math.round(h * 60)} mnt` : `${h.toFixed(1)} jam`;
};

const jevTone = (verdict) => {
  const v = (verdict || "").toUpperCase();
  if (v === "LAYAK") return "long";
  if (v === "SKIP") return "short";
  return "warn";
};

export default async function Signals() {
  const data = await wolf("/signals/active");
  if (data.error) {
    return (
      <>
        <div className="page-head">
          <h1>Sinyal aktif</h1>
        </div>
        <p className="err">{data.error}</p>
      </>
    );
  }
  const signals = [...data.signals].sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));

  return (
    <>
      <div className="page-head">
        <div className="page-title-row">
          <h1>Sinyal aktif</h1>
          <span className="count-tag">{data.count}</span>
        </div>
        <div className="meta-strip">
          <span>Posisi yang lagi berjalan atau menunggu retest di paper ledger</span>
        </div>
      </div>

      <p className="callout">
        Semua sinyal yang lagi jalan di paper ledger. Saran saat ini: <b>jangan diikuti pakai uang beneran.</b>
      </p>

      {signals.length === 0 && (
        <div className="empty-state">Tidak ada posisi terbuka saat ini.</div>
      )}

      {signals.map((s, idx) => {
        const risk = s.entry_price ? (Math.abs(s.entry_price - s.sl) / s.entry_price) * 100 : null;
        const ladder = (s.tp_ladder || []).map((t) => t.price).filter(Boolean);
        const why = STRATEGY[(s.strategy || "").toUpperCase()];
        const awarded = parts(s.score_parts);
        const waiting = s.entry_mode === "RETEST_WAIT" && !s.activated;
        const jevVerdict = (s.jev_verdict || "").toUpperCase();

        return (
          <article className="sig-card" key={s.id}>
            <div className="sig-head">
              <div className="sig-title-group">
                <span className="sig-symbol">{s.symbol}</span>
                <span className={`badge ${s.direction === "LONG" ? "long" : "short"}`}>
                  {s.direction}
                </span>
                <span className="badge">{s.strategy}</span>
                <span className="badge">{s.timeframe}</span>
                <span className={waiting ? "badge warn" : "badge info"}>
                  {waiting ? "Nunggu retest" : s.status}
                </span>
              </div>
              <div className="sig-meta">
                <span>Umur <span className="mono">{age(s.created_at)}</span></span>
                {s.spread_bps !== null && s.spread_bps !== undefined && (
                  <span>Spread <span className="mono">{fmt(s.spread_bps, 1)}bps</span></span>
                )}
                {s.whale_stance && <span>Whale <b className="muted">{s.whale_stance}</b></span>}
              </div>
            </div>

            <div className="level-grid">
              <div className="level-cell">
                <div className="level-label">Entry</div>
                <div className="level-val">{price(s.entry_price)}</div>
                <div className="level-sub">{ENTRY_MODE[s.entry_mode] || s.entry_mode || "—"}</div>
              </div>
              <div className="level-cell">
                <div className="level-label">Stop Loss</div>
                <div className="level-val neg">{price(s.sl)}</div>
                <div className="level-sub mono">{risk !== null ? `1R = ${fmt(risk, 2)}%` : "—"}</div>
              </div>
              <div className="level-cell">
                <div className="level-label">Take Profit</div>
                <div className="level-val pos">
                  {ladder.length > 0 ? ladder.map((p) => price(p)).join(" / ") : "—"}
                </div>
                <div className="level-sub">
                  {s.tps_hit?.length > 0 ? `TP kena: ${s.tps_hit.join(", ")}` : "Belum ada TP kena"}
                </div>
              </div>
              <div className="level-cell">
                <div className="level-label">Skor &amp; Status</div>
                <div className="level-val">{s.score !== undefined && s.score !== null ? `${s.score}/100` : "—"}</div>
                <div className="level-sub">{s.confluence_level || (waiting ? "Belum aktif" : "Aktif dipantau")}</div>
              </div>
            </div>

            {jevVerdict && (
              <div className="jev-bar">
                <span className={`badge ${jevTone(jevVerdict)}`}>JEV: {jevVerdict}</span>
                <span className="mono muted">
                  {jevVerdict === "ERR"
                    ? "gagal nilai"
                    : [
                        s.jev_confidence ? `${s.jev_confidence}%` : null,
                        typeof s.jev_score === "number" ? `noul ${fmt(s.jev_score, 2)}` : null,
                      ]
                        .filter(Boolean)
                        .join(" · ") || "tanpa skor"}
                </span>
                {s.jev_summary && <span className="jev-summary">{s.jev_summary}</span>}
                <span className="jev-tag">monitor</span>
              </div>
            )}

            <div className="why">
              <div className="why-title">Kenapa masuk di sini</div>
              {why && <p>{why.idea}</p>}
              <ul>
                {why && (
                  <li>
                    <b>Entry:</b> {why.entry}
                    {ENTRY_MODE[s.entry_mode] ? ` (${ENTRY_MODE[s.entry_mode]})` : ""}
                  </li>
                )}
                {why && <li><b>Stop:</b> {why.stop}</li>}
                {ladder.length > 0 && (
                  <li><b>TP:</b> kelipatan jarak SL (1R) dari entry; sebagian posisi ditutup di tiap TP.</li>
                )}
              </ul>
              {awarded.length > 0 && (
                <>
                  <div className="why-sub">Syarat yang terpenuhi · skor <span className="mono">{s.score}</span></div>
                  <div className="chips">
                    {awarded.map((a) => (
                      <span className="chip" key={a.key}>
                        {a.label} <b>+{a.pts}</b>
                      </span>
                    ))}
                  </div>
                </>
              )}
              {s.reasons?.length > 0 && (
                <div className="why-foot">Catatan bot: {s.reasons.join(" · ")}</div>
              )}
              <div className="why-foot">
                Ini alasan aturan bot masuk, bukan bukti untung — belum ada strategi yang terbukti punya edge.
              </div>
            </div>

            <details className="drawer" open={idx === 0}>
              <summary>Lihat chart &amp; level entry</summary>
              <div className="chart-frame">
                <Chart
                  symbol={s.symbol}
                  timeframe={s.timeframe}
                  entry={s.entry_price}
                  sl={s.sl}
                  tps={ladder}
                  isLong={s.direction === "LONG"}
                  createdAt={s.created_at}
                  activatedAt={s.activated ? s.activated_at : null}
                />
              </div>
            </details>
          </article>
        );
      })}
    </>
  );
}
