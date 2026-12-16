import { describe, expect, it } from "vitest";
import type { ModelChoice, PullStatus, SystemDiagnostics } from "../types/factcheck";
import { isInstalled, pickModel, pullProgress, rememberClosed, shouldShowGuide } from "./setup";

const model = (id: string, embedding = false): ModelChoice => ({ id, label: id, embedding });
const pull = (completed: number, total: number) => ({ completed, total }) as PullStatus;

describe("first-run guide", () => {
  it("is shown until something is set up or it was closed", () => {
    const data = new Map<string, string>();
    const storage = {
      getItem: (k: string) => data.get(k) ?? null,
      setItem: (k: string, v: string) => void data.set(k, v),
    } as Storage;
    const diagnostics = (llm_configured: boolean) => ({ llm_configured }) as SystemDiagnostics;
    expect(shouldShowGuide(diagnostics(true), storage)).toBe(false);
    expect(shouldShowGuide(diagnostics(false), storage)).toBe(true);
    rememberClosed(storage);
    expect(shouldShowGuide(diagnostics(false), storage)).toBe(false);
  });

  it("keeps the current model, else picks the preferred one, else none", () => {
    const list = [model("qwen3-embedding:0.6b", true), model("big:27b"), model("qwen3:4b-instruct")];
    expect(pickModel("ollama", list, "big:27b")).toBe("big:27b");
    expect(pickModel("ollama", list, "gone")).toBe("qwen3:4b-instruct");
    expect(pickModel("ollama", list.slice(0, 2), "")).toBe("");
    expect(pickModel("ollama", list.slice(0, 1), "qwen3-embedding:0.6b")).toBe("");
  });

  it("finds installed models with or without the tag", () => {
    expect(isInstalled("bge-m3", [model("bge-m3:latest")])).toBe(true);
    expect(isInstalled("qwen3:4b", [model("qwen3:8b")])).toBe(false);
  });

  it("describes the progress of a download", () => {
    expect(pullProgress(pull(0, 0)).percent).toBeNull();
    expect(pullProgress(pull(320e6, 640e6))).toEqual({ percent: 50, text: "50%（320MB / 640MB）" });
    expect(pullProgress(pull(2.5e9, 2.5e9)).percent).toBe(99);
  });
});
