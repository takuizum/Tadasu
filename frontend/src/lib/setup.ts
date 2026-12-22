import type { LLMProvider, ModelChoice, PullStatus, SystemDiagnostics } from "../types/factcheck";

/** Same as RECOMMENDED_LLM in backend/app/routes_setup.py */
export const RECOMMENDED_OLLAMA = "qwen3:4b-instruct";

/** Chosen for the user when the service offers it */
const PREFERRED: Record<LLMProvider, string> = {
  anthropic: "claude-opus-5-5",
  gemini: "gemini-4-hydrogen",
  openai: "", // each service names its models differently
  ollama: RECOMMENDED_OLLAMA,
};

const CLOSED_KEY = "tadasu.setupClosed";

/** Only someone who has set up nothing yet, and only until they close it once */
export function shouldShowGuide(
  diagnostics: SystemDiagnostics,
  storage: Storage = localStorage,
): boolean {
  return !diagnostics.llm_configured && storage.getItem(CLOSED_KEY) === null;
}

export function rememberClosed(storage: Storage = localStorage): void {
  storage.setItem(CLOSED_KEY, "1");
}

/** The current choice if it is offered, else the preferred model, else none (user picks) */
export function pickModel(provider: LLMProvider, models: ModelChoice[], current: string): string {
  const ids = models.filter((m) => !m.embedding).map((m) => m.id);
  if (current && ids.includes(current)) return current;
  return ids.includes(PREFERRED[provider]) ? PREFERRED[provider] : "";
}

/** Ollama lists "name" as "name:latest" */
export function isInstalled(model: string, models: ModelChoice[]): boolean {
  return models.some((m) => m.id === model || m.id === `${model}:latest`);
}

export function pullProgress(s: PullStatus): { percent: number | null; text: string } {
  if (s.total === 0) return { percent: null, text: "準備しています…" };
  // Rounded down: 100% while Ollama still verifies the file would look stuck
  const percent = Math.min(99, Math.floor((s.completed / s.total) * 100));
  const size = (bytes: number) =>
    bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)}GB` : `${Math.round(bytes / 1e6)}MB`;
  return { percent, text: `${percent}%（${size(s.completed)} / ${size(s.total)}）` };
}
