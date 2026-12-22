import type { SystemDiagnostics, VerificationResult } from "../types/factcheck";

export interface Notice {
  key: string;
  level: "error" | "warning";
  message: string;
}

/** Diagnostics that already explain why LLM calls fail */
const LLM_CAUSES = new Set([
  "anthropic_key_missing",
  "gemini_key_missing",
  "openai_key_missing",
  "ollama_model_missing",
  "ollama_unreachable",
]);

/**
 * Problems to show above the results, errors first. Failures reported by individual checks
 * are added (each message once) unless the diagnostics already name the cause.
 */
export function buildNotices(
  diagnostics: SystemDiagnostics | null,
  results: Pick<VerificationResult, "error">[],
): Notice[] {
  const notices: Notice[] = (diagnostics?.issues ?? []).map((i) => ({
    key: i.code + i.message,
    level: i.level,
    message: i.message,
  }));
  const explained = diagnostics?.issues.some((i) => i.level === "error" && LLM_CAUSES.has(i.code));
  if (!explained) {
    for (const message of new Set(results.flatMap((r) => r.error ?? []))) {
      notices.push({ key: message, level: "error", message });
    }
  }
  return [
    ...notices.filter((n) => n.level === "error"),
    ...notices.filter((n) => n.level === "warning"),
  ];
}
