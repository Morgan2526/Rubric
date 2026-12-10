"use strict";
// Marked supplies Markdown tokens. Only the elements constructed below enter a report.
const ApolloReport = (() => {
  const escape = value => String(value ?? "").replace(/[&<>"']/g, char =>
    ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[char]));
  const names = new Map(Object.entries({py:"Python",python:"Python",json:"JSON",js:"JavaScript",
    javascript:"JavaScript",ts:"TypeScript",typescript:"TypeScript",html:"HTML",css:"CSS",
    bash:"Bash",sh:"Shell",shell:"Shell",powershell:"PowerShell",ps1:"PowerShell",sql:"SQL",
    md:"Markdown",markdown:"Markdown",yaml:"YAML",yml:"YAML",txt:"Text",text:"Text"}));
  const keywords = new Set(("as assert async await break case catch class const continue def del elif else except " +
    "export extends finally for from function global if import in instanceof is lambda let new nonlocal of pass raise " +
    "return static switch throw try typeof var while with yield and not or").split(" "));

  function isJSON(text) {
    if (!/^\s*[[{]/.test(text)) return false;
    try { JSON.parse(text); return true; } catch { return false; }
  }
  function language(info, text) {
    const tag = (info || "").trim().split(/\s+/)[0].slice(0,40).toLowerCase();
    if (tag) return names.get(tag) || tag;
    if (isJSON(text)) return "JSON";
    if (/^(?:async\s+def|def|class)\s+\w+.*:\s*(?:#.*)?$/m.test(text) ||
        /^(?:from \S+ import |import \w+[.\w]*(?:\s+as\s+\w+)?\s*$)/m.test(text)) return "Python";
    return "Text";
  }
  function highlight(text, lang) {
    if (!["Python","JSON","JavaScript","TypeScript"].includes(lang)) return escape(text);
    // Tokenize before escaping. Every original character is emitted exactly once.
    const tokens = /"""[\s\S]*?(?:"""|$)|'''[\s\S]*?(?:'''|$)|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?|#[^\n]*|\/\/[^\n]*|\/\*[\s\S]*?(?:\*\/|$)|\b(?:0[xX][\da-fA-F]+|\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\b|\b[A-Za-z_]\w*\b/g;
    let html="", end=0;
    for (const token of text.matchAll(tokens)) {
      const word=token[0];
      html+=escape(text.slice(end,token.index));
      end=token.index+word.length;
      let color="";
      if (/^["']/.test(word)) color=lang==="JSON" && /^\s*:/.test(text.slice(end,end+64))?"key":"string";
      else if ((lang==="Python" && word.startsWith("#")) || (["JavaScript","TypeScript"].includes(lang) && /^\/[/*]/.test(word))) color="comment";
      else if (/^\d|^(?:True|False|None|true|false|null)$/.test(word)) color="literal";
      else if(keywords.has(word)) color="keyword";
      html+=color?`<span class="tok-${color}">${escape(word)}</span>`:escape(word);
    }
    return html+escape(text.slice(end));
  }
  function format(text,scope="answer") {
    let block=0;
    function codePanel(source, info) {
      const lang=language(info,source), id=escape(`${scope}-${++block}`);
      return `<section class="code-panel" data-block="${id}" aria-label="${escape(lang)} code"><div class="code-bar"><span class="code-lang"><span aria-hidden="true">&lt;/&gt;</span> ${escape(lang)}</span><div class="code-tools"><button type="button" data-code="wrap" aria-pressed="false" title="Wrap long lines">Wrap</button><button type="button" data-code="copy" aria-label="Copy ${escape(lang)} code" title="Copy code">Copy</button></div></div><pre tabindex="0"><code>${highlight(source,lang)}</code></pre></section>`;
    }
    function render(tokens) { return (tokens || []).map(token).join(""); }
    function token(t) {
      switch(t.type) {
        case "space": case "def": return "";
        case "hr": return "<hr>";
        case "br": return "<br>";
        case "code": return codePanel(t.text,t.lang);
        case "codespan": return `<code class="inline-code">${escape(t.text)}</code>`;
        case "heading": { const n=Math.min(6,Math.max(3,t.depth+2)); return `<h${n}>${render(t.tokens)}</h${n}>`; }
        case "paragraph": return `<p>${render(t.tokens)}</p>`;
        case "list": {
          const tag=t.ordered?"ol":"ul", start=t.ordered && Number.isInteger(t.start) && t.start!==1?` start="${t.start}"`:"";
          return `<${tag}${start}>${render(t.items)}</${tag}>`;
        }
        case "list_item": return `<li>${t.task?(t.checked?"☑ ":"☐ "):""}${render(t.tokens)}</li>`;
        case "checkbox": return "";
        case "blockquote": return `<blockquote>${render(t.tokens)}</blockquote>`;
        case "strong": return `<strong>${render(t.tokens)}</strong>`;
        case "em": return `<em>${render(t.tokens)}</em>`;
        case "del": return `<del>${render(t.tokens)}</del>`;
        case "link": {
          try {
            const url=new URL(t.href);
            if(["https:","http:"].includes(url.protocol))return `<a href="${escape(url.href)}" target="_blank" rel="noopener noreferrer">${render(t.tokens)}</a>`;
          } catch { /* Non-web destinations are displayed as labels. */ }
          return render(t.tokens);
        }
        case "image": return escape(t.text);
        case "table": {
          const row=(cells,tag)=>`<tr>${cells.map(cell=>`<${tag}>${render(cell.tokens)}</${tag}>`).join("")}</tr>`;
          return `<div class="report-table"><table><thead>${row(t.header,"th")}</thead><tbody>${t.rows.map(cells=>row(cells,"td")).join("")}</tbody></table></div>`;
        }
        case "html": return escape(t.raw);
        default: return t.tokens?render(t.tokens):escape(t.text ?? t.raw);
      }
    }
    if(isJSON(text)) return codePanel(text,"json");
    // Some legacy agents returned a whole Python file without Markdown fences.
    if(/^\s*(?:def |async def |from \S+ import |import \w+)/.test(text) &&
       !/^\s*(?:`{3,}|~{3,})/m.test(text) && language("",text)==="Python") return codePanel(text,"python");
    return render(marked.lexer(text,{gfm:true}));
  }
  async function copy(panel) {
    const source=panel.querySelector("pre code").textContent;
    try {
      await navigator.clipboard.writeText(source);
      return;
    } catch { /* Embedded browsers may only allow the selection-based clipboard. */ }
    const focused=document.activeElement, input=document.createElement("textarea");
    input.className="clipboard-source";input.value=source;
    (panel.closest("dialog") || document.body).append(input);
    try {
      input.select();
      if(!document.execCommand("copy"))throw Error("Copy unavailable. Select the code and press Ctrl+C.");
    } finally { input.remove();focused?.focus({preventScroll:true}); }
  }
  return {format,copy};
})();
if(typeof module!=="undefined" && module.exports)module.exports=ApolloReport;
