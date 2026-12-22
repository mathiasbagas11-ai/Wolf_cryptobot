// Profit calendar: one grid per month, Monday first, each day's net R and
// trade count, with the week's total in the last column — fed by days already
// bucketed in the owner's timezone.

const DOW = ["Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min"];
const MONTHS = [
  "Januari", "Februari", "Maret", "April", "Mei", "Juni",
  "Juli", "Agustus", "September", "Oktober", "November", "Desember",
];

function dayStyle(r, n) {
  if (!n || r === undefined) return undefined;
  const a = Math.min(0.38, 0.1 + Math.abs(r) / 14);
  return r >= 0
    ? {
        background: `rgba(45, 212, 150, ${a.toFixed(3)})`,
        borderColor: "rgba(45, 212, 150, 0.28)",
      }
    : {
        background: `rgba(242, 92, 110, ${a.toFixed(3)})`,
        borderColor: "rgba(242, 92, 110, 0.28)",
      };
}

function monthGrid(year, month, byDate) {
  const first = new Date(Date.UTC(year, month, 1));
  const lead = (first.getUTCDay() + 6) % 7; // Monday = 0
  const days = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
  const cells = [];
  for (let i = 0; i < lead; i++) cells.push(null);
  for (let d = 1; d <= days; d++) {
    const key = `${year}-${String(month + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
    cells.push({ d, ...(byDate[key] || {}) });
  }
  while (cells.length % 7) cells.push(null);
  const weeks = [];
  for (let i = 0; i < cells.length; i += 7) weeks.push(cells.slice(i, i + 7));
  return weeks;
}

export default function Calendar({ days }) {
  const byDate = Object.fromEntries(days.map((d) => [d.date, d]));
  const months = [...new Set(days.map((d) => d.date.slice(0, 7)))];

  return months.map((ym) => {
    const [y, m] = ym.split("-").map(Number);
    const weeks = monthGrid(y, m - 1, byDate);
    const monthDays = days.filter((d) => d.date.startsWith(ym) && d.n);
    const monthR = monthDays.reduce((s, d) => s + d.net_r, 0);
    const monthN = monthDays.reduce((s, d) => s + d.n, 0);
    const monthTone = monthN === 0 ? "" : monthR >= 0 ? "pos" : "neg";

    return (
      <div className="cal-month" key={ym}>
        <div className="cal-month-head">
          <span>{MONTHS[m - 1]} {y}</span>
          {monthN > 0 && (
            <span className={`cal-month-sum mono ${monthTone}`}>
              {monthR >= 0 ? "+" : ""}{monthR.toFixed(1)}R · {monthN} trade
            </span>
          )}
        </div>
        <div className="cal">
          {DOW.map((d) => (
            <div key={d} className="cal-dow">{d}</div>
          ))}
          <div className="cal-dow total">Total</div>
          {weeks.map((w, wi) => {
            const traded = w.filter((c) => c && c.n);
            const total = traded.reduce((s, c) => s + c.net_r, 0);
            const n = traded.reduce((s, c) => s + c.n, 0);
            return [
              ...w.map((c, ci) =>
                c ? (
                  <div
                    key={`${wi}-${ci}`}
                    className={`cal-day${c.n ? " active" : ""}`}
                    style={dayStyle(c.net_r, c.n)}
                  >
                    <div className="cal-d mono">{c.d}</div>
                    {c.n ? (
                      <div>
                        <div className={`cal-r mono ${c.net_r >= 0 ? "pos" : "neg"}`}>
                          {c.net_r >= 0 ? "+" : ""}{c.net_r.toFixed(1)}R
                        </div>
                        <div className="cal-n">{c.n} trade</div>
                      </div>
                    ) : null}
                  </div>
                ) : (
                  <div key={`${wi}-${ci}`} className="cal-day out" />
                )
              ),
              <div key={`${wi}-w`} className="cal-wk">
                {n ? (
                  <>
                    <div className={`cal-wk-val mono ${total >= 0 ? "pos" : "neg"}`}>
                      {total >= 0 ? "+" : ""}{total.toFixed(1)}R
                    </div>
                    <div className="cal-wk-n">{n} trade</div>
                  </>
                ) : (
                  <span className="faint">—</span>
                )}
              </div>,
            ];
          })}
        </div>
      </div>
    );
  });
}
