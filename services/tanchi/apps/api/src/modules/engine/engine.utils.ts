import type { EngineProduct } from "./engine.types.ts";
import {
  DEFAULT_RUN_TIMES,
  RUN_TIMES_BY_FREQUENCY,
} from "./engine.constants.ts";
import type { EngineRun } from "./repository/engine/engine.repository.ts";
import type { EngineRunStatusDto } from "./dto/response/index.ts";

export function computeNextRunAt(runsPerDay: number, now: Date): Date {
  const times = RUN_TIMES_BY_FREQUENCY[runsPerDay] ?? DEFAULT_RUN_TIMES;
  const sorted = [...times].sort((a, b) => a - b);
  const nextHour =
    sorted.find((hour) => hour > now.getHours()) ?? sorted[0] ?? 9;
  const next = new Date(now);
  next.setHours(nextHour, 0, 0, 0);
  if (next <= now) next.setDate(next.getDate() + 1);
  return next;
}

export function buildRunStatusDto(
  run: EngineRun | null,
  runsPerDay: number,
  now: Date
): EngineRunStatusDto {
  return {
    state: run === null ? "idle" : run.status,
    phase: run === null ? null : run.phase,
    counts: {
      sourced: run?.sourcedCount ?? 0,
      profiled: run?.profiledCount ?? 0,
      drafted: run?.draftedCount ?? 0,
    },
    startedAt: run?.startedAt?.toISOString() ?? null,
    finishedAt: run?.finishedAt?.toISOString() ?? null,
    lastRunAt:
      run === null
        ? null
        : (run.finishedAt ?? run.startedAt)?.toISOString() ?? null,
    nextRunAt: computeNextRunAt(runsPerDay, now).toISOString(),
  };
}

export function extractJson(text: string): unknown {
  const fenced = text.match(/```(?:json)?\s*([\s\S]*?)```/i);
  const candidate = fenced?.[1] ?? text;
  const start = candidate.indexOf("{");
  const end = candidate.lastIndexOf("}");
  if (start === -1 || end === -1 || end < start) {
    throw new Error("[engine] no JSON object found in LLM output");
  }
  return JSON.parse(candidate.slice(start, end + 1));
}

export function productLines(product: EngineProduct): ReadonlyArray<string> {
  const lines: string[] = [];
  if (product.name !== "") lines.push(`- Product name: ${product.name}`);
  if (product.sellingPoints.length > 0) {
    lines.push("- Selling points:");
    for (const point of product.sellingPoints) lines.push(`    - ${point}`);
  }
  if (product.applicationScenarios.length > 0) {
    lines.push("- Application scenarios:");
    for (const scenario of product.applicationScenarios) {
      lines.push(`    - ${scenario}`);
    }
  }
  if (product.parameters.length > 0) {
    lines.push("- Key parameters:");
    for (const parameter of product.parameters) {
      lines.push(`    - ${parameter.key}: ${parameter.value}`);
    }
  }
  if (product.images.length > 0) {
    lines.push(`- Product images: ${product.images.join(", ")}`);
  }
  return lines;
}

export function lengthBucket(body: string): string {
  const length = body.length;
  if (length < 400) return "short";
  if (length < 900) return "medium";
  return "long";
}

export function normalizeDomain(domain: string): string {
  return domain
    .trim()
    .toLowerCase()
    .replace(/^https?:\/\//, "")
    .replace(/^www\./, "")
    .replace(/\/.*$/, "");
}
