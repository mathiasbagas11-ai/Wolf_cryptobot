"use client";

import { useEffect, useRef } from "react";
import { createChart, BaselineSeries, LineSeries, LineStyle } from "lightweight-charts";

export default function EquityCurve({ points }) {
  const box = useRef(null);
  useEffect(() => {
    if (!box.current || !points?.length) return;
    const chart = createChart(box.current, {
      autoSize: true,
      layout: {
        background: { color: "transparent" },
        textColor: "#7c8798",
        fontSize: 11,
        fontFamily: "'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace",
      },
      grid: {
        vertLines: { visible: false },
        horzLines: { color: "rgba(255, 255, 255, 0.05)" },
      },
      crosshair: {
        vertLine: { color: "rgba(255, 255, 255, 0.18)", labelBackgroundColor: "#1c2330" },
        horzLine: { color: "rgba(255, 255, 255, 0.18)", labelBackgroundColor: "#1c2330" },
      },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderVisible: false, timeVisible: true },
      // An explicit locale: the chart otherwise formats dates with the browser's
      // own tag, and a malformed one throws and leaves the chart blank.
      localization: {
        locale: "id-ID",
        priceFormatter: (p) => `${p >= 0 ? "+" : ""}${p.toFixed(1)}%`,
      },
    });
    // Strictly increasing times are required; trades resolving in the same
    // second are nudged apart rather than dropped.
    let last = 0;
    const data = points.map((p) => {
      const t = Math.max(p.t, last + 1);
      last = t;
      return { ...p, t };
    });

    chart
      .addSeries(LineSeries, {
        color: "#64748b",
        lineWidth: 1,
        lineStyle: LineStyle.Dashed,
        priceLineVisible: false,
        lastValueVisible: false,
      })
      .setData(data.map((p) => ({ time: p.t, value: p.gross })));

    const net = chart.addSeries(BaselineSeries, {
      baseValue: { type: "price", price: 0 },
      topLineColor: "#2dd496",
      topFillColor1: "rgba(45, 212, 150, 0.22)",
      topFillColor2: "rgba(45, 212, 150, 0.01)",
      bottomLineColor: "#f25c6e",
      bottomFillColor1: "rgba(242, 92, 110, 0.01)",
      bottomFillColor2: "rgba(242, 92, 110, 0.22)",
      lineWidth: 2,
      priceLineVisible: false,
    });
    net.setData(data.map((p) => ({ time: p.t, value: p.net })));
    net.createPriceLine({
      price: 0,
      color: "rgba(255, 255, 255, 0.16)",
      lineWidth: 1,
      lineStyle: LineStyle.Dotted,
      axisLabelVisible: false,
    });

    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [points]);

  return (
    <>
      <div ref={box} className="chart" />
      <div className="chart-legend">
        <span className="legend-item">
          <i className="swatch" style={{ background: "var(--green)" }} />
          Setelah biaya (hijau &gt; 0% · merah &lt; 0%)
        </span>
        <span className="legend-item">
          <i className="swatch dash" />
          Sebelum biaya (putus-putus)
        </span>
      </div>
    </>
  );
}
