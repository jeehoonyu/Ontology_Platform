import type { ArtifactNodeData } from "../api/artifactApi";
import type { ChartResult } from "../api/dataMediaApi";

const colors = ["#08788b", "#be6426", "#6256ab", "#328457", "#bc4163", "#4179c4", "#956819"];
const format = new Intl.NumberFormat(undefined, { maximumFractionDigits: 3 });
function axisLabel(label: string) {
  return label.length > 20 ? <><title>{label}</title>{label.substring(0, 19)}…</> : label;
}

export function WorkshopChart({ result, data, select }: { select: (token: string) => void; result: ChartResult; data: ArtifactNodeData }) {
  const { points, column, size } = result;
  const type = data.chartType || "bar";
  const series = type === "line" || type === "area";
  const op = data.operation || "count";
  const caption = (op === "count" ? "Count" : (op === "sum" ? "Sum" : "Average") + " of " + data.measureColumn) + " by " + column;
  if (!points.length) return <p>No numeric values. Choose a measure in Dashboard.</p>;
  const values = points.map(p => p[1]);
  const min = Math.min(0, ...values), max = Math.max(0, ...values);
  const range = max - min || 1;
  const zero = 100 * -min / range;
  const y = (n: number) => 160 - (n - min) / range * 140;
  const x = (i: number) => points.length === 1 ? 250 : 14 + i * 472 / (points.length - 1);
  const path = points.map(([,v],i) => x(i) + "," + y(v)).join(" ");
  const total = values.reduce((a,b) => a + b, 0);
  let angle = 0;
  const stops = values.map((n,i) => {
    const start = angle;
    angle += n / (total || 1) * 360;
    return colors[i % colors.length] + " " + start + "deg " + angle + "deg";
  });
  const invalidDonut = min < 0 || !total;
  return <figure className="ws-chart" data-chart={type}>
    <figcaption>{caption}{size > points.length && " · " + (series ? "First " : "Top ") + points.length + " of " + size}</figcaption>
    {series && <svg viewBox="0 0 500 190" role="img" aria-label={caption}>
      {[0,1,2,3,4].map(i => <line key={i} x1="14" x2="486" y1={20+i*35} y2={20+i*35} stroke="#dce6ec" />)}
      {type === "area" && <polygon points={x(0)+","+y(0)+" "+path+" "+x(points.length-1)+","+y(0)} fill="#c2e7e8" />}
      <line x1="14" x2="486" y1={y(0)} y2={y(0)} stroke="#8199a8" />
      <polyline points={path} fill="none" stroke="#037889" strokeWidth="3" />
      {points.map(([label, v],i) => <circle key={result.tokens[i]} onClick={() => select(result.tokens[i])} cx={x(i)} cy={y(v)} r="4" fill="#006579"><title>{label} · {format.format(v)}</title></circle>)}
      <text x="14" y="184">{axisLabel(points[0][0])}</text>
      {points.length > 1 && <text x="486" y="184" textAnchor="end">{axisLabel(points[points.length-1][0])}</text>}
    </svg>}
    {type === "donut" && (invalidDonut ? <p>Use positive values for a donut chart.</p> :
      <aside className="ws-donut" role="img" aria-label={caption} style={{ background: "conic-gradient(" + stops.join(",") + ")" }}>
        <span>{op === "average" ? "Avg" : format.format(total)}</span>
      </aside>)}
    <section className="ws-values">
      {points.map(([name, count], i) => <div key={result.tokens[i]}>
        <button title={name} aria-label={"Filter " + column + " by " + (name || "(empty)")}
          onClick={() => select(result.tokens[i])}>{name || "(empty)"}</button>
        <div>{type === "bar" && <i style={{ marginLeft: (count < 0 ? zero + 100*count/range : zero) + "%", width: Math.abs(count)/range*100+"%", background: count < 0 ? "#af5438" : undefined }} />}
          {type === "donut" && <i style={{ width: 12, height: 12, background: colors[i%colors.length] }} />}</div>
        <b>{format.format(count)}</b>
      </div>)}
    </section>
  </figure>;
}
