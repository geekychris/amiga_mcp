// "Watch walkthrough": pick a game, replay its captioned input script on WinUAE, show the captions.
// Used by the DevBench header (index.html) and the debugger page (debug.html); talks only to /api/walkthrough/*.
(function () {
  'use strict';
  const box = document.getElementById('walkthroughBox');
  if (!box) return;
  const select = box.querySelector('select');
  const button = box.querySelector('button');
  const bar = document.createElement('div');
  bar.id = 'walkthroughCaption';
  bar.setAttribute('data-testid', 'walkthrough-caption');
  bar.style.cssText = 'display:none;position:fixed;left:50%;bottom:16px;transform:translateX(-50%);max-width:80vw;' +
    'background:rgba(20,22,28,.94);color:#fff;border:1px solid #4aa3ff;border-radius:8px;padding:8px 14px;' +
    'font:14px system-ui,sans-serif;z-index:9999;box-shadow:0 4px 16px rgba(0,0,0,.5)';
  const text = document.createElement('span');
  const stop = document.createElement('button');
  stop.textContent = 'Stop';
  stop.style.marginLeft = '12px';
  bar.append(text, stop);
  document.body.appendChild(bar);
  let timer = null;

  async function api(op, body) {
    const r = await fetch('/api/walkthrough/' + op, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const j = await r.json();
    if (!j.ok) throw new Error(j.error || r.statusText);
    return j.result;
  }

  function render(s) {
    const live = ['starting', 'launching', 'playing'].includes(s.state);
    bar.style.display = s.state && s.state !== 'idle' ? 'block' : 'none';
    let msg = s.title ? s.title + ': ' : '';
    if (s.state === 'launching' || s.state === 'starting') msg += 'launching the game…';
    else if (s.state === 'playing') msg += s.caption || 'playing…';
    else if (s.state === 'done') msg += 'walkthrough finished';
    else if (s.state === 'failed') msg += 'failed: ' + ((s.failures || [s.error || '']).join('; '));
    else if (s.state === 'stopped') msg += 'stopped';
    text.textContent = msg;
    stop.style.display = live ? '' : 'none';
    button.disabled = live;
    if (!live && timer) { clearInterval(timer); timer = null; }
  }

  function poll() {
    if (timer) return;
    timer = setInterval(async () => { try { render(await api('status')); } catch (e) { text.textContent = e.message; } }, 700);
  }

  async function load() {
    try {
      const games = (await api('list')).filter((g) => g.has_walkthrough);
      select.textContent = '';
      for (const g of games) {
        const o = document.createElement('option');
        o.value = g.id; o.textContent = g.title;
        select.appendChild(o);
      }
      box.style.display = games.length ? '' : 'none';
    } catch (e) { box.style.display = 'none'; }
  }

  button.addEventListener('click', async () => {
    try { render(await api('play', { game: select.value })); poll(); }
    catch (e) { bar.style.display = 'block'; text.textContent = e.message; stop.style.display = 'none'; }
  });
  stop.addEventListener('click', async () => { try { render(await api('stop', {})); } catch (e) { text.textContent = e.message; } });
  load().then(async () => { try { const s = await api('status'); render(s); if (['starting', 'launching', 'playing'].includes(s.state)) poll(); } catch (e) { /* idle */ } });
})();
