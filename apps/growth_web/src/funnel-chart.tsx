import { type CSSProperties } from "react";

export interface FunnelStep {
  label: string;
  value: number;
}

export default function FunnelChart({ steps }: { steps: FunnelStep[] }) {
  const peak = Math.max(1, steps[0]?.value ?? 1);

  return (
    <ol className="funnel-chart" aria-label="获客漏斗">
      {steps.map((step, index) => {
        const width = Math.max(12, Math.round((step.value / peak) * 100));
        const delta = index === 0 ? null : step.value - steps[index - 1].value;
        return (
          <li
            className={`funnel-chart-step ${step.label === "转人工" ? "funnel-chart-step-handoff" : ""}`}
            key={step.label}
            style={{ "--funnel-width": width + "%" } as CSSProperties}
          >
            <span className="funnel-chart-label">{step.label}</span>
            <strong>{step.value}</strong>
            {delta !== null && delta !== 0 && (
              <span className={`funnel-chart-delta ${delta > 0 ? "up" : "down"}`}>
                {delta > 0 ? "+" + delta : String(delta)}
              </span>
            )}
          </li>
        );
      })}
    </ol>
  );
}
