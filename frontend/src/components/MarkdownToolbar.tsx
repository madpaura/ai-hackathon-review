import { useState } from "react";
import type { RefObject } from "react";

type Edit = { value: string; start: number; end: number };

/** Apply a change to a textarea's value and put the selection where the change says. */
export function applyEdit(el: HTMLTextAreaElement | HTMLInputElement | null, value: string, set: (v: string) => void,
  change: (value: string, start: number, end: number) => Edit) {
  const start = el?.selectionStart ?? value.length, end = el?.selectionEnd ?? value.length;
  const r = change(value, start, end);
  set(r.value);
  requestAnimationFrame(() => { if (el) { el.focus(); el.setSelectionRange(r.start, r.end); } });
}

/** A selection inside a {{field}} grows to the whole field, so formatting never splits one. */
function wholeFields(v: string, s: number, e: number): [number, number] {
  for (const m of v.matchAll(/\{\{\s*\w+\s*\}\}/g)) {
    const a = m.index!, b = a + m[0].length;
    if (a < s && s < b) s = a;
    if (a < e && e < b) e = b;
  }
  return [s, e];
}

const wrap = (before: string, after: string, hint: string) => (v: string, s0: number, e0: number): Edit => {
  const [s, e] = wholeFields(v, s0, e0);
  const sel = v.slice(s, e) || hint;
  return { value: v.slice(0, s) + before + sel + after + v.slice(e), start: s + before.length, end: s + before.length + sel.length };
};

/** Prefix every selected line (or the current line). `numbered` counts 1., 2., … */
const lines = (prefix: string, numbered = false) => (v: string, s: number, e: number): Edit => {
  const from = v.lastIndexOf("\n", s - 1) + 1;
  const toIdx = v.indexOf("\n", e > s && v[e - 1] === "\n" ? e - 1 : e);
  const to = toIdx === -1 ? v.length : toIdx;
  const block = v.slice(from, to).split("\n").map((ln, i) => (numbered ? `${i + 1}. ` : prefix) + ln).join("\n");
  return { value: v.slice(0, from) + block + v.slice(to), start: from, end: from + block.length };
};

/** Insert a block on its own lines, with a blank line before and after it. */
const block = (text: string, selectFrom = 0, selectLen = 0) => (v: string, s: number, e: number): Edit => {
  const before = v.slice(0, s), after = v.slice(e);
  const lead = !before.trim() ? "" : before.endsWith("\n\n") ? "" : before.endsWith("\n") ? "\n" : "\n\n";
  const trail = after.startsWith("\n\n") ? "" : after.startsWith("\n") ? "\n" : "\n\n";
  const at = s + lead.length;
  return { value: before + lead + text + trail + after, start: at + selectFrom, end: at + selectFrom + selectLen };
};

const TABLE = "| Column | Column |\n|---|---|\n| Value | Value |\n| Value | Value |";
const TOOLS: { label: string; title: string; cls?: string; fn: ReturnType<typeof wrap> }[] = [
  { label: "B", title: "Bold (**text**)", cls: "font-bold", fn: wrap("**", "**", "bold text") },
  { label: "I", title: "Italic (*text*)", cls: "italic", fn: wrap("*", "*", "italic text") },
  { label: "S", title: "Strikethrough (~~text~~)", cls: "line-through", fn: wrap("~~", "~~", "text") },
  { label: "H2", title: "Heading (## Heading)", fn: lines("## ") },
  { label: "H3", title: "Smaller heading (### Heading)", fn: lines("### ") },
  { label: "• List", title: "Bulleted list (- item)", fn: lines("- ") },
  { label: "1. List", title: "Numbered list (1. item)", fn: lines("", true) },
  { label: "Link", title: "Link ([text](https://…))", fn: (v, s0, e0) => {
    const [s, e] = wholeFields(v, s0, e0);
    const sel = v.slice(s, e) || "link text";
    const t = `[${sel}](https://)`;
    return { value: v.slice(0, s) + t + v.slice(e), start: s + sel.length + 3, end: s + sel.length + 11 };
  } },
  { label: "Table", title: "Table (edit the cells; add rows as | a | b |)", fn: block(TABLE, 2, 6) },
  { label: "Quote", title: "Quote (> text)", fn: lines("> ") },
  { label: "Code", title: "Code (`code`)", cls: "font-mono", fn: wrap("`", "`", "code") },
  { label: "—", title: "Divider (---)", fn: block("---") },
];

export function MarkdownToolbar({ target, value, onChange, disabled }: {
  target: RefObject<HTMLTextAreaElement | null>; value: string; onChange: (v: string) => void; disabled?: boolean;
}) {
  const [help, setHelp] = useState(false);
  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-center gap-1">
        {TOOLS.map((t) => (
          <button key={t.label} type="button" disabled={disabled} title={t.title}
            className={`px-2 py-0.5 text-xs rounded border border-slate-200 bg-white hover:bg-slate-50 disabled:opacity-50 ${t.cls || ""}`}
            onMouseDown={(e) => e.preventDefault()} onClick={() => applyEdit(target.current, value, onChange, t.fn)}>{t.label}</button>))}
        <button type="button" className="ml-auto text-xs text-indigo-700 hover:underline" onClick={() => setHelp(!help)}>
          {help ? "Hide formatting help" : "Formatting help"}</button>
      </div>
      {help && <MarkdownHelp />}
    </div>
  );
}

const HELP: [string, string][] = [
  ["**bold**  *italic*  ~~struck~~", "bold, italic, strikethrough"],
  ["## Heading  /  ### Smaller", "headings (start of a line)"],
  ["- item  /  1. item", "bulleted or numbered list; indent 4 spaces to nest"],
  ["[text](https://example.com)", "link; plain https://… addresses are linked too"],
  ["| A | B |\n|---|---|\n| 1 | 2 |", "table: header row, a --- row, then rows (:--: centres, --: right-aligns)"],
  ["> text", "quote"],
  ["`code`  /  ``` on its own line", "inline code / code block"],
  ["---", "divider (with a blank line above it)"],
];

export function MarkdownHelp() {
  return (
    <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs space-y-1.5">
      <div className="grid sm:grid-cols-[minmax(0,16rem)_1fr] gap-x-3 gap-y-1">
        {HELP.map(([code, what]) => (<div key={code} className="contents">
          <pre className="font-mono text-[11px] text-indigo-800 whitespace-pre-wrap">{code}</pre>
          <div className="text-muted">{what}</div></div>))}
      </div>
      <div className="text-muted">
        Line breaks are kept as typed. Leave a blank line after a list or table, or the next line joins it.
        HTML tags are not allowed: they are sent as typed text. Fields like <code>{"{{ai_strengths}}"}</code> that hold
        lists come out as bulleted lists.
      </div>
    </div>
  );
}
