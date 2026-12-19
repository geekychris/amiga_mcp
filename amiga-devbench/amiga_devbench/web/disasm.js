// Whole-memory 68k disassembler page. Talks only to /api/disasm/*.
'use strict';
const $ = (id) => document.getElementById(id);
let state = { src: {}, first: null, next: null, history: [], items: [], sel: null, labels: {} };

function hex(n, w = 8) { return n.toString(16).toUpperCase().padStart(w, '0'); }
function num(text) {
  const t = String(text).trim().toLowerCase();
  if (!t) return null;
  const v = t.startsWith('0x') ? parseInt(t, 16) : t.startsWith('$') ? parseInt(t.slice(1), 16) : /^[0-9]+$/.test(t) ? parseInt(t, 10) : parseInt(t, 16);
  return Number.isNaN(v) ? null : v;
}
function fail(msg) { $('error').textContent = msg || ''; }

async function api(op, body) {
  const r = await fetch('/api/disasm/' + op, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const j = await r.json();
  if (!j.ok) throw new Error(j.error || r.statusText);
  return j.result;
}

async function source() {
  const mode = $('mode').value, src = {};
  const base = num($('base').value), load = num($('load').value);
  if (base !== null) src.base = base;
  if (load !== null) src.load_address = load;
  if (mode === 'file') src.file = $('file').value.trim();
  else if (mode === 'upload') {
    const f = $('upfile').files[0];
    if (!f) throw new Error('Choose a file to upload');
    const r = await fetch('/api/disasm/upload', { method: 'POST', body: await f.arrayBuffer() });
    const j = await r.json();
    if (!j.ok) throw new Error(j.error);
    src.upload = j.result.id;
  } else { src.live = true; src.address = num($('laddr').value) || 0; src.length = num($('llen').value) || 0x10000; delete src.load_address; }
  return src;
}

function row(item) {
  const tr = document.createElement('tr');
  tr.className = `item ${item.kind} src-${item.source}`;
  tr.dataset.address = item.address;
  const cell = (cls, text) => { const td = document.createElement('td'); td.className = cls; td.textContent = text; tr.appendChild(td); return td; };
  cell('addr', hex(item.address));
  cell('bytes', item.bytes.length > 24 ? item.bytes.slice(0, 24) + '…' : item.bytes);
  cell('label', item.label ? item.label + ':' : '');
  let body;
  if (item.kind === 'code') body = item.text;
  else if (item.dtype === 'text') body = 'dc.b    "' + item.text + '"';
  else if (item.dtype === 'bss') body = 'ds.b    ' + item.size;
  else body = `${item.dtype}    ${item.bytes.match(/../g).join(' ')}`;
  const td = cell(item.dtype === 'text' ? 'text' : 'insn', body);
  if (item.target_label) td.textContent += `  → ${item.target_label}`;
  const note = [item.comment, item.custom, item.note].filter(Boolean).join('  ');
  cell('cmt', note ? '; ' + note : '');
  tr.addEventListener('click', () => select(item, tr));
  return tr;
}

async function select(item, tr) {
  document.querySelectorAll('tr.sel').forEach((e) => e.classList.remove('sel'));
  tr.classList.add('sel');
  state.sel = item;
  for (const id of ['b-label', 'b-comment', 'b-code', 'b-data', 'b-text', 'b-auto', 'b-entry']) $(id).disabled = false;
  $('xtarget').textContent = hex(item.address);
  try {
    const r = await api('xrefs', { ...state.src, address: item.address });
    const box = $('xrefs');
    box.textContent = '';
    if (!r.xrefs.length) box.textContent = 'none';
    for (const x of r.xrefs) {
      const a = document.createElement('a');
      a.href = '#'; a.textContent = `${hex(x.address)} ${x.kind}${x.label ? ' (' + x.label + ')' : ''}`;
      a.addEventListener('click', (e) => { e.preventDefault(); show(x.address); });
      box.appendChild(a); box.appendChild(document.createTextNode('\n'));
    }
  } catch (e) { fail(e.message); }
}

async function show(start) {
  fail('');
  try {
    const r = await api('range', { ...state.src, start, count: 200 });
    state.items = r.items; state.next = r.next;
    state.first = r.items.length ? r.items[0].address : start;
    const body = $('listing');
    body.textContent = '';
    for (const it of r.items) body.appendChild(row(it));
    const s = r.stats;
    $('info').textContent = `${r.source} · ${s.code_bytes} code / ${s.data_bytes} data bytes · ${s.labels} labels` + (r.warnings.length ? ' · ⚠ ' + r.warnings.join(' ') : '');
    const hit = body.querySelector(`tr[data-address="${r.items.find((i) => i.address <= start && start < i.address + i.size)?.address}"]`);
    if (hit) hit.classList.add('sel');
  } catch (e) { fail(e.message); }
}

async function annotate(changes) {
  try { await api('annotate', { ...state.src, ...changes }); await show(state.first); } catch (e) { fail(e.message); }
}

$('mode').addEventListener('change', () => { $('upfile').style.display = $('mode').value === 'upload' ? '' : 'none'; $('file').style.display = $('mode').value === 'file' ? '' : 'none'; });
$('load-btn').addEventListener('click', async () => {
  try { state.src = await source(); await show(null); } catch (e) { fail(e.message); }
});
$('next').addEventListener('click', () => { if (state.next !== null) { state.history.push(state.first); show(state.next); } });
$('prev').addEventListener('click', () => { if (state.history.length) show(state.history.pop()); });
$('goto-btn').addEventListener('click', async () => {
  const t = $('goto').value.trim();
  const direct = num(t);
  if (direct !== null && /^(0x|\$)?[0-9a-fA-F]+$/.test(t)) return show(direct);
  const hit = Object.entries(state.labels).find(([, n]) => n === t);
  if (hit) return show(Number(hit[0]));
  fail('Not an address; labels are matched once shown');
});
const sel = () => state.sel && hex(state.sel.address);
$('b-label').addEventListener('click', () => { const n = prompt('Label (empty removes)', state.sel.label || ''); if (n !== null) annotate({ labels: { [sel()]: n } }); });
$('b-comment').addEventListener('click', () => { const n = prompt('Comment', state.sel.note || ''); if (n !== null) annotate({ comments: { [sel()]: n } }); });
const mark = (type) => () => { const end = num(prompt('End address (exclusive)', hex(state.sel.address + state.sel.size)) || ''); if (end) annotate({ regions: [{ start: sel(), end: hex(end), type }] }); };
$('b-code').addEventListener('click', mark('code'));
$('b-data').addEventListener('click', mark('data'));
$('b-text').addEventListener('click', mark('text'));
$('b-auto').addEventListener('click', mark('auto'));
$('b-entry').addEventListener('click', () => annotate({ entries: [sel()] }));
$('b-export').addEventListener('click', async () => {
  fail('');
  try { const r = await api('export', state.src); $('export').textContent = `${r.report.verified ? 'verified byte-identical' : 'NOT verified (no assembler)'}; ${r.report.fallbacks} dc.w fallbacks\n\n` + r.source.split('\n').slice(0, 400).join('\n'); }
  catch (e) { fail(e.message); }
});
$('b-cov').addEventListener('click', async () => {
  fail('');
  $('cov').textContent = 'capturing…';
  try { const r = await api('coverage', { ...state.src, operation: 'capture', seconds: Number($('seconds').value) || 10 }); $('cov').textContent = `${r.covered} addresses covered`; await show(state.first); }
  catch (e) { fail(e.message); $('cov').textContent = ''; }
});
$('mode').dispatchEvent(new Event('change'));
const params = new URLSearchParams(location.search);
if (params.get('file')) { $('file').value = params.get('file'); $('load-btn').click(); }
