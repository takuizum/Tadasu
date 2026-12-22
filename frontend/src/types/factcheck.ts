// Mirrors backend/app/schemas.py. Change both together.

export type VerificationStatus =
  | "supported"
  | "partially_supported"
  | "contradicted"
  | "unverified";

export interface Segment {
  hash: string;
  text: string;
  /** A span the user selected: checked as one claim, without the automatic filter */
  forced?: boolean;
  /** Paragraph around a forced span, given to the verifier */
  context?: string | null;
  /** Citations under the heading the segment is in: for its sentences without their own */
  scope?: string | null;
}

export interface CheckRequest {
  segments: Segment[];
  /** Claim texts the user marked OK: not verified until their text changes */
  skip?: string[];
}

export interface CheckJob {
  job_id: string;
}

/** Claims finished so far in one check, out of all the claims it found */
export interface CheckProgress {
  done: number;
  total: number;
}

export interface Claim {
  id: string;
  segment_hash: string;
  /** Offsets relative to the start of the segment's text */
  start: number;
  end: number;
  text: string;
  citation_keys: string[];
  /** The keys come from under the heading, not from the sentence */
  section_citation: boolean;
}

export interface Evidence {
  source: "local" | "web";
  title: string;
  snippet: string;
  url: string | null;
  pdf_url: string | null;
  citation_key: string | null;
  score: number;
}

export interface VerificationResult {
  claim: Claim;
  status: VerificationStatus;
  /** 0 = no change needed … 3 = rewrite strongly recommended */
  rewrite_priority: number;
  rationale: string;
  /** Probability (0-1) the claim is true given the evidence; null = not judged. */
  probability: number | null;
  /**
   * Why a claim is "unverified". "inconclusive" is a verdict: the LLM read the evidence and
   * could not decide from it. In the other cases no LLM has judged the claim.
   */
  unverified_reason: "inconclusive" | "no_evidence" | "citation_missing" | "no_llm" | "error" | null;
  /**
   * Cited keys with no text in the library. A claim with citations is checked against the cited
   * papers only; when all are missing it is not checked ("citation_missing").
   */
  missing_citations: string[];
  /** The sentence before the claim, if it was read together with it */
  context: string | null;
  evidence: Evidence[];
  /** The first this many items of `evidence` are the ones the verdict relies on */
  used_evidence: number;
  /**
   * "supported", but the second opinion (NLI model) sees a contradiction; or the claim cites
   * papers that do not settle it (unverified_reason "inconclusive"). See labels.reviewNote.
   */
  needs_review: boolean;
  /** Set when checking failed (LLM or connection problem), as opposed to "no evidence" */
  error: string | null;
}

/** Ask for a rewrite of a claim, with the verdict and evidence the page already has */
export interface SuggestRequest {
  text: string;
  rationale: string;
  evidence: Evidence[];
}

export interface SuggestResponse {
  suggestion: string | null;
  /** Why there is no suggestion */
  message: string | null;
}

/** Find papers to cite for a sentence without a citation */
export interface CitationSearchRequest {
  text: string;
  /** VerificationResult.context */
  context: string | null;
}

/** A paper and what it says about the sentence. "contradicted" ones are included. */
export interface CitationSuggestion {
  citation_key: string;
  title: string;
  status: VerificationStatus;
  probability: number | null;
  rationale: string;
  needs_review: boolean;
  evidence: Evidence[];
}

export interface CitationSearchResponse {
  candidates: CitationSuggestion[];
  /** Papers compared with the sentence, including those not listed */
  checked: number;
  /** What went wrong, if anything */
  message: string | null;
}

// ---- frontend-only ----------------------------------------------------------------------

/** A result placed at absolute document positions (computed from the current segments). */
export interface PlacedResult extends VerificationResult {
  /** Unique per document placement (two identical paragraphs have different `from` offsets) */
  key: string;
  from: number;
  to: number;
  /** Result of a range the user selected for checking (frontend only) */
  manual: boolean;
}

// ---- user-added sources (backend: schemas.SourceInfo) ---------------------------------

export type SourceKind = "pdf" | "web";

export interface SourceInfo {
  id: number;
  kind: SourceKind;
  /** Cited as [@key], like a paper */
  citation_key: string;
  title: string;
  url: string | null;
  chunks: number;
  /** unix seconds */
  added_at: number;
}

// ---- Paperpile library status & sync (backend: schemas.PaperpileStatus) -----------------

export interface PaperpileSyncStats {
  indexed: number;
  unchanged: number;
  relinked: number;
  bib_indexed: number;
  removed: number;
  failed: number;
  unmatched: string[];
}

/** References listed, or PDFs read, so far; `total` is 0 until known */
export interface PaperpileProgress {
  listing: boolean;
  done: number;
  total: number;
}

export interface PaperpileStatus {
  configured: boolean;
  auto_sync: boolean;
  pdf_dir: string | null;
  bib_source: string | null;
  total_papers: number;
  pdf_papers: number;
  bib_only_papers: number;
  linked_papers: number;
  unmatched_pdfs: number;
  total_chunks: number;
  last_synced_at: number | null;
  last_sync: PaperpileSyncStats | null;
  uses_api: boolean;
  /** References in the list from the Paperpile API, and those used as evidence */
  library_total: number;
  library_selected: number;
  /** unix seconds */
  library_refreshed_at: number | null;
  /** null: nothing is being read from the Paperpile API */
  progress: PaperpileProgress | null;
  sync_error: string | null;
}

/** A reference at Paperpile; only selected ones are read and used as evidence */
export interface LibraryItem {
  id: string;
  citation_key: string;
  title: string | null;
  authors: string | null;
  year: number | null;
  /** ids */
  folders: string[];
  has_pdf: boolean;
  selected: boolean;
  /** What is indexed */
  content: "pdf" | "abstract" | null;
  /** The PDF in Paperpile's viewer */
  view_url: string | null;
}

export interface PaperpileLibrary {
  items: LibraryItem[];
  /** id → name with parents, "Statistics / IRT" */
  folders: Record<string, string>;
}

export interface LibrarySelection {
  add?: string[];
  remove?: string[];
}

export interface CitationCandidate {
  citation_key: string;
  title: string;
  authors: string | null;
  year: number | null;
}

// ---- system diagnostics (backend: schemas.SystemDiagnostics) ----------------------------

export interface DiagnosticIssue {
  level: "error" | "warning";
  code: string;
  message: string;
}

export interface SystemDiagnostics {
  llm_configured: boolean;
  llm_label: string | null;
  has_any_sources: boolean;
  local_sources_count: number;
  search_provider: string;
  issues: DiagnosticIssue[];
}

// ---- first-run guide (backend: schemas.PullStatus) ----------------------------------------

/** Download of an Ollama model. Sizes in bytes, 0 until known. */
export interface PullStatus {
  model: string;
  state: "none" | "running" | "done" | "failed";
  completed: number;
  total: number;
  message: string | null;
}

// ---- settings tab (backend: schemas.SettingsInfo / SettingsUpdate) ----------------------

/** "gemini" (native API) only for settings made before; the app offers the other three */
export type LLMProvider = "anthropic" | "openai" | "ollama" | "gemini";
export type SearchProvider = "none" | "tavily" | "semantic_scholar";

export interface EditableSettings {
  strict_llm_provider: LLMProvider;
  strict_llm_model: string | null;
  light_llm_provider: LLMProvider;
  light_llm_model: string | null;
  ollama_base_url: string;
  openai_base_url: string;
  llm_timeout_seconds: number;
  paperpile_dir: string | null;
  paperpile_bib: string | null;
  paperpile_auto_sync: boolean;
  search_provider: SearchProvider;
  embedding_model: string | null;
  reranker_model: string | null;
  nli_check: boolean;
  vector_min_similarity: number;
  reranker_min_score: number;
  evidence_per_source: number;
  max_evidence: number;
  max_concurrent_claims: number;
  ollama_num_ctx: number;
}

/** Whether each secret has a value; the backend never sends the values */
export interface SecretsSet {
  anthropic_api_key: boolean;
  gemini_api_key: boolean;
  openai_api_key: boolean;
  tavily_api_key: boolean;
  semantic_scholar_api_key: boolean;
  paperpile_bib_url: boolean;
  paperpile_api_key: boolean;
}

export interface SettingsInfo {
  values: EditableSettings;
  defaults: EditableSettings;
  secrets_set: SecretsSet;
  /** Fields fixed by environment variables */
  overridden: string[];
  env_path: string;
}

/** Only changed fields are sent; "" clears a value */
export type SettingsUpdate = Partial<EditableSettings> & { [K in keyof SecretsSet]?: string };

export type ConnectionTarget = "strict_llm" | "light_llm" | "search" | "paperpile";

export interface ConnectionTestResult {
  ok: boolean;
  message: string;
}

export interface ModelChoice {
  id: string;
  label: string;
  /** For vector search; cannot answer */
  embedding: boolean;
}

export interface ModelList {
  ok: boolean;
  models: ModelChoice[];
  /** Why there is no list */
  message: string | null;
}
