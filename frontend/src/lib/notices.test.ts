import { describe, expect, it } from "vitest";
import type { DiagnosticIssue, SystemDiagnostics } from "../types/factcheck";
import { buildNotices } from "./notices";

const diagnostics = (...issues: DiagnosticIssue[]): SystemDiagnostics => ({
  llm_configured: true,
  llm_label: "ollama/x",
  has_any_sources: true,
  local_sources_count: 1,
  search_provider: "none",
  issues,
});

describe("buildNotices", () => {
  it("is empty when nothing is wrong", () => {
    expect(buildNotices(null, [])).toEqual([]);
    expect(buildNotices(diagnostics(), [{ error: null }])).toEqual([]);
  });

  it("shows each check error once, before warnings", () => {
    const d = diagnostics({ level: "warning", code: "no_evidence_sources", message: "資料なし" });
    const notices = buildNotices(d, [{ error: "時間切れ" }, { error: "時間切れ" }, { error: null }]);
    expect(notices.map((n) => n.message)).toEqual(["時間切れ", "資料なし"]);
  });

  it("drops check errors when the diagnostics already name the cause", () => {
    const d = diagnostics({ level: "error", code: "ollama_unreachable", message: "接続できません" });
    expect(buildNotices(d, [{ error: "失敗" }]).map((n) => n.message)).toEqual(["接続できません"]);
  });

  it("keeps check errors when the diagnosed error is unrelated", () => {
    const d = diagnostics({ level: "error", code: "tavily_key_missing", message: "Tavily" });
    expect(buildNotices(d, [{ error: "失敗" }])).toHaveLength(2);
  });
});
