"""Zero-dependency web UI + JSON API for the Company Brain, built on
Python's stdlib http.server so the whole prototype runs with `python3 -m
brain.cli serve` and nothing else installed.

Access control: reading (ask, SQL SELECT, versions, browsing) is open to
anyone who can reach the server — no login wall on read access. Writing
(upload, edit, revert, graph link/unlink, settings, feedback) requires an
authenticated session with role="editor" — see auth.py. Every write
endpoint below checks this; `/api/command` checks it by pre-classifying
the command with router.classify() before actually running it, since one
endpoint handles both reads (ask) and writes (edits) depending on phrasing.

Tools (tools.py) are also editor-gated even though most of them only
read — building/running a tool is treated as its own privilege, not
something every anonymous visitor gets by default (deliberate, not the
same "reads are open" default everything else follows).

Endpoints:
  GET  /                      UI
  GET  /api/stats             corpus size / breakdown
  GET  /api/teams             dynamic team/entity list (discovered from the corpus)
  GET  /api/tools             list registered tools, with each tool's param names [editor]
  POST /api/command           {text, team?} -> unified ask/trade/replace result (write intents need editor)
  POST /api/upload            {filename, content, team?} -> add a document, auto-relink [editor]
  POST /api/relink            recompute related: links across every document [editor]
  GET  /api/log               activity log (most recent first)
  GET  /api/diff/<id>         unified diff for one activity entry
  POST /api/revert/<id>       revert one activity entry (logs a new entry) [editor]
  POST /api/feedback          {question, chunk_id, rating, correction?, team?} — per-citation correction [editor]
  POST /api/tools/<name>      {..kwargs..} -> tool result [editor]
  POST /api/login             {username, password} -> sets session cookie
  POST /api/logout            clears session cookie
  GET  /api/whoami            current session {username, role}
"""

from __future__ import annotations

import json
from collections import Counter
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import activity, auth, feedback, graph, linker, qa, router, settings, tools, uploads, versions

WRITE_INTENTS = router.WRITE_INTENTS

PAGE = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>Company Brain</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  :root { color-scheme: light dark; }
  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; overflow: hidden; }
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
         background: #0b0d12; color: #e7e9ee; display: flex; flex-direction: column; }
  header { flex: 0 0 auto; padding: 14px 22px; border-bottom: 1px solid #232733; display: flex; align-items: center; gap: 12px; }
  header h1 { font-size: 15px; margin: 0; font-weight: 600; font-family: ui-monospace, monospace; letter-spacing: .04em; }
  header .sub { font-size: 12px; color: #8b93a7; }
  header .tag { margin-left: auto; font-size: 11px; color: #8b93a7; border: 1px solid #2a3040; border-radius: 999px; padding: 2px 8px; }
  main { flex: 1 1 auto; min-height: 0; display: grid; grid-template-columns: 260px 1fr 320px; }
  aside.rail { padding: 16px; overflow-y: auto; min-height: 0; font-size: 12.5px; border-right: 1px solid #232733; }
  aside.history { display: flex; flex-direction: column; min-height: 0; font-size: 12.5px; border-left: 1px solid #232733; }
  aside h2 { font-size: 11px; text-transform: uppercase; letter-spacing: .06em; color: #8b93a7; margin: 18px 0 8px; font-family: ui-monospace, monospace; }
  aside h2:first-child { margin-top: 0; }
  details.side-section { border-bottom: 1px solid #1c2029; }
  details.side-section:last-child { border-bottom: none; }
  details.side-section summary { cursor: pointer; padding: 12px 0; font-size: 11px; text-transform: uppercase; letter-spacing: .06em;
    color: #8b93a7; font-family: ui-monospace, monospace; list-style: none; user-select: none; display: flex; align-items: center; gap: 6px; }
  details.side-section summary::-webkit-details-marker { display: none; }
  details.side-section summary::before { content: '▸'; color: #4a5063; font-size: 9px; }
  details.side-section[open] summary::before { content: '▾'; }
  details.side-section[open] summary { color: #d6dae2; }
  details.side-section summary:hover { color: #e7e9ee; }
  details.side-section > *:not(summary) { margin-bottom: 4px; }
  details.side-section > *:last-child { margin-bottom: 14px; }
  .readout { display: flex; gap: 8px; background: #171a22; border: 1px solid #232733; border-radius: 8px; padding: 10px; margin-bottom: 6px; }
  .readout div { flex: 1; }
  .readout b { display: block; font-size: 17px; font-family: ui-monospace, monospace; }
  .readout span { font-size: 10px; color: #8b93a7; }
  .chip-list { display: flex; flex-wrap: wrap; gap: 5px; }
  .chip { font-size: 11px; border: 1px solid #2a3040; background: #171a22; color: #8b93a7; border-radius: 999px; padding: 4px 9px; cursor: pointer; }
  .chip.active { background: #3a6ff7; border-color: #3a6ff7; color: white; }
  .tool-btn, .side-btn { display: block; width: 100%; text-align: left; background: #171a22; border: 1px solid #232733;
              color: #e7e9ee; border-radius: 8px; padding: 8px 10px; margin-bottom: 6px; cursor: pointer; font-size: 12px; }
  .tool-btn:hover, .side-btn:hover { border-color: #3a6ff7; }
  .tool-btn .desc { display: block; color: #8b93a7; font-size: 10.5px; margin-top: 2px; }
  .tools-locked { font-size: 11.5px; color: #6b7280; padding: 8px 2px; line-height: 1.5; }
  input[type=file] { font-size: 11px; color: #8b93a7; margin-bottom: 6px; width: 100%; }
  .upload-result, .relink-result { font-size: 11px; color: #8b93a7; margin-top: 6px; white-space: pre-wrap; }
  #chat { padding: 20px 22px; overflow-y: auto; height: 100%; display: flex; flex-direction: column; min-height: 0; }
  .msg { max-width: 640px; margin-bottom: 16px; }
  .msg.user { align-self: flex-end; margin-left: auto; }
  .bubble { padding: 11px 14px; border-radius: 10px; white-space: pre-wrap; line-height: 1.45; font-size: 13.5px; }
  .msg.user .bubble { background: #1d3a5f; }
  .msg.brain .bubble { background: #171a22; border: 1px solid #232733; }
  .msg.system .bubble { background: #1f1533; border: 1px solid #5b3fd6; }
  .msg.error .bubble { background: #2a1616; border: 1px solid #7a2f2f; }
  .cites { margin-top: 8px; font-size: 11.5px; color: #8b93a7; }
  .cite { display: inline-flex; align-items: center; gap: 6px; background: #171a22; border: 1px solid #232733;
          border-radius: 6px; padding: 3px 8px; margin: 3px 4px 0 0; }
  .cite.correction { border-color: #4a7a4a; color: #b7e0b7; }
  .cite button { background: none; border: none; color: #8b93a7; cursor: pointer; font-size: 12px; padding: 0 2px; }
  .action-row { margin-top: 8px; display: flex; gap: 6px; }
  .action-btn { font-size: 11px; background: #171a22; border: 1px solid #2a3040; color: #b7cde0; border-radius: 6px; padding: 4px 9px; cursor: pointer; }
  .action-btn:hover { border-color: #3a6ff7; }
  .diff-block { margin-top: 8px; background: #0b0d12; border: 1px solid #232733; border-radius: 6px; padding: 8px; font-family: ui-monospace, monospace; font-size: 11px; white-space: pre-wrap; overflow-x: auto; max-height: 260px; overflow-y: auto; }
  .doc-preview { margin-top: 10px; border: 1px solid #2a3040; border-radius: 8px; overflow: hidden; }
  .doc-preview-label { background: #1d3a5f; color: #c3d9f2; font-family: ui-monospace, monospace; font-size: 10.5px; padding: 5px 10px; }
  .doc-preview-body { background: #10131a; padding: 10px 12px; font-size: 12.5px; line-height: 1.5; white-space: pre-wrap; max-height: 320px; overflow-y: auto; color: #d6dae2; }
  .sql-table-wrap { margin-top: 8px; max-height: 320px; overflow: auto; border: 1px solid #232733; border-radius: 8px; }
  .line-view-wrap { margin-top: 8px; max-height: 420px; overflow: auto; border: 1px solid #232733; border-radius: 8px; background: #10131a; }
  .line-row { display: flex; align-items: flex-start; font-family: ui-monospace, monospace; font-size: 12px; line-height: 1.6; }
  .line-row:hover { background: #171a22; }
  .line-no { flex: 0 0 auto; width: 40px; text-align: right; padding: 0 10px; color: #5c6270; user-select: none; border-right: 1px solid #232733; }
  .line-text { flex: 1 1 auto; padding: 0 12px; white-space: pre-wrap; color: #d6dae2; word-break: break-word; }
  .line-edit-btn { flex: 0 0 auto; visibility: hidden; margin: 2px 8px 2px 0; background: #171a22; border: 1px solid #2a3040; color: #8b93a7; border-radius: 5px; padding: 1px 8px; font-size: 10.5px; cursor: pointer; }
  .line-row:hover .line-edit-btn { visibility: visible; }
  table.sql-table { border-collapse: collapse; width: 100%; font-size: 11.5px; font-family: ui-monospace, monospace; }
  table.sql-table th { position: sticky; top: 0; background: #1d3a5f; color: #c3d9f2; text-align: left; padding: 6px 10px; white-space: nowrap; }
  table.sql-table td { padding: 5px 10px; border-top: 1px solid #232733; white-space: nowrap; max-width: 320px; overflow: hidden; text-overflow: ellipsis; color: #d6dae2; }
  table.sql-table tr:nth-child(even) td { background: #14171f; }
  table.sql-table em { color: #6b7280; font-style: normal; }
  .index-trace { margin-top: 8px; }
  .index-trace-step { display: flex; gap: 8px; align-items: flex-start; font-size: 12px; color: #b7cde0; padding: 3px 0; }
  .index-trace-step .dot { color: #5fb0a5; flex: 0 0 auto; }
  .mode { font-size: 10.5px; color: #6b7280; margin-top: 6px; }
  details.cmd-ref { margin-top: 8px; }
  details.cmd-ref summary { cursor: pointer; font-size: 11.5px; color: #5c8ba0; list-style: none; }
  details.cmd-ref summary::-webkit-details-marker { display: none; }
  details.cmd-ref summary::before { content: '▸ '; }
  details.cmd-ref[open] summary::before { content: '▾ '; }
  table.cmd-table { margin-top: 10px; border-collapse: collapse; font-size: 11.5px; }
  table.cmd-table td { padding: 4px 10px 4px 0; vertical-align: top; }
  table.cmd-table td:first-child code { color: #b7cde0; white-space: nowrap; }
  table.cmd-table td:last-child { color: #8b93a7; }
  .cmd-note { margin-top: 10px; font-size: 11px; color: #6b7280; }
  form#cmd { display: flex; gap: 8px; padding: 14px 22px; border-top: 1px solid #232733; flex: 0 0 auto; align-items: flex-end; }
  select, input[type=text] { background: #171a22; border: 1px solid #2a3040; color: #e7e9ee; border-radius: 8px; padding: 9px 11px; font-size: 13px; }
  textarea#q { flex: 1; background: #171a22; border: 1px solid #2a3040; color: #e7e9ee; border-radius: 8px; padding: 9px 11px; font-size: 13px; font-family: inherit; resize: none; overflow-y: auto; max-height: 160px; line-height: 1.4; }
  button.send { background: #3a6ff7; border: none; color: white; border-radius: 8px; padding: 9px 18px; font-size: 13px; cursor: pointer; flex: 0 0 auto; }
  .log-entry { border: 1px solid #232733; border-radius: 8px; padding: 8px 9px; margin-bottom: 8px; }
  .log-entry .meta { font-size: 10px; color: #6b7280; font-family: ui-monospace, monospace; }
  .log-entry .cmdtext { font-size: 11.5px; margin: 3px 0; }
  .log-entry .summary { font-size: 11px; color: #9aa4b5; }
  .badge-intent { display: inline-block; font-size: 9.5px; text-transform: uppercase; letter-spacing: .03em; padding: 1px 6px; border-radius: 4px; margin-right: 5px; }
  .badge-ask { background: #1d3a5f; color: #a9c6ec; }
  .badge-trade { background: #3a1d5f; color: #cba9ec; }
  .badge-replace { background: #5f3a1d; color: #ecc6a9; }
  .badge-upload { background: #1d5f3a; color: #a9eca9; }
  .badge-revert { background: #5f1d1d; color: #eca9a9; }
  .badge-insert { background: #1d4f5f; color: #a9d9ec; }
  .badge-instruction { background: #4f1d5f; color: #d9a9ec; }
  .badge-relink { background: #3a3a1d; color: #ececa9; }
  .badge-unrecognized_edit { background: #5f2f1d; color: #ecb8a9; }
  .badge-revert_all { background: #6f1d1d; color: #ecb0b0; }
  .badge-manual_link { background: #1d5f5f; color: #a9ecec; }
  .badge-manual_unlink { background: #5f1d3a; color: #ecb0d0; }
  .badge-clear_links { background: #5f1d1d; color: #eca9a9; }
  .badge-sql { background: #1d5f2f; color: #a9ecb8; }
  .graph-toolbar button { font-size: 11px; background: #171a22; border: 1px solid #7a2f2f; color: #ecb0b0; border-radius: 6px; padding: 5px 11px; cursor: pointer; }
  .graph-toolbar input[type=checkbox] { accent-color: #3a6ff7; }
  .graph-toolbar button:hover { background: #7a2f2f; color: white; }
  .reverted-flag { color: #eca9a9; font-size: 10px; }

  .bubble { position: relative; padding-right: 44px; }
  .copy-btn {
    position: absolute; top: 8px; right: 8px; font-size: 10px; padding: 3px 8px;
    background: rgba(23,26,34,0.85); border: 1px solid #2a3040; color: #8b93a7;
    border-radius: 5px; cursor: pointer; line-height: 1;
  }
  .copy-btn:hover { border-color: #3a6ff7; color: #e7e9ee; }

  header .view-toggle { margin-left: 16px; display: flex; gap: 4px; }
  header .view-toggle button {
    font-size: 11px; background: #171a22; border: 1px solid #2a3040; color: #8b93a7;
    border-radius: 6px; padding: 5px 11px; cursor: pointer;
  }
  header .view-toggle button.active { background: #3a6ff7; border-color: #3a6ff7; color: white; }

  .auth-widget { margin-left: 16px; display: flex; align-items: center; gap: 8px; font-size: 11.5px; color: #8b93a7; }
  .auth-widget .role-editor { color: #5fb0a5; font-weight: 600; }
  .auth-widget .role-anonymous { color: #6b7280; }
  .auth-widget button { font-size: 11px; background: #171a22; border: 1px solid #2a3040; color: #e7e9ee; border-radius: 6px; padding: 5px 11px; cursor: pointer; }
  .auth-widget button:hover { border-color: #3a6ff7; }

  .modal-overlay { position: fixed; inset: 0; background: rgba(6,8,12,0.6); display: flex; align-items: center; justify-content: center; z-index: 50; }
  .modal-overlay.hidden { display: none; }
  .modal { background: #171a22; border: 1px solid #2a3040; border-radius: 12px; padding: 20px; width: 340px; box-shadow: 0 12px 32px rgba(0,0,0,0.5); }
  .modal h3 { margin: 0 0 8px; font-size: 14px; }
  .modal-label { font-size: 11.5px; color: #8b93a7; margin: 0 0 12px; line-height: 1.4; }
  .modal input { display: block; width: 100%; margin-bottom: 8px; background: #10131a; border: 1px solid #2a3040; color: #e7e9ee; border-radius: 8px; padding: 9px 11px; font-size: 13px; }
  .modal-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 4px; }
  .login-error { color: #eca9a9; font-size: 11.5px; min-height: 14px; margin-bottom: 4px; }

  .tab-row { display: flex; gap: 4px; padding: 14px 14px 0; }
  .tab-btn { flex: 1; background: transparent; border: none; border-bottom: 2px solid transparent; color: #6b7280;
    font-size: 11px; text-transform: uppercase; letter-spacing: .06em; font-family: ui-monospace, monospace; padding: 8px 4px; cursor: pointer; }
  .tab-btn:hover { color: #b7cde0; }
  .tab-btn.active { color: #e7e9ee; border-bottom-color: #3a6ff7; }
  .tab-panel { padding: 12px 14px 14px; overflow-y: auto; min-height: 0; flex: 1 1 auto; }

  .version-row { border: 1px solid #232733; border-radius: 8px; padding: 7px 9px; margin-bottom: 6px; }
  .version-row .vpath { font-family: ui-monospace, monospace; font-size: 11px; color: #d6dae2; word-break: break-all; }
  .version-row .vmeta { font-size: 10px; color: #6b7280; margin-top: 2px; }

  #graphView { display: none; flex: 1 1 auto; min-height: 0; flex-direction: column; }
  #graphView.active { display: flex; }
  main.hidden-view { display: none; }
  .graph-toolbar { flex: 0 0 auto; padding: 10px 22px; border-bottom: 1px solid #232733; font-size: 12px; color: #8b93a7; display: flex; align-items: center; gap: 14px; }
  .graph-toolbar strong { color: #d6dae2; }
  #graphCanvasWrap { flex: 1 1 auto; overflow: auto; position: relative; background:
      radial-gradient(circle, #1a1e28 1px, transparent 1px) 0 0 / 22px 22px; }
  #graphCanvas { position: relative; }
  #graphEdgesSvg { position: absolute; top: 0; left: 0; overflow: visible; pointer-events: none; }
  .graph-tile {
    position: absolute; width: 220px; min-height: 90px; background: #171a22; border: 1px solid #2a3040;
    border-radius: 10px; padding: 10px 12px; cursor: grab; user-select: none; box-shadow: 0 2px 8px rgba(0,0,0,0.3);
  }
  .graph-tile:active { cursor: grabbing; }
  .graph-tile.dragging { border-color: #3a6ff7; z-index: 5; }
  .graph-tile .gt-title { font-size: 12.5px; font-weight: 600; color: #e7e9ee; margin-bottom: 4px; word-break: break-word; }
  .graph-tile .gt-meta { font-size: 10px; color: #8b93a7; font-family: ui-monospace, monospace; }
  .graph-connector {
    position: absolute; right: -8px; top: 50%; transform: translateY(-50%);
    width: 16px; height: 16px; border-radius: 50%; background: #3a6ff7; border: 2px solid #0b0d12;
    cursor: crosshair; z-index: 3;
  }
  .graph-connector:hover { background: #5f8bff; }
  .graph-edge-remove {
    position: absolute; width: 18px; height: 18px; border-radius: 50%; background: #2a1616; border: 1px solid #7a2f2f;
    color: #ecb0b0; font-size: 11px; line-height: 16px; text-align: center; cursor: pointer; z-index: 4;
  }
  .graph-edge-remove:hover { background: #7a2f2f; color: white; }
</style>
</head>
<body>
<header>
  <h1>COMPANY BRAIN</h1>
  <span class="sub">upload · ask · edit — one box, full history</span>
  <div class="view-toggle">
    <button type="button" id="viewChatBtn" class="active">Chat</button>
    <button type="button" id="viewGraphBtn">Graph</button>
  </div>
  <div id="authWidget" class="auth-widget">
    <span id="authStatus">checking session…</span>
    <button type="button" id="loginBtn">Log in</button>
    <button type="button" id="logoutBtn" style="display:none;">Log out</button>
  </div>
  <span class="tag">prototype</span>
</header>

<div id="loginModalOverlay" class="modal-overlay hidden">
  <div class="modal">
    <h3>Editor login</h3>
    <p class="modal-label">Reading (asking questions, SQL SELECT, browsing) doesn't need an account. Editing — uploads, edits, revert, graph links — does.</p>
    <input type="text" id="loginUsername" placeholder="username" autocomplete="username">
    <input type="password" id="loginPassword" placeholder="password" autocomplete="current-password">
    <div id="loginError" class="login-error"></div>
    <div class="modal-actions">
      <button type="button" class="btn-ghost" id="loginCancel">Cancel</button>
      <button type="button" class="btn-send" id="loginSubmit">Log in</button>
    </div>
  </div>
</div>
<main id="mainView">
  <aside class="rail">
    <div class="readout">
      <div><b id="statChunks">0</b><span>chunks</span></div>
      <div><b id="statCorrections">0</b><span>corrections</span></div>
      <div><b id="statDocs">0</b><span>documents</span></div>
    </div>

    <details class="side-section" open>
      <summary>Scope to</summary>
      <div class="chip-list" id="teamChips"></div>
    </details>

    <details class="side-section">
      <summary>Tools</summary>
      <div id="tools"></div>
    </details>

    <details class="side-section">
      <summary>Upload a document</summary>
      <input type="file" id="uploadInput" accept=".md,.markdown,.txt" multiple>
      <button class="side-btn" id="uploadBtn">Add to knowledge base</button>
      <div class="upload-result" id="uploadResult"></div>
    </details>

    <details class="side-section">
      <summary>Linking</summary>
      <button class="side-btn" id="relinkBtn">Re-link all documents</button>
      <div class="relink-result" id="relinkResult"></div>
    </details>
  </aside>

  <div style="display:flex; flex-direction:column; min-height:0;">
    <div id="chat"></div>
    <form id="cmd">
      <textarea id="q" rows="1" placeholder="Ask anything, or: view lines of X / in X: question / move X from A to B / revert all / SELECT * FROM documents" autocomplete="off"></textarea>
      <button class="send" type="submit">Run</button>
    </form>
  </div>

  <aside class="history">
    <div class="tab-row">
      <button type="button" class="tab-btn active" id="tabActivity">Activity</button>
      <button type="button" class="tab-btn" id="tabVersions">Versions</button>
    </div>
    <div id="activityPanel" class="tab-panel">
      <div id="activityList"></div>
    </div>
    <div id="versionsPanel" class="tab-panel" style="display:none;">
      <div id="versionList"></div>
    </div>
  </aside>
</main>

<div id="graphView">
  <div class="graph-toolbar">
    <strong>Document graph</strong>
    <span>Drag a tile to move it · drag from the blue dot to another tile to link them · click × on a line to remove it</span>
    <label style="display:flex; align-items:center; gap:6px; margin-left:auto; cursor:pointer;">
      <input type="checkbox" id="autoLinkToggle"> Auto-link new uploads
    </label>
    <button type="button" id="clearLinksBtn">Clear all links</button>
  </div>
  <div id="graphCanvasWrap">
    <div id="graphCanvas">
      <svg id="graphEdgesSvg"></svg>
    </div>
  </div>
</div>
<script>
const chat = document.getElementById('chat');
let currentTeam = '';

function esc(s) { const d = document.createElement('div'); d.innerText = s; return d.innerHTML; }

function fallbackCopy(text) {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.position = 'fixed';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand('copy'); } catch (e) {}
  document.body.removeChild(ta);
}

function copyBubbleText(bubble, btn) {
  const clone = bubble.cloneNode(true);
  const btnInClone = clone.querySelector('.copy-btn');
  if (btnInClone) btnInClone.remove();
  const text = clone.innerText.trim();
  const showCopied = () => {
    const orig = btn.textContent;
    btn.textContent = 'Copied';
    setTimeout(() => { btn.textContent = orig; }, 1100);
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(showCopied).catch(() => { fallbackCopy(text); showCopied(); });
  } else {
    fallbackCopy(text);
    showCopied();
  }
}

function addMsg(role, html) {
  const wrap = document.createElement('div');
  wrap.className = 'msg ' + role;
  wrap.innerHTML = '<div class="bubble">' + html + '</div>';
  const bubble = wrap.querySelector('.bubble');
  const copyBtn = document.createElement('button');
  copyBtn.type = 'button';
  copyBtn.className = 'copy-btn';
  copyBtn.textContent = 'Copy';
  copyBtn.onclick = (e) => { e.stopPropagation(); copyBubbleText(bubble, copyBtn); };
  bubble.appendChild(copyBtn);
  chat.appendChild(wrap);
  chat.scrollTop = chat.scrollHeight;
  return bubble;
}

function renderAskAnswer(answer) {
  const bubble = addMsg('brain', esc(answer.answer).replace(/\\n/g, '<br>'));
  const cites = document.createElement('div');
  cites.className = 'cites';
  answer.citations.forEach(c => {
    const pill = document.createElement('span');
    pill.className = 'cite' + (c.kind === 'correction' ? ' correction' : '');
    let inner = `<span>${esc(c.title)}</span>`;
    const meta = [];
    if (c.owner) meta.push(`owner: ${esc(c.owner)}`);
    if (c.updated) meta.push(`updated: ${esc(c.updated)}`);
    if (meta.length) inner += ` <span style="color:#8b93a7">(${meta.join(' · ')})</span>`;
    if (c.matched && c.matched.length) inner += ` <span style="color:#a08b5c" title="query words found in this section">matched: ${c.matched.map(esc).join(', ')}</span>`;
    if (c.related && c.related.length) inner += ` <span style="color:#5c8ba0">→ ${c.related.map(esc).join(', ')}</span>`;
    pill.innerHTML = inner;
    const up = document.createElement('button'); up.textContent = '👍';
    up.onclick = () => sendFeedback(answer.question, c.chunk_id, 'up', '', c.team);
    const down = document.createElement('button'); down.textContent = '👎';
    down.onclick = () => {
      const corr = prompt('What should the correct answer be?');
      if (corr) sendFeedback(answer.question, c.chunk_id, 'down', corr, c.team);
    };
    pill.appendChild(up); pill.appendChild(down);
    cites.appendChild(pill);
  });
  bubble.appendChild(cites);
  const mode = document.createElement('div');
  mode.className = 'mode';
  mode.textContent = answer.mode === 'generative' ? 'synthesized by Claude, grounded in sources above' : 'extractive answer · sources above';
  bubble.appendChild(mode);
}

function stripFrontmatter(text) {
  const m = text.match(/^---\\s*\\n([\\s\\S]*?)\\n---\\s*\\n([\\s\\S]*)$/);
  return m ? m[2].trim() : text.trim();
}

function renderDocPreviews(container, files) {
  files.forEach(f => {
    const wrap = document.createElement('div');
    wrap.className = 'doc-preview';
    const label = document.createElement('div');
    label.className = 'doc-preview-label';
    label.textContent = f.path;
    const body = document.createElement('div');
    body.className = 'doc-preview-body';
    body.textContent = stripFrontmatter(f.after);
    wrap.appendChild(label);
    wrap.appendChild(body);
    container.appendChild(wrap);
  });
}

function renderSqlResult(result) {
  const bubble = addMsg('brain', '');
  const summary = document.createElement('div');
  summary.innerHTML = `<strong>SQL</strong> · ${result.row_count} row(s)${result.truncated ? ' (truncated, showing first 200)' : ''}`;
  bubble.appendChild(summary);

  if (!result.columns.length) {
    const p = document.createElement('div');
    p.style.marginTop = '8px';
    p.style.color = '#8b93a7';
    p.textContent = '(query ran, no columns returned)';
    bubble.appendChild(p);
    return;
  }

  const wrap = document.createElement('div');
  wrap.className = 'sql-table-wrap';
  const table = document.createElement('table');
  table.className = 'sql-table';
  const thead = document.createElement('thead');
  thead.innerHTML = '<tr>' + result.columns.map(c => `<th>${esc(c)}</th>`).join('') + '</tr>';
  table.appendChild(thead);
  const tbody = document.createElement('tbody');
  result.rows.forEach(row => {
    const tr = document.createElement('tr');
    tr.innerHTML = row.map(v => `<td>${v === null ? '<em>null</em>' : esc(String(v)).slice(0, 300)}</td>`).join('');
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  wrap.appendChild(table);
  bubble.appendChild(wrap);
}

function renderViewResult(result) {
  const bubble = addMsg('brain', `<strong>${esc(result.title)}</strong> — ${result.lines.length} line(s), numbered`);
  const wrap = document.createElement('div');
  wrap.className = 'line-view-wrap';
  result.lines.forEach(l => {
    const row = document.createElement('div');
    row.className = 'line-row';
    const no = document.createElement('div');
    no.className = 'line-no';
    no.textContent = l.n;
    const text = document.createElement('div');
    text.className = 'line-text';
    text.textContent = l.text || ' ';
    row.appendChild(no);
    row.appendChild(text);
    if (currentRole === 'editor') {
      const editBtn = document.createElement('button');
      editBtn.className = 'line-edit-btn';
      editBtn.textContent = 'Edit';
      editBtn.onclick = () => {
        const val = prompt(`Replace line ${l.n} of ${result.title} with:`, l.text);
        if (val === null || val === l.text) return;
        submitCommand(`replace line ${l.n} in ${result.doc_id} with '${val.replace(/'/g, "\\'")}'`);
      };
      row.appendChild(editBtn);
    }
    wrap.appendChild(row);
  });
  bubble.appendChild(wrap);
}

function renderEditResult(result) {
  const entry = result.entry;
  const bubble = addMsg('system', `<strong>[${result.intent}]</strong> ${esc(entry.summary)}`);
  const actions = document.createElement('div');
  actions.className = 'action-row';
  const diffBtn = document.createElement('button');
  diffBtn.className = 'action-btn';
  diffBtn.textContent = 'View diff';
  const diffBlock = document.createElement('div');
  diffBlock.className = 'diff-block';
  diffBlock.style.display = 'none';
  diffBtn.onclick = async () => {
    if (diffBlock.style.display === 'none') {
      const res = await fetch('/api/diff/' + entry.id);
      const diffs = await res.json();
      diffBlock.textContent = Object.entries(diffs).map(([p, d]) => `--- ${p} ---\\n${d}`).join('\\n\\n') || '(no diff)';
      diffBlock.style.display = 'block';
    } else {
      diffBlock.style.display = 'none';
    }
  };
  actions.appendChild(diffBtn);
  const previewsWrap = document.createElement('div');
  if (entry.files && entry.files.length) {
    const revertBtn = document.createElement('button');
    revertBtn.className = 'action-btn';
    revertBtn.textContent = 'Revert this';
    revertBtn.onclick = async () => {
      const res = await fetch('/api/revert/' + entry.id, { method: 'POST' });
      const data = await res.json();
      const revertBubble = addMsg('system', `Reverted — ${esc(data.summary)}`);
      if (data.files && data.files.length) {
        const wrap = document.createElement('div');
        renderDocPreviews(wrap, data.files);
        revertBubble.appendChild(wrap);
      }
      loadStats(); loadActivity(); loadVersions();
    };
    actions.appendChild(revertBtn);
    // shown immediately — no extra click needed to see the result of the edit
    renderDocPreviews(previewsWrap, entry.files);
  }
  bubble.appendChild(actions);
  bubble.appendChild(diffBlock);
  bubble.appendChild(previewsWrap);
}

async function sendFeedback(question, chunk_id, rating, correction, team) {
  await fetch('/api/feedback', { method: 'POST', headers: {'content-type':'application/json'},
    body: JSON.stringify({ question, chunk_id, rating, correction, team }) });
  if (rating === 'down') addMsg('brain', 'Logged as a human-verified correction — it now outranks the source it corrected.');
  loadStats();
}

function autoGrow(el) {
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 160) + 'px';
}
const qInput = document.getElementById('q');
qInput.addEventListener('input', () => autoGrow(qInput));
qInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    document.getElementById('cmd').requestSubmit();
  }
});

function isRevertAllCommand(text) {
  return /^(revert|undo)\\s+(all|everything)\\b/i.test(text.trim());
}

async function submitCommand(text) {
  if (isRevertAllCommand(text) && !confirm('This reverts every un-reverted edit across the whole corpus back to its earliest recorded state. Continue?')) {
    return { ok: false, intent: 'revert_all', error: 'cancelled' };
  }
  addMsg('user', esc(text));
  const res = await fetch('/api/command', { method: 'POST', headers: {'content-type':'application/json'},
    body: JSON.stringify({ text, team: currentTeam || null }) });
  const result = await res.json();
  if (!result.ok) {
    addMsg('error', `<strong>[${result.intent}]</strong> ${esc(result.error)}`);
  } else if (result.intent === 'ask') {
    renderAskAnswer(result.answer);
  } else if (result.intent === 'versions') {
    addMsg('brain', esc(result.text).replace(/\\n/g, '<br>'));
  } else if (result.intent === 'sql') {
    renderSqlResult(result);
  } else if (result.intent === 'view') {
    renderViewResult(result);
  } else {
    renderEditResult(result);
  }
  loadStats(); loadActivity(); loadVersions();
  return result;
}

document.getElementById('cmd').addEventListener('submit', async (e) => {
  e.preventDefault();
  const input = document.getElementById('q');
  const text = input.value.trim();
  if (!text) return;
  input.value = '';
  autoGrow(input);
  await submitCommand(text);
});

document.getElementById('uploadBtn').addEventListener('click', async () => {
  const files = document.getElementById('uploadInput').files;
  const out = document.getElementById('uploadResult');
  if (!files.length) { out.textContent = 'Choose a file first.'; return; }
  out.textContent = 'Uploading…';
  let lines = [];
  for (const file of files) {
    const content = await file.text();
    const res = await fetch('/api/upload', { method: 'POST', headers: {'content-type':'application/json'},
      body: JSON.stringify({ filename: file.name, content }) });
    const data = await res.json();
    if (data.error) { lines.push(`${file.name}: ${data.error}`); continue; }
    lines.push(`${file.name} -> ${data.path} (entry #${data.entry.id})`);
    const bubble = addMsg('system', `<strong>[upload]</strong> ${esc(file.name)} — indexed before anything else happened:`);
    if (data.index_trace && data.index_trace.length) {
      const traceEl = document.createElement('div');
      traceEl.className = 'index-trace';
      data.index_trace.forEach(step => {
        const row = document.createElement('div');
        row.className = 'index-trace-step';
        row.innerHTML = `<span class="dot">&#10003;</span><span>${esc(step)}</span>`;
        traceEl.appendChild(row);
      });
      bubble.appendChild(traceEl);
    }
    const summaryLine = document.createElement('div');
    summaryLine.style.marginTop = '8px';
    summaryLine.style.color = '#8b93a7';
    summaryLine.style.fontSize = '11.5px';
    summaryLine.textContent = data.entry.summary;
    bubble.appendChild(summaryLine);
  }
  out.textContent = lines.join('\\n');
  loadStats(); loadTeams(); loadActivity(); loadVersions();
});

document.getElementById('relinkBtn').addEventListener('click', async () => {
  const out = document.getElementById('relinkResult');
  out.textContent = 'Re-linking…';
  const res = await fetch('/api/relink', { method: 'POST' });
  const data = await res.json();
  out.textContent = `Considered ${data.docs_considered} docs, updated ${data.changed_files.length} file(s).`;
  loadActivity(); loadVersions(); if (typeof loadGraph === 'function' && graphViewActive) loadGraph();
});

async function loadStats() {
  const res = await fetch('/api/stats');
  const s = await res.json();
  document.getElementById('statChunks').textContent = s.chunks;
  document.getElementById('statCorrections').textContent = s.corrections;
  document.getElementById('statDocs').textContent = s.documents;
}

async function loadTeams() {
  const res = await fetch('/api/teams');
  const teamsList = await res.json();
  const el = document.getElementById('teamChips');
  el.innerHTML = '';
  const all = document.createElement('button');
  all.className = 'chip' + (currentTeam === '' ? ' active' : '');
  all.textContent = 'All';
  all.onclick = () => { currentTeam = ''; loadTeams(); };
  el.appendChild(all);
  teamsList.forEach(t => {
    const chip = document.createElement('button');
    chip.className = 'chip' + (currentTeam === t.id ? ' active' : '');
    chip.textContent = `${t.title} (${t.count})`;
    chip.onclick = () => { currentTeam = t.id; loadTeams(); };
    el.appendChild(chip);
  });
}

async function loadTools() {
  const el = document.getElementById('tools');
  if (currentRole !== 'editor') {
    el.innerHTML = '<div class="tools-locked">Log in with an editor account to build and run tools.</div>';
    return;
  }
  const res = await fetch('/api/tools');
  if (!res.ok) {
    el.innerHTML = '<div class="tools-locked">Log in with an editor account to build and run tools.</div>';
    return;
  }
  const list = await res.json();
  el.innerHTML = '';
  list.forEach(t => {
    const btn = document.createElement('button');
    btn.className = 'tool-btn';
    btn.innerHTML = `<b>${esc(t.name)}</b><span class="desc">${esc(t.description)}</span>`;
    btn.onclick = async () => {
      const kwargs = {};
      for (const p of t.params) {
        const hasDefault = p.default !== null && p.default !== undefined;
        const label = hasDefault ? `${p.name} (${p.type}, default ${p.default}):` : `${p.name} (${p.type}, required):`;
        const val = prompt(`${t.name} — ${label}`, hasDefault ? String(p.default) : '');
        if (val === null) return;
        if (val !== '') kwargs[p.name] = val;
      }
      const argStr = Object.entries(kwargs).map(([k, v]) => `${k}=${v}`).join(', ');
      addMsg('user', `[tool] ${esc(t.name)}(${esc(argStr)})`);
      const res = await fetch('/api/tools/' + t.name, { method: 'POST', headers: {'content-type':'application/json'},
        body: JSON.stringify(kwargs) });
      renderToolResult(t.name, await res.json());
    };
    el.appendChild(btn);
  });
}

function renderToolResult(name, data) {
  if (data.error) { addMsg('error', `<strong>[${esc(name)}]</strong> ${esc(data.error)}`); return; }
  if (data.answer !== undefined && data.citations !== undefined) { renderAskAnswer(data); return; }
  if (data.columns !== undefined && data.rows !== undefined) { renderSqlResult(data); return; }
  const bubble = addMsg('brain', `<strong>[${esc(name)}]</strong>`);
  const pre = document.createElement('pre');
  pre.style.cssText = 'white-space:pre-wrap; font-size:11.5px; margin-top:8px; color:#d6dae2; max-height:320px; overflow:auto;';
  pre.textContent = JSON.stringify(data, null, 2);
  bubble.appendChild(pre);
}

function badgeClass(intent) {
  return {
    ask: 'badge-ask', trade: 'badge-trade', replace: 'badge-replace', upload: 'badge-upload',
    revert: 'badge-revert', insert: 'badge-insert', instruction: 'badge-instruction',
    relink: 'badge-relink', unrecognized_edit: 'badge-unrecognized_edit', revert_all: 'badge-revert_all',
    manual_link: 'badge-manual_link', manual_unlink: 'badge-manual_unlink', clear_links: 'badge-clear_links',
    sql: 'badge-sql', view: 'badge-sql', line_edit: 'badge-insert', line_move: 'badge-trade',
  }[intent] || 'badge-ask';
}

async function loadActivity() {
  const res = await fetch('/api/log?limit=30');
  const entries = await res.json();
  const el = document.getElementById('activityList');
  el.innerHTML = '';
  entries.forEach(e => {
    const div = document.createElement('div');
    div.className = 'log-entry';
    div.innerHTML = `
      <div class="meta">#${e.id} · ${e.ts_iso}${e.reverted ? ' · <span class="reverted-flag">REVERTED</span>' : ''}</div>
      <div class="cmdtext"><span class="badge-intent ${badgeClass(e.intent)}">${e.intent}</span>${esc(e.command.slice(0,80))}</div>
      <div class="summary">${esc(e.summary.slice(0,140))}</div>
    `;
    el.appendChild(div);
  });
}

async function loadVersions() {
  const res = await fetch('/api/versions?limit=40');
  const rows = await res.json();
  const el = document.getElementById('versionList');
  el.innerHTML = '';
  if (!rows.length) {
    el.innerHTML = '<div class="vmeta" style="color:#6b7280">No file changes recorded yet.</div>';
    return;
  }
  rows.forEach(v => {
    const div = document.createElement('div');
    div.className = 'version-row';
    div.innerHTML = `
      <div class="vpath">${esc(v.path)}</div>
      <div class="vmeta">
        <span class="badge-intent ${badgeClass(v.intent)}">${v.intent}</span>
        ${v.ts_iso}${v.reverted ? ' · <span class="reverted-flag">REVERTED</span>' : ''}
      </div>
    `;
    div.style.cursor = 'pointer';
    div.title = 'Click to view diff for this change';
    div.onclick = async () => {
      const res2 = await fetch('/api/diff/' + v.activity_id);
      const diffs = await res2.json();
      const text = diffs[v.path] || Object.values(diffs)[0] || '(no diff available)';
      addMsg('system', `<strong>diff · ${esc(v.path)}</strong><div class="diff-block" style="display:block; margin-top:8px;">${esc(text)}</div>`);
    };
    el.appendChild(div);
  });
}

function switchHistoryTab(which) {
  document.getElementById('activityPanel').style.display = which === 'activity' ? 'block' : 'none';
  document.getElementById('versionsPanel').style.display = which === 'versions' ? 'block' : 'none';
  document.getElementById('tabActivity').classList.toggle('active', which === 'activity');
  document.getElementById('tabVersions').classList.toggle('active', which === 'versions');
}
document.getElementById('tabActivity').onclick = () => switchHistoryTab('activity');
document.getElementById('tabVersions').onclick = () => switchHistoryTab('versions');

// ---- graph view ----
let graphViewActive = false;
let graphNodes = {};
let graphEdges = [];
let dragState = null;
let linkState = null;
let canvasSize = { w: 800, h: 500 };

function switchView(view) {
  graphViewActive = (view === 'graph');
  document.getElementById('mainView').classList.toggle('hidden-view', graphViewActive);
  document.getElementById('graphView').classList.toggle('active', graphViewActive);
  document.getElementById('viewChatBtn').classList.toggle('active', !graphViewActive);
  document.getElementById('viewGraphBtn').classList.toggle('active', graphViewActive);
  if (graphViewActive) loadGraph();
}
document.getElementById('viewChatBtn').onclick = () => switchView('chat');
document.getElementById('viewGraphBtn').onclick = () => switchView('graph');

document.getElementById('clearLinksBtn').onclick = async () => {
  if (!confirm('Remove every link between every document? This clears related: everywhere — you can rebuild it by hand afterward.')) return;
  const res = await fetch('/api/graph/clear', { method: 'POST', headers: {'content-type':'application/json'}, body: '{}' });
  const data = await res.json();
  loadGraph(); loadActivity(); loadVersions();
};

async function loadSettings() {
  const res = await fetch('/api/settings');
  const s = await res.json();
  document.getElementById('autoLinkToggle').checked = !!s.auto_link_on_upload;
}
document.getElementById('autoLinkToggle').addEventListener('change', async (e) => {
  await fetch('/api/settings', { method: 'POST', headers: {'content-type':'application/json'},
    body: JSON.stringify({ key: 'auto_link_on_upload', value: e.target.checked }) });
});

// ---- auth ----
let currentRole = 'anonymous';

function applyEditorUI() {
  const isEditor = currentRole === 'editor';
  document.getElementById('uploadBtn').disabled = !isEditor;
  document.getElementById('uploadBtn').title = isEditor ? '' : 'Log in with an editor account to upload';
  document.getElementById('clearLinksBtn').disabled = !isEditor;
  document.getElementById('clearLinksBtn').title = isEditor ? '' : 'Log in with an editor account to edit links';
  document.getElementById('relinkBtn').disabled = !isEditor;
  document.getElementById('autoLinkToggle').disabled = !isEditor;
  [document.getElementById('uploadBtn'), document.getElementById('clearLinksBtn'), document.getElementById('relinkBtn')]
    .forEach(b => { b.style.opacity = isEditor ? '1' : '0.5'; b.style.cursor = isEditor ? 'pointer' : 'not-allowed'; });
  loadTools();
}

async function loadWhoami() {
  const res = await fetch('/api/whoami');
  const s = await res.json();
  currentRole = s.role;
  const statusEl = document.getElementById('authStatus');
  if (s.logged_in) {
    statusEl.innerHTML = `${esc(s.username)} · <span class="role-${s.role}">${s.role}</span>`;
    document.getElementById('loginBtn').style.display = 'none';
    document.getElementById('logoutBtn').style.display = 'inline-block';
  } else {
    statusEl.innerHTML = '<span class="role-anonymous">viewing only</span>';
    document.getElementById('loginBtn').style.display = 'inline-block';
    document.getElementById('logoutBtn').style.display = 'none';
  }
  applyEditorUI();
}

function openLoginModal() {
  document.getElementById('loginError').textContent = '';
  document.getElementById('loginUsername').value = '';
  document.getElementById('loginPassword').value = '';
  document.getElementById('loginModalOverlay').classList.remove('hidden');
  document.getElementById('loginUsername').focus();
}
function closeLoginModal() {
  document.getElementById('loginModalOverlay').classList.add('hidden');
}

document.getElementById('loginBtn').onclick = openLoginModal;
document.getElementById('loginCancel').onclick = closeLoginModal;
document.getElementById('loginModalOverlay').onclick = (e) => { if (e.target.id === 'loginModalOverlay') closeLoginModal(); };

async function doLogin() {
  const username = document.getElementById('loginUsername').value.trim();
  const password = document.getElementById('loginPassword').value;
  const errEl = document.getElementById('loginError');
  if (!username || !password) { errEl.textContent = 'Enter both fields.'; return; }
  const res = await fetch('/api/login', { method: 'POST', headers: {'content-type':'application/json'},
    body: JSON.stringify({ username, password }) });
  const data = await res.json();
  if (!res.ok) { errEl.textContent = data.error || 'Login failed.'; return; }
  closeLoginModal();
  await loadWhoami();
  addMsg('system', `Logged in as <strong>${esc(data.username)}</strong> (${esc(data.role)}).`);
}
document.getElementById('loginSubmit').onclick = doLogin;
document.getElementById('loginPassword').addEventListener('keydown', (e) => { if (e.key === 'Enter') doLogin(); });

document.getElementById('logoutBtn').onclick = async () => {
  await fetch('/api/logout', { method: 'POST', headers: {'content-type':'application/json'}, body: '{}' });
  await loadWhoami();
  addMsg('system', 'Logged out — back to view-only.');
};

async function loadGraph() {
  const res = await fetch('/api/graph');
  const data = await res.json();
  graphNodes = {};
  data.nodes.forEach(n => { graphNodes[n.id] = n; });
  graphEdges = data.edges;
  renderGraph();
}

function tileCenter(id) {
  const n = graphNodes[id];
  return { x: n.x + 110, y: n.y + 45 };
}

function renderGraph() {
  const canvas = document.getElementById('graphCanvas');
  canvas.querySelectorAll('.graph-tile').forEach(el => el.remove());

  let maxX = 800, maxY = 500;
  Object.values(graphNodes).forEach(n => {
    maxX = Math.max(maxX, n.x + 260);
    maxY = Math.max(maxY, n.y + 160);
  });
  canvasSize = { w: maxX, h: maxY };
  canvas.style.width = maxX + 'px';
  canvas.style.height = maxY + 'px';

  Object.values(graphNodes).forEach(n => {
    const tile = document.createElement('div');
    tile.className = 'graph-tile';
    tile.style.left = n.x + 'px';
    tile.style.top = n.y + 'px';
    tile.dataset.id = n.id;
    tile.innerHTML = `<div class="gt-title">${esc(n.title)}</div><div class="gt-meta">${esc(n.team)} · ${n.chunks} chunk(s)</div>`;
    const connector = document.createElement('div');
    connector.className = 'graph-connector';
    connector.title = 'Drag to another tile to link them';
    tile.appendChild(connector);
    canvas.appendChild(tile);

    tile.addEventListener('mousedown', (e) => {
      if (e.target === connector) return;
      e.preventDefault();
      const rect = canvas.getBoundingClientRect();
      dragState = { id: n.id, offsetX: e.clientX - rect.left - n.x, offsetY: e.clientY - rect.top - n.y };
      tile.classList.add('dragging');
    });

    connector.addEventListener('mousedown', (e) => {
      e.preventDefault();
      e.stopPropagation();
      const line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
      line.setAttribute('stroke', '#3a6ff7');
      line.setAttribute('stroke-width', '2');
      line.setAttribute('stroke-dasharray', '4,3');
      document.getElementById('graphEdgesSvg').appendChild(line);
      linkState = { fromId: n.id, line: line };
    });
  });

  drawEdges();
}

function drawEdges() {
  const svg = document.getElementById('graphEdgesSvg');
  svg.querySelectorAll('.perm-edge').forEach(el => el.remove());
  document.querySelectorAll('.graph-edge-remove').forEach(el => el.remove());
  svg.setAttribute('width', canvasSize.w);
  svg.setAttribute('height', canvasSize.h);

  const canvas = document.getElementById('graphCanvas');
  graphEdges.forEach(edge => {
    if (!graphNodes[edge.a] || !graphNodes[edge.b]) return;
    const p1 = tileCenter(edge.a), p2 = tileCenter(edge.b);
    const line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
    line.setAttribute('class', 'perm-edge');
    line.setAttribute('x1', p1.x); line.setAttribute('y1', p1.y);
    line.setAttribute('x2', p2.x); line.setAttribute('y2', p2.y);
    line.setAttribute('stroke', edge.manual ? '#5fb0a5' : '#3a4050');
    line.setAttribute('stroke-width', edge.manual ? '2.5' : '1.5');
    if (!edge.manual) line.setAttribute('stroke-dasharray', '5,4');
    svg.appendChild(line);

    const midX = (p1.x + p2.x) / 2, midY = (p1.y + p2.y) / 2;
    const removeBtn = document.createElement('div');
    removeBtn.className = 'graph-edge-remove';
    removeBtn.textContent = '\\u00d7';
    removeBtn.style.left = (midX - 9) + 'px';
    removeBtn.style.top = (midY - 9) + 'px';
    removeBtn.title = edge.manual ? 'Remove this manual link' : 'Remove this auto-computed link';
    removeBtn.onclick = async (ev) => {
      ev.stopPropagation();
      await fetch('/api/graph/unlink', { method: 'POST', headers: {'content-type':'application/json'}, body: JSON.stringify({ a: edge.a, b: edge.b }) });
      loadGraph(); loadActivity(); loadVersions();
    };
    canvas.appendChild(removeBtn);
  });
}

document.addEventListener('mousemove', (e) => {
  if (!dragState && !linkState) return;
  const canvas = document.getElementById('graphCanvas');
  const rect = canvas.getBoundingClientRect();
  if (dragState) {
    const n = graphNodes[dragState.id];
    n.x = Math.max(0, e.clientX - rect.left - dragState.offsetX);
    n.y = Math.max(0, e.clientY - rect.top - dragState.offsetY);
    const tile = canvas.querySelector('.graph-tile[data-id="' + dragState.id + '"]');
    if (tile) { tile.style.left = n.x + 'px'; tile.style.top = n.y + 'px'; }
    drawEdges();
  } else if (linkState) {
    const p1 = tileCenter(linkState.fromId);
    const x2 = e.clientX - rect.left, y2 = e.clientY - rect.top;
    linkState.line.setAttribute('x1', p1.x); linkState.line.setAttribute('y1', p1.y);
    linkState.line.setAttribute('x2', x2); linkState.line.setAttribute('y2', y2);
  }
});

document.addEventListener('mouseup', async (e) => {
  if (dragState) {
    const id = dragState.id;
    const n = graphNodes[id];
    const tile = document.querySelector('.graph-tile[data-id="' + id + '"]');
    if (tile) tile.classList.remove('dragging');
    dragState = null;
    await fetch('/api/graph/position', { method: 'POST', headers: {'content-type':'application/json'}, body: JSON.stringify({ id: id, x: n.x, y: n.y }) });
  } else if (linkState) {
    const target = document.elementFromPoint(e.clientX, e.clientY);
    const tileEl = target ? target.closest('.graph-tile') : null;
    linkState.line.remove();
    const fromId = linkState.fromId;
    linkState = null;
    if (tileEl && tileEl.dataset.id && tileEl.dataset.id !== fromId) {
      const res = await fetch('/api/graph/link', { method: 'POST', headers: {'content-type':'application/json'}, body: JSON.stringify({ a: fromId, b: tileEl.dataset.id }) });
      const data = await res.json();
      if (data.error) addMsg('error', esc(data.error));
      loadGraph(); loadActivity(); loadVersions();
    }
  }
});

loadStats();
loadTeams();
loadTools();
loadActivity();
loadVersions();
loadSettings();
loadWhoami();
addMsg('brain', "Hi — I'm the Company Brain. Ask a question, or tell me what to change. <details class=\\"cmd-ref\\"><summary>Show all commands</summary><table class=\\"cmd-table\\"><tr><td><code>move &lt;item&gt; from &lt;doc A&gt; to &lt;doc B&gt;</code></td><td>relocate an item between two docs</td></tr><tr><td><code>replace 'X' with 'Y'</code></td><td>find &amp; replace, across every doc that has it</td></tr><tr><td><code>add 'X' to the top/bottom of &lt;doc&gt;</code></td><td>insert a line</td></tr><tr><td><code>view lines of &lt;doc&gt;</code></td><td>show every line, numbered</td></tr><tr><td><code>replace line N in &lt;doc&gt; with 'X'</code></td><td>edit one exact line (or click Edit on a numbered line)</td></tr><tr><td><code>move line N from &lt;doc A&gt; to line M in &lt;doc B&gt;</code></td><td>relocate one line between docs (<code>copy line ...</code> keeps the original)</td></tr><tr><td><code>in &lt;doc&gt;: &lt;question&gt;</code></td><td>ask about one document by name — shows owner + last-updated too</td></tr><tr><td><code>list documents</code></td><td>every doc at a glance (or <code>list documents for &lt;team&gt;</code>)</td></tr><tr><td><code>SELECT ... FROM documents</code></td><td>real read-only SQL (schema: documents, chunks)</td></tr><tr><td><code>versions of &lt;doc&gt;</code></td><td>edit history, including linked docs</td></tr><tr><td><code>undo</code></td><td>revert just your own last edit</td></tr><tr><td><code>revert all</code></td><td>revert every un-reverted edit, corpus-wide (asks to confirm)</td></tr></table><div class=\\"cmd-note\\">Uploads are indexed (meaning + SQL) before anything else touches them — you'll see each step. Anything edit-shaped that doesn't match a pattern above fails loudly instead of guessing.</div></details>");
</script>
</body>
</html>
"""


def _stats() -> dict:
    index = qa.get_index()
    corrections = sum(1 for c in index.chunks if c.kind == "correction")
    docs = {c.doc_id for c in index.chunks if c.kind == "doc"}
    return {"chunks": len(index.chunks), "corrections": corrections, "documents": len(docs)}


def _teams() -> list[dict]:
    index = qa.get_index()
    titles: dict[str, str] = {}
    counts: Counter = Counter()
    for c in index.chunks:
        if c.kind != "doc":
            continue
        titles.setdefault(c.team, c.title.split(" — ")[0] if " — " in c.title else c.title)
        counts[c.team] += 1
    return [{"id": t, "title": titles[t], "count": n} for t, n in sorted(counts.items())]


def _version_feed(limit: int = 60) -> list[dict]:
    """Version-history log, enriched with the intent/command of the
    activity entry that produced each version — self-contained, so the
    panel doesn't need a second lookup against the activity log to make
    sense of what it's showing."""
    activity_map = {e["id"]: e for e in activity.list_entries(500)}
    out = []
    for v in versions.list_versions(limit):
        a = activity_map.get(v["activity_id"], {})
        out.append({
            "id": v["id"],
            "activity_id": v["activity_id"],
            "path": v["path"],
            "ts_iso": v["ts_iso"],
            "intent": a.get("intent", "?"),
            "command": a.get("command", ""),
            "reverted": a.get("reverted", False),
        })
    return out


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, payload, status: int = 200):
        body = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        if not length:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _session_token(self) -> str | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        cookie = SimpleCookie()
        cookie.load(raw)
        morsel = cookie.get(auth.SESSION_COOKIE_NAME)
        return morsel.value if morsel else None

    def _role(self) -> str:
        return auth.role_for_token(self._session_token())

    def _require_editor(self) -> bool:
        """Sends the 403 itself if the caller isn't an editor. Returns
        True if the request may proceed. Shape matches router.route()'s
        error responses ({ok, intent, error}) so the same client-side
        error rendering handles both without a special case."""
        if self._role() != "editor":
            self._send_json(
                {
                    "ok": False,
                    "intent": "auth",
                    "error": "Editor access required for this action. Log in with an editor account first.",
                },
                403,
            )
            return False
        return True

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/api/stats":
            self._send_json(_stats())
        elif path == "/api/teams":
            self._send_json(_teams())
        elif path == "/api/tools":
            if not self._require_editor():
                return
            self._send_json(tools.list_tools())
        elif path == "/api/log":
            from urllib.parse import parse_qs
            qs = parse_qs(urlparse(self.path).query)
            limit = int(qs.get("limit", ["30"])[0])
            self._send_json(activity.list_entries(limit))
        elif path.startswith("/api/diff/"):
            entry_id = int(path.rsplit("/", 1)[-1])
            self._send_json(activity.diff_entry(entry_id))
        elif path == "/api/versions":
            from urllib.parse import parse_qs
            qs = parse_qs(urlparse(self.path).query)
            limit = int(qs.get("limit", ["60"])[0])
            self._send_json(_version_feed(limit))
        elif path == "/api/graph":
            self._send_json(graph.get_graph())
        elif path == "/api/settings":
            self._send_json(settings.load())
        elif path == "/api/whoami":
            token = self._session_token()
            session = auth.get_session(token)
            if session:
                self._send_json({"logged_in": True, "username": session["username"], "role": session["role"]})
            else:
                self._send_json({"logged_in": False, "username": None, "role": "anonymous"})
        else:
            self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            data = self._read_json()
        except json.JSONDecodeError:
            self._send_json({"error": "invalid json"}, 400)
            return

        if path == "/api/login":
            username = data.get("username", "")
            password = data.get("password", "")
            role = auth.verify_password(username, password)
            if role is None:
                self._send_json({"error": "Invalid username or password."}, 401)
                return
            token = auth.create_session(username, role)
            body = json.dumps({"ok": True, "username": username, "role": role}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header(
                "Set-Cookie",
                f"{auth.SESSION_COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax",
            )
            self.end_headers()
            self.wfile.write(body)
            return
        elif path == "/api/logout":
            auth.delete_session(self._session_token())
            body = json.dumps({"ok": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header(
                "Set-Cookie",
                f"{auth.SESSION_COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0",
            )
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/command":
            text = data.get("text", "").strip()
            team = data.get("team") or None
            if not text:
                self._send_json({"error": "empty command"}, 400)
                return
            if router.classify(text) in WRITE_INTENTS and not self._require_editor():
                return
            session = auth.get_session(self._session_token())
            activity.set_current_username(session["username"] if session else "")
            self._send_json(router.route(text, team=team, role=self._role()))
        elif path == "/api/upload":
            if not self._require_editor():
                return
            filename = data.get("filename", "")
            content = data.get("content", "")
            error = uploads.validate_filename(filename)
            if error:
                self._send_json({"error": error}, 400)
                return
            self._send_json(uploads.save_upload(filename, content, team_hint=data.get("team")))
        elif path == "/api/relink":
            if not self._require_editor():
                return
            self._send_json(linker.auto_link())
        elif path == "/api/feedback":
            if not self._require_editor():
                return
            entry = feedback.record(
                question=data.get("question", ""),
                chunk_id=data.get("chunk_id", ""),
                rating=data.get("rating", ""),
                correction=data.get("correction", ""),
                team=data.get("team") or "unknown",
            )
            if entry["rating"] == "down" and entry["correction"]:
                qa.refresh_index()
            self._send_json({"ok": True})
        elif path.startswith("/api/revert/"):
            if not self._require_editor():
                return
            entry_id = int(path.rsplit("/", 1)[-1])
            try:
                self._send_json(activity.revert_entry(entry_id))
            except (KeyError, ValueError) as e:
                self._send_json({"error": str(e)}, 400)
        elif path == "/api/graph/link":
            if not self._require_editor():
                return
            try:
                self._send_json(graph.add_link(data.get("a", ""), data.get("b", "")))
            except (KeyError, ValueError) as e:
                self._send_json({"error": str(e)}, 400)
        elif path == "/api/graph/unlink":
            if not self._require_editor():
                return
            try:
                self._send_json(graph.remove_link(data.get("a", ""), data.get("b", "")))
            except (KeyError, ValueError) as e:
                self._send_json({"error": str(e)}, 400)
        elif path == "/api/graph/position":
            # cosmetic layout only, no content change — open to any viewer
            graph.save_position(data.get("id", ""), float(data.get("x", 0)), float(data.get("y", 0)))
            self._send_json({"ok": True})
        elif path == "/api/graph/clear":
            if not self._require_editor():
                return
            self._send_json(graph.clear_all_links())
        elif path == "/api/settings":
            if not self._require_editor():
                return
            self._send_json(settings.set_value(data.get("key", ""), data.get("value")))
        elif path.startswith("/api/tools/"):
            if not self._require_editor():
                return
            name = path.rsplit("/", 1)[-1]
            try:
                self._send_json(tools.invoke_tool(name, **{k: v for k, v in data.items() if v}))
            except (KeyError, TypeError, ValueError) as e:
                self._send_json({"error": str(e)}, 400)
        else:
            self._send_json({"error": "not found"}, 404)


def serve(port: int = 8765, host: str = "127.0.0.1"):
    """host defaults to localhost-only — the safe default for running this
    on your own machine. Pass host="0.0.0.0" (what hosting platforms like
    Render need) to accept connections from outside the machine; the CLI's
    --host flag is how that gets set, never a silent default.
    """
    qa.get_index()
    seeded = auth.ensure_seed_user()
    httpd = ThreadingHTTPServer((host, port), Handler)
    display_host = "127.0.0.1" if host == "0.0.0.0" else host
    print(f"Company Brain running at http://{display_host}:{port}")
    if seeded:
        print(
            "\nNo editor accounts existed yet — created one:\n"
            f"  username: {seeded['username']}\n"
            f"  password: {seeded['password']}\n"
            f"(also saved to var/INITIAL_EDITOR_CREDENTIALS.txt — add more with "
            f"`python3 -m brain adduser <name> <password>`)\n"
        )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
