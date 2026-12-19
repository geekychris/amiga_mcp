// SPDX-License-Identifier: MIT
// Standalone 68k debugger page. Talks only to POST /api/winuae/{action}.
(() => {
  const $ = id => document.getElementById(id);
  const hex = (n, w = 8) => (n >>> 0).toString(16).padStart(w, '0');
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const S = { state: null, file: null, text: [], code: new Set(), selected: null, prev: {}, waiting: false, hw: 'paula', hwData: null };

  async function api(action, args = {}) {
    const r = await fetch('/api/winuae/' + action, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(args) });
    const j = await r.json();
    if (!j.ok) throw new Error(j.error || 'request failed');
    return j.result;
  }
  const prog = () => {
    const v = $('prog').value.trim();
    if (!v) return {};
    return /[\/\\]/.test(v) ? { file: v } : { project: v };
  };
  function fail(e) { $('error').textContent = e.message || String(e); }
  function clear() { $('error').textContent = ''; }
  async function guarded(fn) { clear(); try { return await fn(); } catch (e) { fail(e); } }

  // ── rendering ──
  function renderStatus() {
    const st = S.state, el = $('status');
    const text = !st ? 'disconnected' : !st.connected ? 'disconnected' : st.execution;
    el.textContent = text; el.className = 'status ' + text;
    const stopped = st && st.connected && st.execution === 'stopped';
    for (const id of ['btn-run', 'btn-step', 'btn-over', 'btn-out', 'btn-line-into', 'btn-line-over', 'btn-run-to', 'btn-rewind'])
      $(id).disabled = !stopped;
    $('btn-pause').disabled = !(st && st.connected && st.execution === 'running');
    $('btn-connect').textContent = st && st.connected ? 'Detach' : 'Attach';
    $('rec').checked = !!(st && st.rewind && st.rewind.enabled);
    $('rewind-depth').textContent = st && st.rewind ? st.rewind.depth : 0;
  }

  function renderRegisters() {
    const r = S.state && S.state.registers;
    if (!r) { $('registers').innerHTML = '<span class="hint">Pause to see registers.</span>'; $('flags').innerHTML = ''; return; }
    const names = [...Array(8).keys()].map(i => 'D' + i).concat([...Array(8).keys()].map(i => 'A' + i), ['PC', 'SR']);
    $('registers').innerHTML = '<div class="regs">' + names.map(n =>
      `<span data-reg="${n}" class="${S.prev[n] !== undefined && S.prev[n] !== r[n] ? 'changed' : ''}">${n} ${hex(r[n])}</span>`).join('') + '</div>';
    S.prev = Object.assign({}, r);
    $('flags').innerHTML = Object.entries(S.state.flags || {}).map(([k, v]) => `<span class="${v ? 'on' : ''}" data-flag="${k}">${k}${v ? '=1' : '=0'}</span>`).join('');
  }

  function renderCallStack() {
    const cs = S.state && S.state.call_stack;
    if (!cs) { $('callstack').innerHTML = ''; return; }
    $('callstack').innerHTML = '<table>' + cs.frames.map(f =>
      `<tr data-frame="${f.index}"><td>#${f.index}</td><td>${hex(f.pc)}</td><td>${esc(f.function || '?')}</td><td>${f.file ? esc(f.file) + ':' + f.line : ''}</td><td class="hint">${esc(f.source)}</td></tr>`).join('')
      + '</table>' + (cs.method === 'heuristic' ? '<div class="note">No debug info: frames are guessed from the stack.</div>' : '');
  }

  function renderWatches() {
    const items = S.state && S.state.watches || (S.state && S.state.watch_exprs) || [];
    $('watches').innerHTML = '<table>' + items.map(w =>
      `<tr data-watch="${w.id}"><td>${esc(w.expression)}</td><td class="${w.error ? 'err' : ''}">${w.error ? esc(w.error) : (w.value === undefined ? '' : w.value + ' ($' + w.hex + ')')}</td><td><button data-rm="${w.id}">x</button></td></tr>`).join('') + '</table>';
    document.querySelectorAll('[data-rm]').forEach(b => b.onclick = () => guarded(async () => { await api('watch_expr', { operation: 'remove', id: +b.dataset.rm }); await refresh(); }));
  }

  function renderBreakpoints() {
    const st = S.state; if (!st) return;
    const conds = {}; (st.break_if || []).forEach(c => conds[c.address] = c);
    const exec = (st.breakpoints || []).filter(b => b.kind === 0);
    const other = (st.breakpoints || []).filter(b => b.kind !== 0);
    $('breakpoints').innerHTML = '<table>' + exec.concat(other).map(b => {
      const c = conds[b.address];
      return `<tr data-bp="${b.address}"><td>${hex(b.address)}</td><td>${['exec', '', 'write', 'read', 'access'][b.kind] || b.kind}</td><td>${c ? 'if ' + esc(c.condition) + ` (${c.evaluated} eval, ${c.stops} stop)` : 'hits ' + b.hits}</td><td><button data-del="${b.kind}:${b.address}:${b.size}">x</button></td></tr>`;
    }).join('') + '</table>';
    document.querySelectorAll('[data-del]').forEach(b => b.onclick = () => guarded(async () => {
      const [k, a, z] = b.dataset.del.split(':').map(Number);
      if (k === 0 && conds[a]) await api('break_if', { operation: 'remove', address: a });
      else await api('breakpoint', { operation: 'remove', address: a, kind: ['execute', '', 'write', 'read', 'access'][k], size: z });
      await refresh();
    }));
    $('condition-note').textContent = st.condition ? (st.condition.error ? `Condition ${st.condition.condition} failed: ${st.condition.error}` : `Stopped because ${st.condition.condition}`) : '';
    renderSourceMarks();
  }

  async function loadSource(name) {
    if (S.file === name) return;
    S.file = name; S.text = []; S.code = new Set();
    try {
      const r = await api('source_file', Object.assign({ name }, prog()));
      S.text = r.lines; S.code = new Set(r.code_lines);
    } catch (e) { fail(e); }
  }

  let bpLines = {};
  async function computeBpLines() {
    bpLines = {};
    const st = S.state; if (!st || !S.file) return;
    const conds = {}; (st.break_if || []).forEach(c => conds[c.address] = true);
    for (const b of (st.breakpoints || []).filter(b => b.kind === 0)) {
      try {
        const w = await api('source_line', Object.assign({ address: b.address }, prog()));
        if (w.source === 'dwarf' && w.file === S.file) bpLines[w.line] = conds[b.address] ? 'cbp' : 'bp';
      } catch (e) { /* the breakpoint is outside the program */ }
    }
  }

  function renderSourceMarks() {
    document.querySelectorAll('#source .line').forEach(el => {
      const n = +el.dataset.line, g = el.querySelector('.gutter');
      g.className = 'gutter' + (bpLines[n] ? ' ' + bpLines[n] : '');
      g.textContent = bpLines[n] ? '●' : '○';
    });
  }

  async function renderSource() {
    const st = S.state, loc = st && st.location, box = $('source');
    if (!loc || loc.source !== 'dwarf') {
      S.file = null;
      $('src-title').textContent = 'Disassembly';
      if (st && st.registers) {
        try {
          const d = await api('disassemble', { address: st.registers.PC, count: 24 });
          box.textContent = (loc && loc.reason ? '; no source: ' + loc.reason + '\n' : '') + d.text;
        } catch (e) { box.textContent = e.message; }
      } else box.textContent = 'Attach and pause to see the program.';
      return;
    }
    await loadSource(loc.file);
    $('src-title').textContent = loc.file;
    box.innerHTML = S.text.map((t, i) => {
      const n = i + 1;
      return `<div class="line${S.code.has(n) ? ' code-line' : ''}${n === loc.line ? ' current' : ''}${n === S.selected ? ' selected' : ''}" data-line="${n}"><span class="gutter" data-gutter="${n}">○</span><span class="num">${n}</span><span class="text">${esc(t)}</span></div>`;
    }).join('');
    await computeBpLines(); renderSourceMarks();
    const cur = box.querySelector('.current'); if (cur) cur.scrollIntoView({ block: 'center' });
  }

  $('source').addEventListener('click', ev => {
    const el = ev.target.closest('.line'); if (!el) return;
    const n = +el.dataset.line;
    if (ev.target.classList.contains('gutter')) { toggleBreakpoint(n, ev.shiftKey); return; }
    S.selected = n;
    $('source').querySelectorAll('.line.selected').forEach(x => x.classList.remove('selected'));
    el.classList.add('selected');
  });

  async function toggleBreakpoint(line, conditional) {
    await guarded(async () => {
      const where = await api('source_line', Object.assign({ line, source: S.file }, prog()));
      if (!where.addresses.length) throw new Error('Line ' + line + ' has no code');
      const address = where.addresses[0];
      const existing = (S.state.breakpoints || []).some(b => b.kind === 0 && b.address === address);
      const conds = (S.state.break_if || []).some(c => c.address === address);
      if (existing) {
        if (conds) await api('break_if', { operation: 'remove', address });
        else await api('breakpoint', { operation: 'remove', address });
      } else if (conditional) {
        const condition = window.prompt('Stop at line ' + line + ' only if (expression):', 'd0 == 0');
        if (!condition) return;
        await api('break_line', Object.assign({ line, source: S.file, condition }, prog()));
      } else await api('break_line', Object.assign({ line, source: S.file }, prog()));
      await refresh();
    });
  }
  window.__debugToggleBreakpoint = toggleBreakpoint;   // for tests that cannot prompt

  async function renderStack() {
    if (!(S.state && S.state.registers)) { $('stack').innerHTML = ''; return; }
    try {
      const r = await api('stack', { depth: 12 });
      $('stack').innerHTML = '<table>' + r.words.map(w => `<tr class="${w.kind}"><td>${hex(w.address)}</td><td>${hex(w.value)}</td><td class="hint">${w.kind}</td></tr>`).join('') + '</table>';
    } catch (e) { $('stack').textContent = e.message; }
  }

  async function renderMemory(ev) {
    if (ev) ev.preventDefault();
    if (!(S.state && S.state.registers)) { $('memory').textContent = 'Pause to read memory.'; return; }
    await guarded(async () => {
      const text = $('mem-address').value.trim() || 'pc';
      const where = await api('eval_expr', Object.assign({ expression: text }, prog()));
      const size = Math.max(1, Math.min(1024, parseInt($('mem-size').value, 10) || 128));
      const r = await api('read_memory', { address: where.value, size });
      let name = '';
      try { const l = await api('lookup', { address: where.value }); name = l.name || l.region || ''; } catch (e) { /* no name */ }
      const bytes = r.hex.match(/../g) || [];
      let out = name ? '; ' + name + '\n' : '';
      for (let i = 0; i < bytes.length; i += 16) {
        const row = bytes.slice(i, i + 16);
        out += hex(where.value + i) + '  ' + row.join(' ').padEnd(47) + '  ' + row.map(b => { const c = parseInt(b, 16); return c >= 32 && c < 127 ? String.fromCharCode(c) : '.'; }).join('') + '\n';
      }
      $('memory').textContent = out;
    });
  }

  const HW_TABS = ['paula', 'denise', 'agnus', 'sprites', 'copper', 'blitter', 'cia'];
  function renderHwTabs() {
    $('hw-tabs').innerHTML = HW_TABS.map(t => `<button data-hw="${t}" class="${t === S.hw ? 'on' : ''}">${t}</button>`).join('');
    document.querySelectorAll('[data-hw]').forEach(b => b.onclick = () => { S.hw = b.dataset.hw; renderHwTabs(); renderHw(); });
  }
  function table(obj) {
    if (Array.isArray(obj)) return '<table>' + obj.map((v, i) => `<tr><td>${i}</td><td>${typeof v === 'object' ? esc(JSON.stringify(v)) : esc(v)}</td></tr>`).join('') + '</table>';
    return '<table>' + Object.entries(obj).map(([k, v]) => `<tr><td>${esc(k)}</td><td>${typeof v === 'object' ? (Array.isArray(v) && v.every(x => typeof x !== 'object') ? esc(v.join(', ')) : esc(JSON.stringify(v))) : (typeof v === 'number' && v > 255 ? '$' + hex(v) : esc(v))}</td></tr>`).join('') + '</table>';
  }
  async function renderHw() {
    if (!(S.state && S.state.registers)) { $('hw').textContent = 'Pause to inspect the chips.'; return; }
    try {
      const r = await api('hw_inspect', { chip: S.hw });
      $('hw').innerHTML = `<div data-hw-panel="${S.hw}">` + table(r[S.hw]) + '</div>';
    } catch (e) { $('hw').textContent = e.message; }
  }

  async function refresh() {
    try {
      S.state = await api('debug_state', prog());
    } catch (e) { fail(e); return; }
    renderStatus(); renderRegisters(); renderCallStack(); renderWatches(); renderBreakpoints();
    await renderSource(); await renderStack(); await renderMemory(); await renderHw();
  }

  // ── commands ──
  async function waitStop() {
    if (S.waiting) return; S.waiting = true;
    try {
      for (;;) {
        const r = await api('wait', { timeout: 5 });
        if (!r.timed_out) break;
        S.state = Object.assign(S.state || {}, { execution: 'running' }); renderStatus();
      }
    } catch (e) { fail(e); } finally { S.waiting = false; }
    await refresh();
  }
  const cmd = (action, args = {}, wait = false) => guarded(async () => {
    const r = await api(action, Object.assign({}, args));
    if (wait) await waitStop(); else await refresh();
    return r;
  });
  const stepLike = (action, args) => guarded(async () => { await api(action, args); await refresh(); });

  $('btn-connect').onclick = () => guarded(async () => {
    if (S.state && S.state.connected) await api('disconnect'); else { await api('connect'); }
    await refresh();
  });
  $('btn-run').onclick = () => guarded(async () => { await api('resume'); S.state.execution = 'running'; renderStatus(); await waitStop(); });
  $('btn-pause').onclick = () => cmd('pause');
  $('btn-step').onclick = () => stepLike('step', { count: 1, wait: true });
  $('btn-over').onclick = () => guarded(async () => { await api('step_over'); await waitStop(); });
  $('btn-out').onclick = () => stepLike('step_out', {});
  $('btn-line-into').onclick = () => stepLike('step_line', Object.assign({ mode: 'into' }, prog()));
  $('btn-line-over').onclick = () => stepLike('step_line', Object.assign({ mode: 'over' }, prog()));
  $('btn-run-to').onclick = () => guarded(async () => {
    if (!S.selected || !S.file) throw new Error('Select a source line first');
    await api('run_to', Object.assign({ line: S.selected, source: S.file, timeout: 30 }, prog()));
    await refresh();
  });
  $('rec').onchange = () => guarded(async () => { await api('rewind_enable', { enabled: $('rec').checked }); await refresh(); });
  $('btn-rewind').onclick = () => stepLike('rewind', {});
  $('watch-form').onsubmit = ev => { ev.preventDefault(); guarded(async () => {
    await api('watch_expr', Object.assign({ operation: 'add', expression: $('watch-input').value }, prog()));
    $('watch-input').value = ''; await refresh();
  }); };
  $('mem-form').onsubmit = renderMemory;
  document.addEventListener('keydown', ev => {
    if (ev.target.tagName === 'INPUT') return;
    const k = ev.key;
    if (k === 'F5') { ev.preventDefault(); $('btn-run').click(); }
    else if (k === 'F6') { ev.preventDefault(); $('btn-pause').click(); }
    else if (k === 'F10') { ev.preventDefault(); $('btn-over').click(); }
    else if (k === 'F11') { ev.preventDefault(); (ev.shiftKey ? $('btn-out') : $('btn-step')).click(); }
  });

  renderHwTabs();
  refresh();
})();
