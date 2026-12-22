import { wolf, fmt, signed } from "../lib/wolf";
import EquityCurve from "./EquityCurve";
import Calendar from "./Calendar";

export const dynamic = "force-dynamic";

const tone = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
const clamp = (v, min = 0, max = 100) => Math.max(min, Math.min(max, v));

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
          {meter.mark !== undefined && meter.mark !== null && (
            <div className="mini-meter-mark" style={{ left: `${clamp(meter.mark)}%` }} />
          )}
        </div>
      )}
      {hint && <div className="kpi-hint">{hint}</div>}
    </div>
  );
}

function Bar({ value, max }) {
  const w = Math.min(50, (Math.abs(value) / (max || 1)) * 50);
  const style = value >= 0
    ? { left: "50%", width: `${w}%`, background: "var(--green)" }
    : { right: "50%", width: `${w}%`, background: "var(--red)" };
  return (
    <div className="bar" aria-hidden="true">
      <span style={style} />
      <div className="mid" />
    </div>
  );
}

export default async function Overview() {
  const [paper, j, mc] = await Promise.all([wolf("/paper"), wolf("/journal"), wolf("/montecarlo")]);
  if (j.error) {
    return (
      <>
        <div className="page-head">
          <h1>Overview</h1>
        </div>
        <p className="err">
          {/404/.test(j.error)
            ? "Bot di Railway masih versi lama (belum punya /journal). Deploy commit terbaru di Railway, lalu refresh."
            : `Bot: ${j.error}`}
        </p>
      </>
    );
  }
  if (j.empty) {
    return (
      <>
        <div className="page-head">
          <h1>Overview</h1>
        </div>
        <div className="empty-state">Belum ada trade yang selesai di log.</div>
      </>
    );
  }

  const o = j.overall;
  const strategies = Object.entries(j.by_strategy);
  const maxAbs = Math.max(...strategies.map(([, s]) => Math.abs(s.net_r)), 0.1);
  const wrOk = o.breakeven_wr && o.win_rate >= o.breakeven_wr;
  const lossShare = mc?.p_loss !== undefined ? clamp(Number(mc.p_loss)) : 0;

  return (
    <>
      <div className="page-head">
        <div className="page-title-row">
          <h1>Overview</h1>
          <span className="page-sub">Ringkasan paper ledger</span>
        </div>
        <div className="meta-strip">
          <span className="mono">{j.from} → {j.to}</span>
          <span className="meta-sep">·</span>
          <span className="mono">{o.n} trade</span>
          <span className="meta-sep">·</span>
          <span>Risk <span className="mono">{j.risk_pct}%</span> / trade</span>
          <span className="meta-sep">·</span>
          <span>Setelah biaya <span className="mono">{j.cost_bps}bps</span></span>
        </div>
      </div>

      <div className="kpi-grid">
        <Tile
          primary
          label="Saldo bersih"
          value={paper.net_balance !== undefined ? fmt(paper.net_balance) : "—"}
          cls={tone(paper.net_return_pct)}
          hint={paper.net_balance !== undefined
            ? `${signed(paper.net_return_pct)}% sejak ${paper.net_since} · kotor ${fmt(paper.balance)}`
            : "mulai setelah trade berikutnya"}
        />
        <Tile
          label="Hasil per trade"
          value={`${signed(o.net_r, 3)}R`}
          cls={tone(o.net_r)}
          hint={`sebelum biaya ${signed(o.gross_r, 3)}R`}
        />
        <Tile
          label="Win rate"
          value={`${fmt(o.win_rate, 1)}%`}
          cls={wrOk ? "pos" : "neg"}
          meter={o.breakeven_wr
            ? { pct: o.win_rate, mark: o.breakeven_wr, cls: wrOk ? "pos" : "neg" }
            : null}
          hint={o.breakeven_wr ? `butuh ${fmt(o.breakeven_wr, 1)}% buat impas` : ""}
        />
        <Tile
          label="Profit factor"
          value={o.profit_factor ?? "—"}
          cls={o.profit_factor >= 1 ? "pos" : "neg"}
          hint="di bawah 1 = rugi"
        />
        <Tile
          label="Turun terdalam"
          value={`−${fmt(o.max_dd_pct, 1)}%`}
          cls="neg"
          hint={`log ${signed(o.net_return_pct, 1)}% bersih`}
        />
      </div>

      <section className="card">
        <h2>
          Equity
          <small>dari {j.from} · {j.risk_pct}% risk per trade</small>
        </h2>
        <EquityCurve points={j.curve} />
      </section>

      <section className="card">
        <h2>
          Kalender profit
          <small>R bersih per hari (WIB) · total mingguan di kanan</small>
        </h2>
        <Calendar days={j.days} />
      </section>

      <div className={mc.return ? "split-grid" : ""}>
        <section className="card">
          <h2>
            Per strategi
            <small>belum ada yang terbukti beda dari kebetulan</small>
          </h2>
          <div className="scroll">
            <table className="tbl">
              <thead>
                <tr>
                  <th>Strategi</th>
                  <th className="num">Trade</th>
                  <th className="num">Win</th>
                  <th className="num">Kotor</th>
                  <th className="num">Bersih</th>
                  <th className="num">PF</th>
                  <th className="hide-sm" aria-label="Sebaran R bersih" />
                </tr>
              </thead>
              <tbody>
                {strategies.map(([name, s]) => (
                  <tr key={name}>
                    <td className="sym-cell">{name}</td>
                    <td className="num">{s.n}</td>
                    <td className="num">{fmt(s.win_rate, 0)}%</td>
                    <td className={`num ${tone(s.gross_r)}`}>{signed(s.gross_r, 3)}</td>
                    <td className={`num ${tone(s.net_r)}`}>{signed(s.net_r, 3)}</td>
                    <td className="num">{s.profit_factor ?? "—"}</td>
                    <td className="hide-sm" style={{ width: "26%" }}>
                      <Bar value={s.net_r} max={maxAbs} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        {mc.return && (
          <section className="card">
            <h2>
              30 hari ke depan
              <small>simulasi Monte Carlo</small>
            </h2>
            <div className="mc-risk-head">
              <span>Peluang skenario rugi</span>
              <span className="mono neg">{mc.p_loss}% rugi · {fmt(100 - lossShare, 0)}% untung</span>
            </div>
            <div className="mc-risk-bar" aria-hidden="true">
              <div className="mc-loss-seg" style={{ width: `${lossShare}%` }} />
              <div className="mc-gain-seg" style={{ width: `${100 - lossShare}%` }} />
            </div>
            <div className="mc-grid">
              <div className="mc-cell">
                <div className="kpi-label">Jelek (p5)</div>
                <div className={`mc-val ${tone(mc.return.p5)}`}>{signed(mc.return.p5, 1)}%</div>
              </div>
              <div className="mc-cell">
                <div className="kpi-label">Tengah (p50)</div>
                <div className={`mc-val ${tone(mc.return.p50)}`}>{signed(mc.return.p50, 1)}%</div>
              </div>
              <div className="mc-cell">
                <div className="kpi-label">Bagus (p95)</div>
                <div className={`mc-val ${tone(mc.return.p95)}`}>{signed(mc.return.p95, 1)}%</div>
              </div>
              <div className="mc-cell">
                <div className="kpi-label">Drawdown (p95)</div>
                <div className="mc-val neg">−{fmt(mc.max_dd.p95, 1)}%</div>
              </div>
            </div>
          </section>
        )}
      </div>

      <p className="callout callout-foot">
        Alat ukur, bukan sinyal beli. Hari hijau di kalender itu wajar walaupun bot rugi —
        lihat total, bukan hari terbaiknya.
      </p>
    </>
  );
}
