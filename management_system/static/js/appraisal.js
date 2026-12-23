// 평가지: 쓰는 대로 저장, 제출, 돌려보내기 (직원·평가자 링크 화면)
(() => {
  const cfg = JSON.parse(document.getElementById('apData').textContent);
  const $ = id => document.getElementById(id), form = $('apForm'), state = $('apState');
  const post = async (action, body) => {
    let r;
    try {
      r = await fetch(`${cfg.url}/${action}`, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': cfg.csrf }, body: JSON.stringify(body) });
    } catch { throw new Error('서버에 연결되지 않았습니다'); }
    const d = await r.json().catch(() => ({}));
    if (!r.ok || !d.ok) throw Object.assign(new Error(d.message || '처리하지 못했습니다'), { problems: d.problems || [] });
    return d;
  };
  const show = list => { const u = $('apProblems'); u.replaceChildren(...list.map(t => Object.assign(document.createElement('li'), { textContent: t }))); u.classList.toggle('d-none', !list.length); };

  // ── 자기평가: 성과 줄 ──
  const box = $('apGoals');
  const filled = d => [...d.querySelectorAll('[data-f]')].some(i => i.value.trim());
  const sum = () => { const t = [...box.querySelectorAll('[data-f=weight]')].reduce((a, i) => a + Math.round((Number(i.value) || 0) * 100), 0) / 100; $('apSum').textContent = t; $('apSum').className = t === 100 ? 'text-success' : 'text-danger'; };
  const add = g => {
    const d = document.createElement('div'); d.className = 'ap-goal'; if (g.id) d.dataset.id = g.id;
    d.innerHTML = `<div class="d-flex gap-2 mb-1"><input class="form-control" data-f="name" maxlength="100" placeholder="성과 이름" aria-label="성과 이름"><div class="input-group ap-w"><input class="form-control text-end" data-f="weight" inputmode="decimal" aria-label="비중"><span class="input-group-text">%</span></div><button type="button" class="btn btn-link text-danger px-1" aria-label="이 성과 지우기">✕</button></div>
      <textarea class="form-control" data-f="result" rows="3" maxlength="2000" placeholder="한 일과 결과" aria-label="한 일과 결과"></textarea>`;
    d.querySelectorAll('[data-f]').forEach(i => { i.value = g[i.dataset.f] || ''; });
    d.querySelector('button').addEventListener('click', () => { if (filled(d) && !confirm('이 성과를 지울까요?')) return; d.remove(); sum(); changed(); });
    box.append(d);
  };
  const collect = () => {
    if (form.dataset.kind === 'self') return {
      goals: [...box.children].map(d => ({ id: d.dataset.id, ...Object.fromEntries([...d.querySelectorAll('[data-f]')].map(i => [i.dataset.f, i.value])) })),
      narr: Object.fromEntries([...form.querySelectorAll('[data-narr]')].map(t => [t.dataset.narr, t.value])) };
    const points = {}, reasons = {};
    form.querySelectorAll('[data-item]').forEach(f => { const c = f.querySelector('input:checked'); if (c) points[f.dataset.item] = c.value === 'na' ? 'na' : Number(c.value); reasons[f.dataset.item] = f.querySelector('[data-reason]').value; });
    return { points, reasons, memo: $('memo').value, feedback: $('feedback').value };
  };

  // ── 저장: 한 번에 하나씩, 저장 중에 바뀐 것은 이어서 ──
  let timer = 0, dirty = false, running = null;
  const say = (t, bad) => { state.textContent = t; state.className = bad ? 'text-danger' : ''; };
  const changed = () => { dirty = true; say('저장 대기 중'); clearTimeout(timer); timer = setTimeout(() => flush().catch(() => {}), 1200); };
  const flush = async () => {
    clearTimeout(timer);
    while (running) await running.catch(() => {});
    if (!dirty) return;
    dirty = false; say('저장 중');
    running = post('save', { rev: cfg.rev, data: collect() }).then(d => {
      cfg.rev = d.rev; say(`${d.at} 저장됨${d.left ? ` · 남은 것 ${d.left}개` : ' · 모두 채웠습니다'}`);
      if ($('apScore')) $('apScore').textContent = d.score === null ? '-' : `${d.score.toFixed(2)}점`;
      const saved = d.body && d.body.goals, rows = box && [...box.children].filter(filled);
      if (saved && !dirty && rows.length === saved.length) rows.forEach((x, i) => { x.dataset.id = saved[i].id; });
    }).catch(e => { dirty = true; say(`저장 안 됨: ${e.message}`, true); throw e; }).finally(() => { running = null; });
    await running;
    if (dirty) await flush();
  };
  const home = () => { dirty = false; location.href = cfg.url.split('/s/')[0]; };

  if (form) {
    if (box) {
      cfg.goals.forEach(add); if (!box.children.length) add({}); sum();
      $('apAdd').addEventListener('click', () => { if (box.children.length >= 10) { alert('성과는 10개까지 적을 수 있습니다'); return; } add({}); box.lastChild.querySelector('input').focus(); });
    }
    form.addEventListener('input', e => { if (box && e.target.dataset.f === 'weight') sum(); changed(); });
    window.addEventListener('beforeunload', e => { if (dirty || running) e.preventDefault(); });
    $('apSubmit').addEventListener('click', async e => {
      const b = e.currentTarget; b.disabled = true; show([]);
      try {
        if (!cfg.rev) dirty = true;
        await flush();
        if (!confirm('제출할까요? 제출한 뒤에는 고칠 수 없습니다.')) return;
        await post('submit', { rev: cfg.rev });
        home();
      } catch (x) { show(x.problems && x.problems.length ? x.problems : [x.message]); } finally { b.disabled = false; }
    });
  }
  document.querySelectorAll('[data-ap]').forEach(b => b.addEventListener('click', async () => {
    const act = b.dataset.ap, reason = $('apReason') ? $('apReason').value.trim() : '';
    if (act !== 'ack' && !reason) { alert('내용을 적어 주세요'); $('apReason').focus(); return; }
    if (b.dataset.ask && !confirm(b.dataset.ask)) return;
    b.disabled = true;
    try { if (form) await flush(); await post(act, { rev: cfg.rev, reason }); if (act === 'return') home(); else location.reload(); } catch (x) { alert(x.message); b.disabled = false; }
  }));
})();
