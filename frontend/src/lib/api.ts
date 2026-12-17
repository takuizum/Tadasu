import type {
  CitationCandidate,
  CitationSearchRequest,
  CitationSearchResponse,
  ConnectionTarget,
  ConnectionTestResult,
  LLMProvider,
  ModelList,
  LibrarySelection,
  PaperpileLibrary,
  PaperpileStatus,
  PullStatus,
  SettingsInfo,
  SettingsUpdate,
  SourceInfo,
  SuggestRequest,
  SuggestResponse,
  SystemDiagnostics,
} from "../types/factcheck";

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
      // FastAPI's own validation errors are a list of English messages
      else if (Array.isArray(body.detail)) detail = "入力内容が正しくありません。Tadasu を更新したばかりなら、終了して起動し直してください。";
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

export const setSourceKey = (id: number, citation_key: string) =>
  request<SourceInfo>(`/api/sources/${id}/key`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ citation_key }),
  });

export const deleteSource = (id: number) =>
  request<void>(`/api/sources/${id}`, { method: "DELETE" });

export const getPaperpileStatus = () => request<PaperpileStatus>("/api/papers/status");

export const syncPaperpile = () =>
  request<PaperpileStatus>("/api/papers/sync", { method: "POST" });

export const listCitations = () => request<CitationCandidate[]>("/api/papers/citations");

export const suggest = (body: SuggestRequest) =>
  request<SuggestResponse>("/api/suggest", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

export const findCitations = (body: CitationSearchRequest) =>
  request<CitationSearchResponse>("/api/cite", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

export const getDiagnostics = () => request<SystemDiagnostics>("/api/diagnostics");

export const getSettings = () => request<SettingsInfo>("/api/settings");

export const updateSettings = (changes: SettingsUpdate) =>
  request<SettingsInfo>("/api/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(changes),
  });

/** Try a service with a fixed sample and the given unsaved changes; nothing is saved */
export const testConnection = (target: ConnectionTarget, changes: SettingsUpdate) =>
  request<ConnectionTestResult>("/api/settings/test", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target, changes }),
  });

/** Models the service offers, with the given unsaved changes (key, URL) */
export const listModels = (provider: LLMProvider, changes: SettingsUpdate) =>
  request<ModelList>("/api/settings/models", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ provider, changes }),
  });

/** Start downloading an Ollama model; it goes on when the page is closed */
export const startPull = (model: string) =>
  request<PullStatus>("/api/setup/ollama/pull", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model }),
  });

export const getPull = (model: string) =>
  request<PullStatus>(`/api/setup/ollama/pull?model=${encodeURIComponent(model)}`);

export const getPaperpileLibrary = () => request<PaperpileLibrary>("/api/papers/library");

export const selectPapers = (selection: LibrarySelection) =>
  request<PaperpileStatus>("/api/papers/library/selection", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(selection),
  });

export const findPaperpileFolders = () => request<string[]>("/api/setup/paperpile-folders");
