"""The approval app's one page and its script. The script writes only with `textContent`, so
author text (a rationale, a parameter) is shown and never interpreted."""

PAGE = (
    '<!doctype html><html lang="en"><meta charset="utf-8"><title>Permission requests</title>'
    "<style>body{font:14px system-ui;margin:2rem;max-width:60rem}article{border:1px solid #888;"
    "padding:.75rem;margin:.75rem 0}pre{white-space:pre-wrap}</style>"
    '<h1>Permission requests</h1><div id="requests"></div><h2>Grants</h2><div id="grants"></div>'
    '<script src="/assets/approval.js"></script></html>'
)

SCRIPT = """
function el(tag, text, parent) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (parent) parent.append(node);
  return node;
}
async function send(path, body) {
  const response = await fetch(path, {
    method: "POST",
    headers: {"content-type": "application/json"},
    body: JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) alert(result.code || "refused");
  load();
}
function card(item) {
  const box = el("article", undefined, document.getElementById("requests"));
  el("strong", item.application + " " + item.key + " (" + item.risk + ")", box);
  el("pre", JSON.stringify(item.params, null, 2), box);
  if (item.previous) el("pre", "previously granted: " + JSON.stringify(item.previous), box);
  if (item.rationale) el("p", item.rationale, box);
  const note = el("input", undefined, box);
  note.placeholder = "note";
  for (const outcome of ["approve", "deny"]) {
    const button = el("button", outcome, box);
    button.onclick = () => send("/api/requests/" + item.id + "/decide",
      {outcome, expected_version: item.version, note: note.value});
  }
}
function grant(item) {
  const box = el("article", undefined, document.getElementById("grants"));
  el("strong", item.application + " " + item.key, box);
  const button = el("button", "revoke", box);
  button.onclick = () => send("/api/grants/" + item.grant + "/revoke", {reason: "revoked in the approval app"});
}
async function load() {
  document.getElementById("requests").replaceChildren();
  document.getElementById("grants").replaceChildren();
  const requests = await (await fetch("/api/requests")).json();
  const grants = await (await fetch("/api/grants")).json();
  (requests.requests || []).forEach(card);
  (grants.grants || []).forEach(grant);
}
load();
"""
