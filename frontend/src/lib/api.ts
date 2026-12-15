import type { CitationCandidate, PaperpileStatus, SourceInfo } from "../types/factcheck";

/** fetch that throws with the backend's `detail` message on non-2xx responses. */
async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, init);
  } catch {
    throw new Error("サーバーに接続できませんでした（サーバーが起動しているか確認してください）。");
  }
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      // non-JSON error body: keep the status text
    }
    throw new Error(detail);
  }
  return (res.status === 204 ? undefined : await res.json()) as T;
}

export const listSources = () => request<SourceInfo[]>("/api/sources");

export const addUrlSource = (url: string) =>
  request<SourceInfo>("/api/sources/url", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url }),
  });

export const uploadPdfSource = (file: File) =>
  request<SourceInfo>(`/api/sources/pdf?filename=${encodeURIComponent(file.name)}`, {
    method: "POST",
    headers: { "Content-Type": "application/pdf" },
    body: file,
  });

export const deleteSource = (id: number) =>
  request<void>(`/api/sources/${id}`, { method: "DELETE" });

export const getPaperpileStatus = () => request<PaperpileStatus>("/api/papers/status");

export const syncPaperpile = () =>
  request<PaperpileStatus>("/api/papers/sync", { method: "POST" });

export const listCitations = () => request<CitationCandidate[]>("/api/papers/citations");
