import { markdown } from "@codemirror/lang-markdown";
import { EditorState, StateEffect, StateField } from "@codemirror/state";
import { Decoration, type DecorationSet, EditorView, hoverTooltip } from "@codemirror/view";
import { basicSetup } from "codemirror";
import { forwardRef, useEffect, useImperativeHandle, useRef } from "react";
import { styleOf } from "../lib/confidence";
import type { PlacedResult } from "../types/factcheck";
import { renderClaimTooltip } from "./claimTooltip";

export interface EditorHandle {
  /** Replace [from, to) only if it still contains `expected`. Returns false if stale. */
  replace(from: number, to: number, expected: string, text: string): boolean;
}

interface Props {
  initialDoc: string;
  results: PlacedResult[];
  /** Document text the result positions were computed against */
  sourceDoc: string;
  activeId: string | null;
  onChange(doc: string, sentenceEnded: boolean): void;
  onCursor(pos: number): void;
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

const SENTENCE_END_RE = /[。．！？!?.]\s*$/;

function buildDecorations(results: PlacedResult[], activeId: string | null): DecorationSet {
  const ranges = results
    .filter((r) => r.to > r.from)
    .map((r) =>
      Decoration.mark({
        class: `${styleOf(r.probability).editorClass}${r.claim.id === activeId ? " fc-active" : ""}`,
        result: r, // read back by the hover tooltip
      }).range(r.from, r.to),
    );
  return Decoration.set(ranges, true);
}

// Hover card: find the highlight under the pointer in the (edit-mapped) decorations, so the
// card follows the text even before the next check recomputes positions.
const claimHover = hoverTooltip(
  (view, pos, side) => {
    let found: { from: number; to: number; result: PlacedResult } | null = null;
    view.state.field(decorationField).between(pos, pos, (from, to, value) => {
      if ((from < pos || (from === pos && side > 0)) && (to > pos || (to === pos && side < 0))) {
        found = { from, to, result: value.spec.result as PlacedResult };
        return false;
      }
    });
    if (!found) return null;
    const { from, to, result } = found;
    return { pos: from, end: to, above: true, create: () => ({ dom: renderClaimTooltip(result) }) };
  },
  { hoverTime: 250 },
);

export const EditorPane = forwardRef<EditorHandle, Props>(function EditorPane(
  { initialDoc, results, sourceDoc, activeId, onChange, onCursor },
  ref,
) {
  const hostRef = useRef<HTMLDivElement>(null);
  const viewRef = useRef<EditorView | null>(null);
  const callbacks = useRef({ onChange, onCursor });
  callbacks.current = { onChange, onCursor };

  useEffect(() => {
    const view = new EditorView({
      parent: hostRef.current!,
      state: EditorState.create({
        doc: initialDoc,
        extensions: [
          basicSetup,
          markdown(),
          EditorView.lineWrapping,
          decorationField,
          claimHover,
          EditorView.updateListener.of((u) => {
            if (u.docChanged) {
              let inserted = "";
              u.changes.iterChanges((_a, _b, _c, _d, text) => (inserted += text.toString()));
              callbacks.current.onChange(u.state.doc.toString(), SENTENCE_END_RE.test(inserted));
            }
            if (u.selectionSet || u.docChanged) {
              callbacks.current.onCursor(u.state.selection.main.head);
            }
          }),
        ],
      }),
    });
    viewRef.current = view;
    return () => view.destroy();
    // initialDoc is only the starting content; the editor owns the document afterwards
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
