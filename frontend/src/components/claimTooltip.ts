import { suggest } from "../lib/api";
import { formatProbability, styleOf } from "../lib/confidence";
import { REVIEW_LABEL, reviewNote, scopeNote, STATUS_LABEL } from "../lib/labels";
import { LOADED_NOTE, loadLabel, unloadedKeys, type CitationLoader } from "../lib/loadCitations";
import { canSuggest, suggestRequest } from "../lib/suggestion";
import type { VerificationResult } from "../types/factcheck";

const MAX_EVIDENCE = 2;

// Only textContent is used: rationale, evidence and titles come from LLMs and web pages.
function el(tag: string, className: string, text?: string): HTMLElement {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(className: string, text: string, onClick: () => void): HTMLButtonElement {
  const node = el("button", className, text) as HTMLButtonElement;
  node.type = "button";
  node.addEventListener("mousedown", (e) => e.preventDefault()); // keep editor focus/selection
  node.addEventListener("click", onClick);
  return node;
}

/** The same as SuggestionBox.tsx, without React. The server keeps the rewrite, so making it
 * again in the other place does not call the LLM twice. */
function suggestionBox(r: VerificationResult, onApply: (suggestion: string) => void): HTMLElement {
  const box = el("div", "space-y-1");
  const ask = button(
    "rounded border border-blue-300 px-2 py-0.5 text-blue-700 hover:bg-blue-50 disabled:opacity-50",
    "修正案を作る",
    async () => {
      ask.disabled = true;
      ask.textContent = "作成中…";
      let message: string | null;
      try {
        const res = await suggest(suggestRequest(r));
        const { suggestion } = res;
        if (suggestion) {
          box.replaceChildren(
            el("p", "rounded bg-green-50 px-2 py-1 text-green-800", suggestion),
            button("rounded bg-blue-600 px-2 py-0.5 text-white hover:bg-blue-700", "修正案を適用", () =>
              onApply(suggestion),
            ),
          );
          return;
        }
        message = res.message;
      } catch (e) {
        message = (e as Error).message;
      }
      ask.disabled = false;
      ask.textContent = "修正案を作る";
      box.replaceChildren(ask, el("p", "text-slate-600", message ?? ""));
    },
  );
  box.append(ask);
  return box;
}

/** The same as CitationLoadBox.tsx, without React */
function loadBox(keys: string[], loader: CitationLoader): HTMLElement {
  const box = el("div", "space-y-1");
  const ask = button(
    "rounded border border-blue-300 px-2 py-0.5 text-blue-700 hover:bg-blue-50 disabled:opacity-50",
    loadLabel(keys),
    async () => {
      ask.disabled = true;
      ask.textContent = "読み込み中…";
      let message: string | null;
      try {
        message = await loader.load(keys);
      } catch (e) {
        message = (e as Error).message;
      }
      if (message === null) {
        box.replaceChildren(el("p", "text-slate-500", LOADED_NOTE));
        return;
      }
      ask.disabled = false;
      ask.textContent = loadLabel(keys);
      const note = el("p", "text-slate-600", `${message} `);
      note.append(button("text-blue-600 underline", "「資料」タブを開く", loader.openSources));
      box.replaceChildren(ask, note);
    },
  );
  box.append(ask);
  return box;
}

/** Hover card shown over a highlighted claim in the editor. */
export function renderClaimTooltip(
  r: VerificationResult,
  onApprove?: () => void,
  onApply?: (suggestion: string) => void,
  loader?: CitationLoader,
): HTMLElement {
  const style = styleOf(r);
  const root = el(
    "div",
    "w-80 space-y-2 rounded-lg border border-slate-200 bg-white p-3 text-xs text-slate-700 shadow-lg",
  );

  const head = el("div", "flex items-center gap-2");
  head.append(el("span", `rounded px-2 py-0.5 font-medium ${style.badgeClass}`, style.label));
  if (r.probability !== null) {
    head.append(el("span", "font-semibold text-slate-800", `正しい確率 ${formatProbability(r.probability)}`));
  }
  if (r.status !== "unverified") {
    head.append(el("span", "ml-auto text-slate-400", STATUS_LABEL[r.status].label));
  }
  root.append(head);

  if (r.probability !== null) {
    const bar = el("div", "h-1.5 overflow-hidden rounded bg-slate-100");
    const fill = el("div", `h-full ${style.barClass}`);
    fill.style.width = `${Math.round(r.probability * 100)}%`;
    bar.append(fill);
    root.append(bar);
  }

  root.append(el("p", "leading-relaxed", r.rationale));
  const scope = scopeNote(r);
  if (scope) root.append(el("p", "text-slate-400", scope));
  const unloaded = unloadedKeys(r);
  if (loader && unloaded.length) root.append(loadBox(unloaded, loader));

  const review = reviewNote(r);
  if (review) {
    const box = el("div", "rounded bg-amber-50 px-2 py-1 text-amber-900");
    box.append(el("span", "font-medium", `${REVIEW_LABEL}: `), document.createTextNode(review));
    root.append(box);
  }

  if (r.evidence.length > 0) {
    const list = el("ul", "space-y-1 border-t border-slate-100 pt-2");
    for (const [i, ev] of r.evidence.slice(0, MAX_EVIDENCE).entries()) {
      list.append(el("li", "truncate text-slate-500", `[${i + 1}] ${ev.source === "local" ? "📄" : "🌐"} ${ev.title}`));
    }
    if (r.evidence.length > MAX_EVIDENCE) {
      list.append(el("li", "text-slate-400", `ほか ${r.evidence.length - MAX_EVIDENCE} 件`));
    }
    root.append(list);
  }

  if (onApply && canSuggest(r)) root.append(suggestionBox(r, onApply));
  if (onApprove) {
    const foot = el("div", "flex items-center justify-end gap-2 border-t border-slate-100 pt-2");
    foot.append(el("span", "mr-auto text-slate-400", "問題なければ"));
    foot.append(
      button(
        "rounded bg-slate-700 px-2 py-0.5 text-white hover:bg-slate-900",
        "OK（今後は検証しない）",
        onApprove,
      ),
    );
    root.append(foot);
  }
  return root;
}
