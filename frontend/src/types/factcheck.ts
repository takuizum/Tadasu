// Mirrors backend/app/schemas.py. Change both together.

export type VerificationStatus =
  | "supported"
  | "partially_supported"
  | "contradicted"
  | "unverified";

export interface Segment {
  hash: string;
  text: string;
}

export interface CheckRequest {
  segments: Segment[];
}

export interface CheckJob {
  job_id: string;
}

export interface Claim {
  id: string;
  segment_hash: string;
  /** Offsets relative to the start of the segment's text */
  start: number;
  end: number;
  text: string;
  citation_keys: string[];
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
  evidence: Evidence[];
  suggestion: string | null;
}

// ---- frontend-only ----------------------------------------------------------------------

/** A result placed at absolute document positions (computed from the current segments). */
export interface PlacedResult extends VerificationResult {
  from: number;
  to: number;
}

// ---- user-added sources (backend: schemas.SourceInfo) ---------------------------------

export type SourceKind = "pdf" | "web";

export interface SourceInfo {
  id: number;
  kind: SourceKind;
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
  embedded: number;
  failed: number;
  unmatched: string[];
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
}

export interface CitationCandidate {
  citation_key: string;
  title: string;
  authors: string | null;
  year: number | null;
}
