import {useState} from "react";
import report from "./portfolio.json";

const pct=(x:number)=>(100*x).toFixed(2)+"%";

export function PortfolioStudy(){
  const [h,setH]=useState<keyof typeof report.horizons>("20");
  const [cost,setCost]=useState<"0"|"10"|"25">("10");
  const sample=report.horizons[h];
  const models=Object.entries(sample.costs[cost]);
  const values=models.flatMap(([,m])=>m.curve.map(point=>Number(point[1])));
  const low=Math.min(1,...values), high=Math.max(1,...values);
  const y=(v:number)=>78-74*(v-low)/(high-low||1);
  return <details>
    <summary>Portfolio backtest · Five-year history</summary>
    <div role="region" aria-label="Portfolio backtest">
      <p>{report.issuers} companies · {report.sessions} sessions · {report.first} to {report.last}</p>
      <div className="ws-row market-bar">
        <label>Rebalance interval<select value={h} onChange={e=>setH(e.target.value as typeof h)}>
          {Object.keys(report.horizons).map(k=><option key={k} value={k}>{k} trading {k==="1"?"session":"sessions"}</option>)}
        </select></label>
        <label>Trading cost per side<select value={cost} onChange={e=>setCost(e.target.value as typeof cost)}>
          {Object.keys(sample.costs).map(k=><option key={k} value={k}>{k} bps</option>)}
        </select></label>
      </div>
      <p>{sample.cycles} holding periods · {sample.first} to {sample.last} · Quarterly refits on 252 prior labeled sessions</p>
      <p>Up to 20 holdings. At rebalance each gets 5%, with at most 20% per sector. Unused cash earns zero. SPY is a buy-and-hold comparison.</p>
      <div className="market-grid">
        {models.map(([name,m])=><div key={name} role="group" aria-label={name+" portfolio"}>
          <h3>{name}</h3>
          <strong>Net return {pct(m.total)}</strong>
          <svg width="100%" height="82" viewBox="0 0 260 82" role="img" aria-label={name+" monthly wealth from $1"}>
            <path d={"M0 "+y(1)+"H260"} stroke="currentColor" strokeDasharray="4 4" opacity=".45"/>
            <polyline fill="none" stroke="currentColor" strokeWidth="2" points={[[0,y(1)],...m.curve.map((p,i)=>[260*(i+1)/m.curve.length,y(Number(p[1]))])].map(p=>p.join(",")).join(" ")}/>
          </svg>
          <p>Max drawdown {pct(m.drawdown)} · Annual volatility {pct(m.volatility)}</p>
          <small>Traded value / capital, cumulative {m.turnover.toFixed(1)}×</small>
        </div>)}
      </div>
      <p>Monthly wealth on a shared scale. Dashed line marks the initial $1. Returns include entry and liquidation costs and exclude dividends. Current constituents introduce survivorship bias.</p>
      <details><summary>Historical earnings coverage</summary>
        <p>Share of feature rows with a dated EPS surprise. Missing values are flagged. Estimates may have been revised.</p>
        {Object.entries(report.coverage).map(([year,value])=><p key={year}>{year} · {pct(value)}</p>)}
      </details>
    </div>
  </details>;
}
