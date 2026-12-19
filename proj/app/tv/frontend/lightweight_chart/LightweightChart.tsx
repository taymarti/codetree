import { createRef, useEffect } from "react";
import { createChart, LineSeries } from "lightweight-charts";

const chartRef = createRef<HTMLDivElement>();
let chart, series;

export default function LightweightChart({ data }) {
  useEffect(() => {
    if (!chartRef.current) return;

    if (!chart) {
      chart = createChart(chartRef.current, { width: 600, height: 400 });
      series = chart.addSeries(LineSeries);
    }

    if (Array.isArray(data)) {
      series.setData(data);
    }

    if (series.current && Array.isArray(data)) {
      series.current.setData(data);
    }


  }, [data]);

  return <div ref={chartRef} />;
}