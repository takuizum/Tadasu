import { formatProbability, styleOf } from "../lib/confidence";
import { STATUS_LABEL } from "../lib/labels";
import type { VerificationResult } from "../types/factcheck";

const MAX_EVIDENCE = 2;

// Only textContent is used: rationale, evidence and titles come from LLMs and web pages.
function el(tag: string, className: string, text?: string): HTMLElement {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

/** Hover card shown over a highlighted claim in the editor. */
export function renderClaimTooltip(r: VerificationResult, onApprove?: () => void): HTMLElement {
  const style = styleOf(r.probability);
  const root = el(
    "div",
    "w-80 space-y-2 rounded-lg border border-slate-200 bg-white p-3 text-xs text-slate-700 shadow-lg",
  );

  const head = el("div", "flex items-center gap-2");
  head.append(el("span", `rounded px-2 py-0.5 font-medium ${style.badgeClass}`, style.label));
  if (r.probability !== null) {
    head.append(el("span", "font-semibold text-slate-800", `正しい確率 ${formatProbability(r.probability)}`));
  }
  head.append(el("span", "ml-auto text-slate-400", STATUS_LABEL[r.status].label));
  root.append(head);

  if (r.probability !== null) {
    const bar = el("div", "h-1.5 overflow-hidden rounded bg-slate-100");
    const fill = el("div", `h-full ${style.barClass}`);
    fill.style.width = `${Math.round(r.probability * 100)}%`;
    bar.append(fill);
    root.append(bar);
  }

  root.append(el("p", "leading-relaxed", r.rationale));

  if (r.evidence.length > 0) {
    const list = el("ul", "space-y-1 border-t border-slate-100 pt-2");
    for (const ev of r.evidence.slice(0, MAX_EVIDENCE)) {
      list.append(el("li", "truncate text-slate-500", `${ev.source === "local" ? "📄" : "🌐"} ${ev.title}`));
    }
    if (r.evidence.length > MAX_EVIDENCE) {
      list.append(el("li", "text-slate-400", `ほか ${r.evidence.length - MAX_EVIDENCE} 件`));
    }
    root.append(list);
  }

  if (r.suggestion) {
    const box = el("div", "rounded bg-green-50 px-2 py-1 text-green-800");
    box.append(el("span", "font-medium", "修正案: "), document.createTextNode(r.suggestion));
    root.append(box);
  }
  if (onApprove) {
    const foot = el("div", "flex items-center justify-end gap-2 border-t border-slate-100 pt-2");
    foot.append(el("span", "mr-auto text-slate-400", "問題なければ"));
    const ok = el(
      "button",
      "rounded bg-slate-700 px-2 py-0.5 text-white hover:bg-slate-900",
      "OK（今後は検証しない）",
    ) as HTMLButtonElement;
    ok.type = "button";
    ok.addEventListener("mousedown", (e) => e.preventDefault()); // keep editor focus/selection
    ok.addEventListener("click", onApprove);
    foot.append(ok);
    root.append(foot);
  }
  return root;
}
