"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const marked = require("../web/vendor/marked/marked.umd.js");
function renderer(browser = {}) {
  const context = {marked, URL, module: {exports: {}}, ...browser};
  vm.runInNewContext(readFileSync(require.resolve("../web/report.js"), "utf8"), context);
  return context.module.exports;
}
const report = renderer();
test("Python and JSON snippets keep separate copy controls and source indentation", () => {
  const source = ["## Try it", "```python", "def check(n):", "    return n < 3", "```", "```json", '{"ok": true}', "```"].join("\n");
  const html = report.format(source,"step-10");
  assert.match(html, /aria-label="Copy Python code"/);
  assert.match(html, /aria-label="Copy JSON code"/);
  assert.match(html, /data-block="step-10-2"/);
  assert.equal((html.match(/data-code="copy"/g) || []).length, 2);
  assert.match(html, /class="tok-keyword">def/);
  assert.match(html.replace(/<[^>]+>/g,""), /def check\(n\):\n    return n &lt; 3/);
  assert.match(html, /class="tok-key">&quot;ok&quot;/);
});
test("handles historical JSON, unlabeled Python, unknown tags and nested fences", () => {
  assert.match(report.format('{"assignments": []}'), /aria-label="JSON code"/);
  assert.match(report.format("def ready():\n    return True"), /aria-label="Python code"/);
  const html = report.format(["~~~~custom", "```python", "x = 2", "```", "~~~~"].join("\n"));
  assert.match(html, /aria-label="custom code"/);
  assert.match(html, /```python\nx = 2\n```/);
});
test("renders course structure, leaves HTML inert and permits only web links", () => {
  const text = ["# Unit", "", "1. Use **labels** and `print()`.", "", "|Name|Value|", "|---|---|", "|a|b|", "", "<button>Example</button>", "", "[source](https://example.org/) [other](data:text/plain,hello)"].join("\n");
  const html = report.format(text);
  for (const expected of ["<h3>Unit</h3>", "<ol>", "<strong>labels</strong>", 'class="inline-code"', "<table>", "&lt;button&gt;", 'href="https://example.org/"'])assert.ok(html.includes(expected), expected);
  assert.doesNotMatch(html, /<button>|href="data:/);
});
test("copy writes the selected block's characters including whitespace", async () => {
  const writes = [];
  const browser = renderer({navigator:{clipboard:{writeText:async value => writes.push(value)}}});
  for(const value of ['print("<hello>")\n    # second line','{"a": 2}']){
    await browser.copy({querySelector(selector){assert.equal(selector,"pre code");return {textContent:value};}});
    assert.equal(writes.at(-1),value);
  }
});
test("offline clipboard fallback removes the temporary field and restores focus", async () => {
  let copied, removed=false, focused=false;
  const field={select(){copied=this.value;},remove(){removed=true;}};
  const browser=renderer({document:{activeElement:{focus(){focused=true;}},createElement(){return field;},body:{append(){}},execCommand(op){return op==="copy";}}});
  await browser.copy({querySelector(){return {textContent:"x = 4"};},closest(){return null;}});
  assert.equal(copied,"x = 4");
  assert.ok(removed && focused);
});
