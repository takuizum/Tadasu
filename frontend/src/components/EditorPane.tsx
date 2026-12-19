import { markdown } from "@codemirror/lang-markdown";
import { EditorState, Prec, RangeSet, StateEffect, StateField } from "@codemirror/state";
import {
  closeHoverTooltips,
  Decoration,
  type DecorationSet,
  EditorView,
  gutter,
  GutterMarker,
  hoverTooltip,
  keymap,
} from "@codemirror/view";
import { basicSetup } from "codemirror";
import { forwardRef, useEffect, useImperativeHandle, useRef } from "react";
import { createCitationCompletionSource } from "../lib/citations";
import { styleOf } from "../lib/confidence";
import type { ManualRange } from "../lib/segments";
import type { CitationCandidate, PlacedResult } from "../types/factcheck";
import type { CitationLoader } from "../lib/loadCitations";
import { renderClaimTooltip } from "./claimTooltip";

export interface EditorHandle {
  /** Replace [from, to) only if it still contains `expected`. Returns false if stale. */
  replace(from: number, to: number, expected: string, text: string): boolean;
  /** Register the current selection as a manual check range. Returns false if empty. */
  addManualFromSelection(): boolean;
  /** Toggle check-exclusion for the line(s) covered by the current cursor / selection. */
  toggleExcludedAtCursor(): boolean;
  setManualEnabled(id: string, enabled: boolean): void;
  removeManual(id: string): void;
  /** Move the cursor to `pos` and scroll it into view */
  reveal(pos: number): void;
  /** Replace the whole document (e.g. a file was opened); clears results, manual ranges, and exclusions */
  load(doc: string): void;
}

interface Props {
  initialDoc: string;
  /** Manual ranges restored with `initialDoc` */
  initialManual: ManualRange[];
  /** 1-based line numbers excluded from checking, restored with `initialDoc` */
  initialExcluded: number[];
  results: PlacedResult[];
  /** Document text the result positions were computed against */
  sourceDoc: string;
  activeId: string | null;
  citations?: CitationCandidate[];
  onChange(doc: string, sentenceEnded: boolean): void;
  onCursor(pos: number, hasSelection: boolean): void;
  /** Manual ranges after they were added, toggled, removed or moved by an edit */
  onManualChange(ranges: ManualRange[]): void;
  /** 1-based excluded line numbers after they were toggled or moved by an edit */
  onExcludedChange(lines: number[]): void;
  /** OK pressed on a hover card */
  onApprove(result: PlacedResult): void;
  /** A rewrite made on a hover card is to be applied */
  onApply(result: PlacedResult, suggestion: string): void;
  /** ⌘S / Ctrl+S */
  onSave(): void;
  /** "Load the cited papers" on a hover card */
  citationLoader: CitationLoader;
}

const setDecorations = StateEffect.define<DecorationSet>();

// Decorations follow edits via mapping until the next result set replaces them.
const decorationField = StateField.define<DecorationSet>({
  create: () => Decoration.none,
  update(deco, tr) {
    deco = deco.map(tr.changes);
    for (const e of tr.effects) if (e.is(setDecorations)) deco = e.value;
    return deco;
  },
  provide: (f) => EditorView.decorations.from(f),
});

// ---- manual check ranges: kept in the editor so they follow edits ----------------------

const addManual = StateEffect.define<ManualRange>();
const updateManual = StateEffect.define<{ id: string; enabled: boolean | null }>(); // null = remove
const resetManual = StateEffect.define<ManualRange[]>();

const manualField = StateField.define<ManualRange[]>({
  create: () => [],
  update(ranges, tr) {
    let next = ranges;
    if (tr.docChanged) {
      next = ranges
        .map((r) => ({
          ...r,
          from: tr.changes.mapPos(r.from, 1),
          to: tr.changes.mapPos(r.to, -1),
        }))
        .filter((r) => r.to > r.from); // the whole range was deleted
    }
    for (const e of tr.effects) {
      if (e.is(resetManual)) next = e.value;
      if (e.is(addManual)) next = [...next, e.value].sort((a, b) => a.from - b.from);
      if (e.is(updateManual)) {
        const { id, enabled } = e.value;
        next =
          enabled === null
            ? next.filter((r) => r.id !== id)
            : next.map((r) => (r.id === id ? { ...r, enabled } : r));
      }
    }
    return next;
  },
  provide: (f) =>
    EditorView.decorations.from(f, (ranges) =>
      Decoration.set(
        ranges
          .filter((r) => r.enabled)
          .map((r) => Decoration.mark({ class: "fc-manual" }).range(r.from, r.to)),
        true,
      ),
    ),
});

let manualSeq = 0;
// Unique across reloads, since ranges are restored from the autosave
const newManualId = () => `m${Date.now().toString(36)}-${++manualSeq}`;

// ---- excluded lines: toggled via gutter click or ⌘⇧X, kept in the editor to follow edits ----

class SkipMarker extends GutterMarker {
  toDOM() {
    const el = document.createElement("span");
    el.className = "fc-skip-marker";
    el.textContent = "–";
    el.title = "チェック除外中（クリックで解除）";
    return el;
  }
}

const skipMarker = new SkipMarker();
const toggleExcludedLines = StateEffect.define<number[]>(); // line.from positions
const resetExcludedLines = StateEffect.define<number[]>(); // 1-based line numbers

function buildExcludedSet(positions: Iterable<number>): RangeSet<GutterMarker> {
  const unique = [...new Set(positions)].sort((a, b) => a - b);
  return RangeSet.of(unique.map((pos) => skipMarker.range(pos)));
}

function excludedPositions(set: RangeSet<GutterMarker>): number[] {
  const out: number[] = [];
  const iter = set.iter();
  while (iter.value) {
    out.push(iter.from);
    iter.next();
  }
  return out;
}

function excludedLineNumbers(state: EditorState): number[] {
  const set = state.field(excludedField);
  const nums: number[] = [];
  const iter = set.iter();
  while (iter.value) {
    nums.push(state.doc.lineAt(iter.from).number);
    iter.next();
  }
  return nums;
}

const excludedField = StateField.define<RangeSet<GutterMarker>>({
  create: () => RangeSet.empty,
  update(set, tr) {
    let next = set;
    if (tr.docChanged) {
      const mapped = set.map(tr.changes);
      const snapped: number[] = [];
      const iter = mapped.iter();
      while (iter.value) {
        snapped.push(tr.state.doc.lineAt(iter.from).from);
        iter.next();
      }
      next = buildExcludedSet(snapped);
    }
    for (const e of tr.effects) {
      if (e.is(resetExcludedLines)) {
        const positions = e.value
          .filter((n) => n >= 1 && n <= tr.state.doc.lines)
          .map((n) => tr.state.doc.line(n).from);
        next = buildExcludedSet(positions);
      }
      if (e.is(toggleExcludedLines)) {
        const current = new Set(excludedPositions(next));
        const targets = e.value.map((pos) => tr.state.doc.lineAt(pos).from);
        const allExcluded = targets.every((p) => current.has(p));
        for (const p of targets) {
          if (allExcluded) current.delete(p);
          else current.add(p);
        }
        next = buildExcludedSet(current);
      }
    }
    return next;
  },
  provide: (f) =>
    EditorView.decorations.from(f, (set) => {
      const decos = excludedPositions(set).map((pos) =>
        Decoration.line({ class: "fc-excluded-line" }).range(pos),
      );
      return Decoration.set(decos, true);
    }),
});

const skipGutter = gutter({
  class: "cm-skip-gutter",
  markers: (v) => v.state.field(excludedField),
  initialSpacer: () => skipMarker,
  domEventHandlers: {
    mousedown(view, line) {
      view.dispatch({ effects: toggleExcludedLines.of([line.from]) });
      return true;
    },
  },
});

function toggleSelectionExcluded(view: EditorView): boolean {
  const { from, to } = view.state.selection.main;
  const startLine = view.state.doc.lineAt(from).number;
  const endLine = view.state.doc.lineAt(to).number;
  const lineStarts: number[] = [];
  for (let n = startLine; n <= endLine; n++) {
    lineStarts.push(view.state.doc.line(n).from);
  }
  view.dispatch({ effects: toggleExcludedLines.of(lineStarts) });
  return true;
}

const SENTENCE_END_RE = /[。．！？!?.]\s*$/;

function buildDecorations(results: PlacedResult[], activeId: string | null): DecorationSet {
  const ranges = results
    .filter((r) => r.to > r.from)
    .map((r) => {
      // Only doubtful claims are colored; the rest stay plain but still answer hover
      const classes = [styleOf(r).editorClass, r.key === activeId ? "fc-active" : ""];
      return Decoration.mark({
        class: classes.filter(Boolean).join(" "),
        result: r, // read back by the hover tooltip
      }).range(r.from, r.to);
    });
  return Decoration.set(ranges, true);
}

/** Where the claim is now: an edit before it moves it while its hover card stays open. */
function currentRange(view: EditorView, result: PlacedResult, from: number, to: number) {
  let best = { from, to };
  let distance = Infinity;
  view.state.field(decorationField).between(0, view.state.doc.length, (f, t, value) => {
    const same = (value.spec.result as PlacedResult).claim.text === result.claim.text;
    if (same && Math.abs(f - from) < distance) {
      best = { from: f, to: t };
      distance = Math.abs(f - from);
    }
  });
  return best;
}

// Hover card: find the highlight under the pointer in the (edit-mapped) decorations, so the
// card follows the text even before the next check recomputes positions.
function claimHover(
  onApprove: (r: PlacedResult) => void,
  onApply: (r: PlacedResult, suggestion: string) => void,
  loader: CitationLoader,
) {
  return hoverTooltip(
  (view, pos, side) => {
    let found: { from: number; to: number; result: PlacedResult } | null = null;
    view.state.field(decorationField).between(pos, pos, (from, to, value) => {
      if ((from < pos || (from === pos && side > 0)) && (to > pos || (to === pos && side < 0))) {
        found = { from, to, result: value.spec.result as PlacedResult };
        return false;
      }
    });
    if (!found) return null;
    const { from, to, result } = found as { from: number; to: number; result: PlacedResult };
    return {
      pos: from,
      end: to,
      above: true,
      create: () => ({
        dom: renderClaimTooltip(
          result,
          () => {
            onApprove(result);
            view.dispatch({ effects: closeHoverTooltips });
          },
          (suggestion) => {
            onApply({ ...result, ...currentRange(view, result, from, to) }, suggestion);
            view.dispatch({ effects: closeHoverTooltips });
          },
          loader,
        ),
      }),
    };
  },
  { hoverTime: 250 },
  );
}

function addSelection(view: EditorView): boolean {
  const { from, to } = view.state.selection.main;
  const text = view.state.sliceDoc(from, to);
  if (!text.trim()) return false;
  // Trim whitespace so the range covers just the text
  const start = from + (text.length - text.trimStart().length);
  const end = to - (text.length - text.trimEnd().length);
  view.dispatch({
    effects: addManual.of({ id: newManualId(), from: start, to: end, enabled: true }),
  });
  return true;
}

export const EditorPane = forwardRef<EditorHandle, Props>(function EditorPane(
  {
    initialDoc,
    initialManual,
    initialExcluded,
    results,
    sourceDoc,
    activeId,
    citations = [],
    onChange,
    onCursor,
    onManualChange,
    onExcludedChange,
    onApprove,
    onApply,
    onSave,
    citationLoader,
  },
  ref,
) {
  const hostRef = useRef<HTMLDivElement>(null);
  const viewRef = useRef<EditorView | null>(null);
  const callbacks = useRef({
    onChange,
    onCursor,
    onManualChange,
    onExcludedChange,
    onApprove,
    onApply,
    onSave,
    citationLoader,
  });
  callbacks.current = {
    onChange,
    onCursor,
    onManualChange,
    onExcludedChange,
    onApprove,
    onApply,
    onSave,
    citationLoader,
  };
  const citationsRef = useRef<CitationCandidate[]>(citations);
  citationsRef.current = citations;

  useEffect(() => {
    const citationAutocomplete = createCitationCompletionSource(() => citationsRef.current);
    const view = new EditorView({
      parent: hostRef.current!,
      state: EditorState.create({
        doc: initialDoc,
        extensions: [
          excludedField,
          skipGutter,
          basicSetup,
          markdown(),
          EditorState.languageData.of(() => [{ autocomplete: citationAutocomplete }]),
          EditorView.lineWrapping,
          decorationField,
          manualField,
          claimHover(
            (r) => callbacks.current.onApprove(r),
            (r, suggestion) => callbacks.current.onApply(r, suggestion),
            {
              load: (keys) => callbacks.current.citationLoader.load(keys),
              openSources: () => callbacks.current.citationLoader.openSources(),
            },
          ),
          // Above basicSetup's keymaps so the browser's own ⌘S never fires
          Prec.high(
          keymap.of([
            {
              key: "Mod-Shift-Enter",
              run: (v) => addSelection(v),
            },
            {
              key: "Mod-Shift-x",
              preventDefault: true,
              run: (v) => toggleSelectionExcluded(v),
            },
            {
              key: "Mod-s",
              preventDefault: true,
              run: () => {
                callbacks.current.onSave();
                return true;
              },
            },
          ])),
          EditorView.updateListener.of((u) => {
            if (u.docChanged) {
              let inserted = "";
              u.changes.iterChanges((_a, _b, _c, _d, text) => (inserted += text.toString()));
              callbacks.current.onChange(u.state.doc.toString(), SENTENCE_END_RE.test(inserted));
            }
            if (u.selectionSet || u.docChanged) {
              const sel = u.state.selection.main;
              callbacks.current.onCursor(sel.head, !sel.empty);
            }
            const ranges = u.state.field(manualField);
            if (ranges !== u.startState.field(manualField)) callbacks.current.onManualChange(ranges);
            if (u.state.field(excludedField) !== u.startState.field(excludedField)) {
              callbacks.current.onExcludedChange(excludedLineNumbers(u.state));
            }
          }),
        ],
      }),
    });
    viewRef.current = view;
    const onLineNumberMouseDown = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null;
      if (!target?.closest(".cm-lineNumbers .cm-gutterElement")) return;
      const block = view.lineBlockAtHeight(e.clientY - view.documentTop);
      view.dispatch({ effects: toggleExcludedLines.of([block.from]) });
      e.preventDefault();
    };
    view.dom.addEventListener("mousedown", onLineNumberMouseDown);
    if (initialManual.length > 0) view.dispatch({ effects: resetManual.of(initialManual) });
    if (initialExcluded.length > 0) view.dispatch({ effects: resetExcludedLines.of(initialExcluded) });
    return () => {
      view.dom.removeEventListener("mousedown", onLineNumberMouseDown);
      view.destroy();
    };
    // initialDoc/initialManual/initialExcluded are only the starting content; the editor owns them afterwards
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const view = viewRef.current;
    // Positions are only valid for the exact text they were computed from; otherwise keep
    // the mapped decorations until the next (debounced) check catches up.
    if (!view || view.state.doc.toString() !== sourceDoc) return;
    view.dispatch({ effects: setDecorations.of(buildDecorations(results, activeId)) });
  }, [results, sourceDoc, activeId]);

  useImperativeHandle(ref, () => ({
    addManualFromSelection: () => (viewRef.current ? addSelection(viewRef.current) : false),
    toggleExcludedAtCursor: () => (viewRef.current ? toggleSelectionExcluded(viewRef.current) : false),
    setManualEnabled(id, enabled) {
      viewRef.current?.dispatch({ effects: updateManual.of({ id, enabled }) });
    },
    removeManual(id) {
      viewRef.current?.dispatch({ effects: updateManual.of({ id, enabled: null }) });
    },
    load(doc) {
      const view = viewRef.current;
      if (!view) return;
      view.dispatch({
        changes: { from: 0, to: view.state.doc.length, insert: doc },
        selection: { anchor: 0 },
        effects: [resetManual.of([]), resetExcludedLines.of([]), setDecorations.of(Decoration.none)],
        scrollIntoView: true,
      });
      view.focus();
    },
    reveal(pos) {
      const view = viewRef.current;
      if (!view) return;
      const at = Math.min(pos, view.state.doc.length);
      view.dispatch({ selection: { anchor: at }, effects: EditorView.scrollIntoView(at, { y: "center" }) });
      view.focus();
    },
    replace(from, to, expected, text) {
      const view = viewRef.current;
      if (!view || to > view.state.doc.length) return false;
      if (view.state.sliceDoc(from, to) !== expected) return false;
      view.dispatch({ changes: { from, to, insert: text } });
      view.focus();
      return true;
    },
  }));

  return <div ref={hostRef} className="h-full overflow-auto [&_.cm-editor]:h-full" />;
});
