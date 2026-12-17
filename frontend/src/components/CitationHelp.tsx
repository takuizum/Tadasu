/** How to say which paper a sentence is to be checked against */
export function CitationHelp() {
  return (
    <details className="rounded-lg border border-slate-200 bg-white p-3 text-xs text-slate-600">
      <summary className="cursor-pointer font-medium text-slate-700">
        文ごとに照合する文献を決めるには
      </summary>
      <div className="mt-2 space-y-2">
        <p>文の終わり、句点の前に引用を書きます。その文は、引用した文献だけで照合します。</p>
        <p className="rounded bg-slate-50 px-2 py-1 font-mono text-slate-800">
          …と報告されている [@Smith2020-ab]。
        </p>
        <ul className="list-disc space-y-1 pl-4">
          <li>
            <code>@</code> を打つと候補が出ます。選ぶと <code>[@引用キー]</code> の形で入ります。下で追加した
            Webページや PDF も、タイトルで探せます。
          </li>
          <li>
            複数なら <code>[@A2020; @B2021]</code> と並べます。LaTeX の{" "}
            <code>{"\\cite{A2020,B2021}"}</code> も同じです。
          </li>
          <li>文の頭に書いても同じです。引用が効くのは、その1文だけです。</li>
          <li>
            見出しのすぐ下に引用だけの行を書くか、最初の文を引用から始めると、次の見出しまでの文すべてをその文献で照合します。
          </li>
          <li>
            引用のない文は、読み込んだ資料すべてから根拠を探します。検証結果の「引用候補を探す」で、合う文献を選んで引用できます。
          </li>
          <li>
            何文かをまとめて同じ文献で照合するときは、引用まで含めて選択し、「選択範囲を検証」を押します。
          </li>
        </ul>
      </div>
    </details>
  );
}
