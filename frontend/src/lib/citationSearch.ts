import type {
  CitationSearchRequest,
  CitationSearchResponse,
  VerificationResult,
} from "../types/factcheck";

/** Only sentences the author has not given a source for */
export const canFindCitations = (r: Pick<VerificationResult, "claim" | "unverified_reason">) =>
  r.claim.citation_keys.length === 0 && r.unverified_reason !== "no_llm";

const END_RE = /[。．.!?！？]+\s*$/;
// No space before \cite after Japanese text: it would show in the output
const CJK_END_RE = /[\u3000-\u30ff\u3400-\u9fff\uff00-\uffef]$/;

export const isLatex = (doc: string) =>
  /\\(?:documentclass|begin\{document\}|(?:sub)*section\*?\{|[a-zA-Z]*cite[a-zA-Z]*\*?[[{])/.test(doc);

/** The sentence with the citation at its end, before the period: "…である [@key]。" */
export function withCitation(sentence: string, key: string, latex: boolean): string {
  const end = END_RE.exec(sentence)?.[0] ?? /\s*$/.exec(sentence)![0];
  const body = sentence.slice(0, sentence.length - end.length);
  const cite = latex ? `${CJK_END_RE.test(body) ? "" : "~"}\\cite{${key}}` : ` [@${key}]`;
  return body + cite + end;
}

/**
 * Asks for citations, at most `limit` sentences at a time: each is several LLM calls, and the
 * browser allows few connections to the server. Answers are kept until `clear`.
 */
export class CitationSearch {
  private answers = new Map<string, CitationSearchResponse>();
  private waiting: (() => void)[] = [];
  private running = 0;
  private generation = 0;

  constructor(
    private fetcher: (body: CitationSearchRequest) => Promise<CitationSearchResponse>,
    private limit = 2,
  ) {}

  private key = (q: CitationSearchRequest) => `${q.context ?? ""}\0${q.text}`;

  known(q: CitationSearchRequest): CitationSearchResponse | null {
    return this.answers.get(this.key(q)) ?? null;
  }

  /** null if `signal` was aborted before the request was sent */
  async find(q: CitationSearchRequest, signal?: AbortSignal): Promise<CitationSearchResponse | null> {
    if (this.running >= this.limit) await new Promise<void>((go) => this.waiting.push(go));
    else this.running++;
    try {
      if (signal?.aborted) return null;
      const known = this.known(q);
      if (known) return known;
      const generation = this.generation;
      const answer = await this.fetcher(q);
      // A failure is tried again next time; an answer from before `clear` is out of date
      if (!answer.message && generation === this.generation) this.answers.set(this.key(q), answer);
      return answer;
    } finally {
      const next = this.waiting.shift(); // takes over this place
      if (next) next();
      else this.running--;
    }
  }

  /** After sources or settings changed */
  clear(): void {
    this.generation++;
    this.answers.clear();
  }
}
