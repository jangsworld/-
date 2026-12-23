// ── 서류 탐색기 (CPO 탐색기와 같은 모양·같은 손놀림) ──
//  왼쪽 폴더 나무 · 윈도우11식 도구 줄 · 한 번 누르면 고르기, 두 번 누르면 열기(휴대폰은 한 번) · Ctrl/Shift 여러 개 ·
//  Ctrl+C/X/V · F2 · Delete · Esc · Ctrl+A · 그 자리 이름 바꾸기 · 오른쪽 단추 메뉴 · 끌어서 옮기기·올리기·바탕화면으로 내려받기 ·
//  같은 이름 올리기(바꿔 넣기·둘 다 두기·건너뛰기) · 올리는 중 막대 · 여러 개는 압축(zip)으로 내려받기 · 이름 찾기 · 정렬·칸 너비
(() => {
  const wraps = document.querySelectorAll('[data-fxwrap]');
  if (!wraps.length) return;
  const token = () => document.querySelector('meta[name="csrf-token"]')?.content || '';
  const el = (tag, cls, text) => { const x = document.createElement(tag); if (cls) x.className = cls; if (text !== undefined) x.textContent = text; return x; };
  const icon = (name) => el('i', 'bi ' + name);
  const EXT = ['pdf', 'jpg', 'jpeg', 'jfif', 'png', 'tif', 'tiff', 'dwg', 'txt', 'webp', 'hwp', 'hwpx', 'doc', 'docx', 'xls', 'xlsx', 'pptx'];
  const JUNK = /^(\.|~\$)|^(thumbs\.db|desktop\.ini)$/i;
  const KO = (a, b) => a.localeCompare(b, 'ko', { numeric: true, sensitivity: 'base' });
  const mb = (n) => (n >= 1048576 ? (n / 1048576).toFixed(1) + 'MB' : Math.max(1, Math.round(n / 1024)) + 'KB');

  // 복사·잘라내기: 다른 건(다른 사람·차량·계약)으로 가서도 붙여 넣을 수 있게 이 창(탭)에 기억
  const CLIP = 'bms_fx_clip';
  const clipGet = () => { try { return JSON.parse(sessionStorage.getItem(CLIP) || 'null'); } catch (_) { return null; } };
  const clipSet = (c) => { try { if (c) sessionStorage.setItem(CLIP, JSON.stringify(c)); else sessionStorage.removeItem(CLIP); } catch (_) {} document.dispatchEvent(new CustomEvent('bms:fxclip')); };

  // ── 작은 물음 창 ──
  const dialog = (title, parts, okText, opts = {}) => new Promise((done) => {
    const d = el('dialog', 'fx-dlg' + (opts.wide ? ' fx-dlg-w' : '')), f = el('form'); f.method = 'dialog';
    f.append(el('h6', 'mb-2', title), ...parts);
    const row = el('div', 'd-flex gap-2 justify-content-end mt-3'), no = el('button', 'btn btn-sm btn-outline-secondary', '취소'), ok = el('button', 'btn btn-sm ' + (opts.danger ? 'btn-danger' : 'btn-primary'), okText);
    no.type = 'button'; no.addEventListener('click', () => d.close('no'));
    ok.value = 'ok'; row.append(no, ok); f.append(row); d.append(f); document.body.append(d);
    d.addEventListener('click', (e) => { if (e.target === d) d.close('no'); });
    d.addEventListener('close', () => { const v = d.returnValue === 'ok' ? (opts.value ? opts.value() : true) : null; d.remove(); done(v); });
    d.showModal();
    const first = opts.focus || f.querySelector('input:not([type=radio]), select') || ok; first.focus(); if (first.select && opts.selectTo === undefined) first.select();
    if (opts.selectTo !== undefined && first.setSelectionRange) first.setSelectionRange(0, opts.selectTo);
  });
  const ask = (title, field, okText, opts = {}) => dialog(title, [field, ...(opts.hint ? [el('div', 'help mt-1', opts.hint)] : [])], okText, { ...opts, value: () => field.value });

  // 같은 이름이 있을 때: 바꿔 넣기 · 둘 다 두기 · 건너뛰기
  const dupAsk = (names, n, forPaste) => {
    const box = el('div');
    box.append(el('div', 'mb-2', '올리려는 것 중 ' + n + '개가 이 폴더에 이미 있습니다.'));
    const ul = el('ul', 'small mb-2 fx-duplist');
    names.slice(0, 8).forEach((x) => ul.append(el('li', 'text-truncate', x)));
    if (names.length > 8) ul.append(el('li', 'text-muted', '외 ' + (names.length - 8) + '개'));
    box.append(ul);
    const opts = [['replace', '바꿔 넣기', forPaste ? '붙여 넣는 파일로 바꿈 (먼저 있던 파일은 보관함의 \'_삭제함\' 폴더로)' : '지금 업로드한 파일로 바꿈 (먼저 있던 파일은 보관함의 \'_삭제함\' 폴더로)'],
      ['rename', '둘 다 두기', '새 파일 이름 뒤에 (1)을 붙임'], ['skip', '건너뛰기', '같은 이름은 그대로 두고 나머지만']];
    opts.forEach(([v, t, h], i) => {
      const l = el('label', 'fx-opt'), r = el('input', 'form-check-input me-2'); r.type = 'radio'; r.name = 'fxdup'; r.value = v; r.checked = i === 0;
      const tx = el('span'); tx.append(el('b', '', t), el('br'), el('small', 'text-muted', h)); l.append(r, tx); box.append(l);
    });
    return dialog('같은 이름이 있습니다', [box], '계속', { wide: true, value: () => box.querySelector('input:checked').value });
  };

  // 미리보기 창 (사진·PDF)
  const preview = (list, at, closed) => {
    const d = el('dialog', 'fx-view'), bar = el('div', 'fx-view-bar'), name = el('b', 'text-truncate'), body = el('div', 'fx-view-body');
    const btn = (ic, title, fn) => { const b = el('button', 'btn btn-sm btn-outline-light'); b.type = 'button'; b.title = title; b.append(icon(ic)); b.addEventListener('click', fn); return b; };
    const open = el('a', 'btn btn-sm btn-outline-light text-nowrap', '새 창'), down = el('a', 'btn btn-sm btn-outline-light'); open.target = '_blank'; open.rel = 'noopener'; down.title = '내려받기'; down.append(icon('bi-download'));
    const show = (n) => {
      at = (n + list.length) % list.length;
      const it = list[at], url = (it.view === 'tif' ? '/files/view/' : '/files/get/') + it.id;
      name.textContent = it.name + (list.length > 1 ? '  (' + (at + 1) + '/' + list.length + ')' : '');
      open.href = url; down.href = '/files/get/' + it.id + '?dl=1';
      let v;
      if (it.view === 'img') { v = el('img'); v.alt = it.name; v.src = url; } else { v = el('iframe'); v.title = it.name; v.src = url + '#view=FitH'; }
      body.replaceChildren(v);
    };
    const prev = btn('bi-chevron-left', '이전 (←)', () => show(at - 1)), next = btn('bi-chevron-right', '다음 (→)', () => show(at + 1));
    prev.hidden = next.hidden = list.length < 2;
    bar.append(name, el('span', 'ms-auto'), prev, next, open, down, btn('bi-x-lg', '닫기 (Esc)', () => d.close()));
    d.append(bar, body); document.body.append(d);
    d.addEventListener('keydown', (e) => { if (e.key === 'ArrowLeft' && list.length > 1) show(at - 1); if (e.key === 'ArrowRight' && list.length > 1) show(at + 1); });
    d.addEventListener('click', (e) => { if (e.target === d) d.close(); });
    d.addEventListener('close', () => { body.replaceChildren(); d.remove(); if (closed) closed(); });
    d.showModal(); show(at);
  };

  // 올리는 중 막대 (오른쪽 아래)
  const upBar = () => {
    const box = el('div', 'fx-up'), head = el('div', 'd-flex align-items-center mb-1'), stop = el('button', 'btn btn-sm btn-link p-0 ms-auto', '멈추기');
    const line = el('div', 'small text-truncate'), bar = el('div', 'fx-up-b'), fill = el('i'), info = el('div', 'small text-muted');
    stop.type = 'button'; head.append(el('b', '', '올리는 중'), stop); bar.append(fill); box.append(head, line, bar, info); document.body.append(box);
    const t0 = Date.now(); let last = 0;
    const api = {
      stopped: false,
      set(k, n, name, done, total) {
        if (Date.now() - last < 150 && done < total) return; last = Date.now();
        const p = total ? Math.min(100, Math.round(done / total * 100)) : 0, sec = (Date.now() - t0) / 1000;
        line.textContent = k + ' / ' + n + ' · ' + name; fill.style.width = p + '%';
        let eta = ''; if (sec > 3 && done > 0 && done < total) { const left = (total - done) / (done / sec); eta = ' · 남은 시간 약 ' + (left < 60 ? Math.ceil(left) + '초' : Math.ceil(left / 60) + '분'); }
        info.textContent = mb(done) + ' / ' + mb(total) + ' (' + p + '%)' + eta;
      },
      close() { box.remove(); },
    };
    stop.addEventListener('click', () => { api.stopped = true; stop.textContent = '멈추는 중…'; stop.disabled = true; if (api.xhr) api.xhr.abort(); });
    return api;
  };

  // 오른쪽 단추 메뉴·내림 메뉴: [글자, 아이콘, 할 일] 또는 '-' (줄)
  let menu = null;
  const closeMenu = () => { if (menu) { menu.remove(); menu = null; } };
  const menuAt = (items, x, y, under) => {
    closeMenu();
    menu = el('div', 'fx-menu');
    items.forEach((it) => {
      if (it === '-') { menu.append(el('div', 'fx-msep')); return; }
      const [t, ic, fn] = it, b = el('button'); b.type = 'button'; b.append(icon(ic + ' me-2'), t);
      if (!fn) b.disabled = true; else b.addEventListener('click', (e) => { e.stopPropagation(); closeMenu(); fn(); });
      menu.append(b);
    });
    document.body.append(menu);
    if (under) { const r = under.getBoundingClientRect(); x = r.left; y = r.bottom + 2; }
    menu.style.left = Math.max(4, Math.min(x, innerWidth - menu.offsetWidth - 8)) + 'px'; menu.style.top = Math.max(4, Math.min(y, innerHeight - menu.offsetHeight - 8)) + 'px';
  };
  document.addEventListener('click', closeMenu); addEventListener('scroll', closeMenu, true); addEventListener('resize', closeMenu);

  let mine = null, uploading = 0;                           // 마지막으로 누른 탐색기 (키보드는 그 탐색기에만)
  addEventListener('beforeunload', (e) => { if (uploading) { e.preventDefault(); e.returnValue = ''; } });

  wraps.forEach((wrap) => {
    const url = wrap.dataset.url, next = wrap.dataset.next;
    const KEEP = 'bms_fx_cur:' + url;
    let cur = '', mode = 'dir', busy = false, drag = null, timer = 0, tries = 0, opened = 0, anchor = null, pt = 'mouse';
    let sel = new Set(), open = new Set(), sort = null;
    try { cur = sessionStorage.getItem(KEEP) || ''; open = new Set(JSON.parse(sessionStorage.getItem(KEEP + ':open') || '[]')); } catch (_) {}
    try { sort = JSON.parse(localStorage.getItem('bms_fx_sort') || 'null'); } catch (_) {}
    const $ = (q) => wrap.querySelector(q), $$ = (q) => [...wrap.querySelectorAll(q)];
    const fx = () => $('[data-fx]');
    const src = () => fx().dataset.src;
    const keyOf = (x) => (x.dataset.id ? 'f' + x.dataset.id : 'd' + x.dataset.path);
    const pickable = () => $$('.fx-item:not([hidden])').filter((x) => x.querySelector('.fx-sel'));
    const selected = () => pickable().filter((x) => sel.has(keyOf(x)));
    const parentOf = (p) => (p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : '');
    const folders = () => $$('.fx-folder').map((x) => x.dataset.path);

    // ── 도구 줄 단추 켜고 끄기 (꺼진 단추는 왜 꺼졌는지 말풍선으로) ──
    const ib = (k, name, ok, why, key) => {
      const b = $('[data-fx-act=' + k + ']'); if (!b) return;
      b.disabled = !ok; b.title = ok ? name + (key ? ' (' + key + ')' : '') : name + ' — ' + why;
    };
    const paint = () => {
      const s = selected(), clip = clipGet();
      pickable().forEach((x) => { const on = sel.has(keyOf(x)); x.classList.toggle('fx-on', on); x.querySelector('.fx-sel').checked = on; });
      const cutKeys = clip && clip.mode === 'cut' && clip.src === src() ? new Set([...clip.ids.map((i) => 'f' + i), ...clip.dirs.map((d) => 'd' + d)]) : new Set();
      $$('.fx-item').forEach((x) => x.classList.toggle('fx-cut', cutKeys.has(keyOf(x))));
      const same = clip && s.length && s.every((x) => (x.dataset.id ? clip.ids.includes(+x.dataset.id) : clip.dirs.includes(x.dataset.path))) && clip.src === src() && clip.ids.length + clip.dirs.length === s.length;
      ib('cut', clip && clip.mode === 'cut' && same ? '잘라내기 — 켜짐 (한 번 더 누르거나 Esc: 취소)' : '잘라내기', s.length > 0, '먼저 골라 주세요.', 'Ctrl+X');
      ib('copy', clip && clip.mode === 'copy' && same ? '복사 — 켜짐 (한 번 더 누르거나 Esc: 취소)' : '복사', s.length > 0, '먼저 골라 주세요.', 'Ctrl+C');
      $('[data-fx-act=cut]').classList.toggle('fx-on2', !!(clip && clip.mode === 'cut' && same));
      $('[data-fx-act=copy]').classList.toggle('fx-on2', !!(clip && clip.mode === 'copy' && same));
      const n = clip ? clip.ids.length + clip.dirs.length : 0, pasteOk = !!clip && mode === 'dir' && !(clip.mode === 'cut' && clip.src !== src());
      ib('paste', '붙여넣기' + (n ? ' ' + n + '개' : ''), pasteOk, !clip ? '먼저 복사나 잘라내기를 해 주세요.' : (mode !== 'dir' ? '찾은 결과에서는 붙여 넣을 수 없습니다. 폴더로 돌아가 주세요.' : '다른 건으로는 잘라내서 옮길 수 없습니다. [복사]한 뒤 붙여 넣어 주세요.'), 'Ctrl+V');
      const pb = $('[data-fx-act=paste]'), nb = pb.querySelector('.fx-n'); pb.classList.toggle('fx-has', !!clip); nb.hidden = !n; nb.textContent = n;
      $('[data-fx-act=clipx]').hidden = !clip;
      ib('rename', '이름 바꾸기', s.length === 1, s.length ? '하나만 골라 주세요.' : '먼저 골라 주세요.', 'F2');
      ib('trash', '지우기(삭제함으로)', s.length > 0, '먼저 골라 주세요.', 'Delete');
      ib('move', '옮기기', s.length > 0 && mode === 'dir', s.length ? '찾은 결과에서는 옮길 수 없습니다.' : '먼저 골라 주세요.');
      ib('download', '내려받기', s.length > 0, '내려받을 파일·폴더를 먼저 골라 주세요.');
      const db = $('[data-fx-act=download]'); if (s.length) db.title = '파일 하나는 그대로, 여러 개나 폴더는 압축(zip) 파일 하나로 받습니다';
      $('[data-fx-sel]').textContent = s.length ? s.length + '개 고름' : '';
      ib('trashbox', '삭제함 — 지운 서류·이전 판 되살리기', true, '');
    };
    const pickOnly = (x) => { sel = new Set(x ? [keyOf(x)] : []); anchor = x ? keyOf(x) : null; paint(); };

    // ── 폴더 나무 ──
    const tree = () => {
      const box = $('[data-fx-tree]'); if (!box) return;
      const all = folders().sort(KO), kids = {};
      all.forEach((p) => { (kids[parentOf(p)] = kids[parentOf(p)] || []).push(p); });
      const count = (p) => $$('.fx-file').filter((x) => x.dataset.dir === p || x.dataset.dir.startsWith(p + '/')).length;
      box.replaceChildren();
      const row = (p, depth) => {
        const r = el('div', 'fx-n2' + (p === cur && mode === 'dir' ? ' on' : '')); r.dataset.fxGo = p; r.style.paddingLeft = (4 + depth * 16) + 'px'; r.title = p ? p.split('/').join(' › ') : fx().dataset.root;
        const has = (kids[p] || []).length, isOpen = !p || open.has(p) || (cur + '/').startsWith(p + '/');
        const ar = el('button', 'fx-ar'); ar.type = 'button'; ar.tabIndex = -1; ar.append(icon(has ? (isOpen ? 'bi-chevron-down' : 'bi-chevron-right') : 'bi-dot')); ar.setAttribute('aria-label', isOpen ? '접기' : '펼치기');
        if (has && p) ar.dataset.fxTog = p; else ar.disabled = !has;
        r.append(ar, icon(p === cur ? 'bi-folder2-open fx-fold' : 'bi-folder-fill fx-fold'), el('span', 'fx-tn', p ? p.slice(p.lastIndexOf('/') + 1) : fx().dataset.root));
        if (!p) r.querySelector('.fx-tn').classList.add('fw-semibold');
        const n = p ? count(p) : $$('.fx-file').length; if (n) r.append(el('small', 'text-muted ms-1', String(n)));
        box.append(r);
        if (isOpen) (kids[p] || []).forEach((c) => row(c, depth + 1));
      };
      row('', 0);
    };

    // ── 폴더 보기 ──
    const crumb = () => {
      const path = $('[data-fx-path]'), head = path.querySelector('span.text-muted'), parts = cur ? cur.split('/') : [];
      path.replaceChildren(icon('bi-folder2-open text-warning'), ' ', head, ' ');
      if (mode === 'search') {
        const back = el('a', '', '← 폴더로 돌아가기'); back.href = '#'; back.dataset.fxBack = '1'; path.append(back, ' › ', el('b', '', '🔍 찾은 결과')); return;
      }
      [['', fx().dataset.root], ...parts.map((p, i) => [parts.slice(0, i + 1).join('/'), p])].forEach(([to, label], i, all) => {
        if (i) path.append(' › ');
        const a = el('a'); a.href = '#'; a.dataset.fxGo = to; a.append(i === all.length - 1 ? el('b', '', label) : label); path.append(a);
      });
    };
    const status = () => {
      const v = $$('.fx-item:not([hidden])'), f = v.filter((x) => x.classList.contains('fx-folder')).length;
      $('[data-fx-empty]').textContent = mode === 'search' ? '찾는 이름의 파일·폴더가 없습니다.' : '이 폴더는 비어 있습니다 · 파일을 여기로 끌어다 놓으면 올라갑니다';
      $('[data-fx-empty]').hidden = v.length > 0;
      $('[data-fx-status]').textContent = (mode === 'search' ? '찾은 것 ' : '') + '폴더 ' + f + '개 · 파일 ' + (v.length - f) + '개';
    };
    const clearWhere = () => $$('.fx-where').forEach((x) => x.remove());
    const show = (dir) => {
      if (dir && !folders().includes(dir)) dir = '';
      cur = dir; mode = 'dir'; clearWhere();
      try { sessionStorage.setItem(KEEP, cur); } catch (_) {}
      const q = $('[data-fx-q]'); if (q) q.value = '';
      $$('.fx-folder').forEach((x) => { x.hidden = x.dataset.parent !== cur; });
      $$('.fx-file').forEach((x) => { x.hidden = x.dataset.dir !== cur; });
      $('[data-fx-up]').disabled = !cur;
      sel = new Set(); anchor = null;
      crumb(); tree(); status(); paint();
    };
    const search = (q) => {
      q = q.trim().toLowerCase();
      if (q.length < 2) { toast('찾을 말을 두 글자 이상 적어 주세요.'); return; }
      mode = 'search'; clearWhere(); sel = new Set();
      let n = 0;
      $$('.fx-item').forEach((x) => {
        const hit = x.dataset.name.toLowerCase().includes(q) && n < 200; x.hidden = !hit;
        if (hit) { n++; const where = x.dataset.id || x.classList.contains('fx-isnew') ? x.dataset.dir : x.dataset.parent; x.querySelector('.fx-name').append(el('small', 'fx-where', '› ' + (where ? where.split('/').join(' › ') : fx().dataset.root))); }
      });
      if (n >= 200) toast('결과가 많아 200개까지만 보입니다. 더 자세한 말로 찾아 주세요.');
      $('[data-fx-up]').disabled = false;
      crumb(); tree(); status(); paint();
    };

    // ── 보기 방식·정렬·칸 너비 ──
    const view = (m, keep) => {
      const body = $('[data-fx-body]');
      body.classList.toggle('fx-icons', m !== 'list'); body.classList.toggle('fx-list', m === 'list');
      $('.fx-head').classList.toggle('fx-on', m === 'list');
      $$('[data-fx-view]').forEach((b) => b.classList.toggle('active', b.dataset.fxView === m));
      if (keep) { try { localStorage.setItem('bms_fx_view', m); } catch (_) {} }
    };
    const SK = { name: (x) => x.dataset.name, date: (x) => x.dataset.date || '', kind: (x) => x.dataset.kind || '', size: (x) => +(x.dataset.size || 0), by: (x) => (x.querySelector('[data-fx-by]')?.textContent || '').trim() };
    const applySort = () => {
      const body = $('[data-fx-body]'), empty = $('[data-fx-empty]'), items = $$('.fx-item');
      const base = (a, b) => (a.classList.contains('fx-folder') === b.classList.contains('fx-folder') ? KO(a.dataset.name, b.dataset.name) : (a.classList.contains('fx-folder') ? -1 : 1));
      items.sort((a, b) => {
        const fa = a.classList.contains('fx-folder'), fb = b.classList.contains('fx-folder');
        if (fa !== fb) return fa ? -1 : 1;                    // 폴더는 언제나 앞
        if (!sort) return base(a, b);
        const va = SK[sort.c](a), vb = SK[sort.c](b), r = typeof va === 'number' ? va - vb : KO(String(va), String(vb));
        return (sort.d === 'd' ? -r : r) || base(a, b);
      });
      body.append(...items, empty);
      $$('[data-fx-sort]').forEach((h) => { h.dataset.s = sort && sort.c === h.dataset.fxSort ? sort.d : ''; });
    };
    const cols = () => {
      let w = {}; try { w = JSON.parse(localStorage.getItem('bms_fx_cols') || '{}'); } catch (_) {}
      ['1', '2', '3', '4', '5'].forEach((k) => { if (w[k]) fx().style.setProperty('--fxc' + k, w[k] + 'px'); else fx().style.removeProperty('--fxc' + k); });
    };
    const heads = () => {
      $$('[data-fx-sort]').forEach((h, i) => {
        h.title = '누르면 정렬 · 오른쪽 경계를 끌면 칸 너비 조절';
        const rz = el('i', 'fx-rz'); rz.title = '끌어서 칸 너비 조절 (두 번 누르면 처음 너비)'; h.append(rz);
        rz.addEventListener('click', (e) => e.stopPropagation());
        rz.addEventListener('dblclick', (e) => { e.stopPropagation(); try { localStorage.removeItem('bms_fx_cols'); } catch (_) {} cols(); });
        rz.addEventListener('pointerdown', (e) => {
          e.preventDefault(); e.stopPropagation(); const x0 = e.clientX, w0 = h.getBoundingClientRect().width; rz.setPointerCapture(e.pointerId);
          const mv = (ev) => { const w = Math.max(48, Math.min(900, w0 + ev.clientX - x0)); fx().style.setProperty('--fxc' + (i + 1), w + 'px'); };
          const up = () => { rz.removeEventListener('pointermove', mv); rz.removeEventListener('pointerup', up);
            let w = {}; try { w = JSON.parse(localStorage.getItem('bms_fx_cols') || '{}'); } catch (_) {} w[i + 1] = Math.round(h.getBoundingClientRect().width); try { localStorage.setItem('bms_fx_cols', JSON.stringify(w)); } catch (_) {} };
          rz.addEventListener('pointermove', mv); rz.addEventListener('pointerup', up);
        });
      });
    };

    const init = () => {
      let m = 'icons'; try { m = localStorage.getItem('bms_fx_view') || 'icons'; } catch (_) {}
      view(m === 'list' ? 'list' : 'icons');
      if (innerWidth <= 700) { const tw = $('.fx-tw'); if (tw) tw.open = false; }
      heads(); cols(); applySort();
      clearTimeout(timer);                                  // NAS 에서 들어오거나 고쳐진 파일이 반영될 때까지 스스로 새로 고침 (최대 3분)
      if (fx().dataset.wait !== '0') { if (tries < 30) timer = setTimeout(poll, 6000); } else tries = 0;
      $$('[data-fx-thumb]').forEach((im) => im.addEventListener('error', () => { im.hidden = true; im.nextElementSibling.hidden = false; }));
      show(cur);
    };
    const poll = () => {                                    // 쓰는 중(고르기·끌기·창 열림)에는 방해하지 않고 다음에
      if (document.hidden || busy || drag || menu || sel.size || mode !== 'dir' || wrap.querySelector('.fx-ren') || document.querySelector('dialog[open]')) { timer = setTimeout(poll, 6000); return; }
      tries++;
      refresh('', true);
    };
    const refresh = async (msg, quiet, pick) => {
      const r = await fetch(url + '/panel' + (next ? '?next=' + encodeURIComponent(next) : ''), { headers: { 'X-FX': '1' } });
      if (!r.ok || r.redirected) { if (!quiet) toast('화면을 새로 고치지 못했습니다. 다시 로그인해 주세요'); return; }
      const note = $('[data-fx-note]').value;
      wrap.innerHTML = await r.text();
      $('[data-fx-note]').value = note;
      init();
      if (pick) { const x = pickable().find((y) => y.dataset.name === pick.name && (y.dataset.dir ?? y.dataset.parent) === pick.dir); if (x) { pickOnly(x); x.scrollIntoView({ block: 'nearest' }); } }
      document.querySelectorAll('a[href$="#files"] > .badge').forEach((b) => {      // 화면 위 '서류 N' 단추의 숫자도 맞춤
        const isNew = b.classList.contains('text-bg-warning'), n = fx().dataset[isNew ? 'new' : 'total'];
        b.textContent = isNew ? '새 파일 ' + n : n; if (isNew) b.hidden = n === '0';
      });
      if (msg) toast(msg);
    };
    const call = async (body) => {                          // 하나 하고 결과 글자를 돌려줌 (실패면 예외)
      const r = await postJSON(url + '/op', body);
      if (!r.ok) throw new Error(r.msg);
      return r.msg;
    };
    const run = async (bodies, pick) => {
      if (busy) return;
      busy = true; $('[data-fx-busy]').textContent = '처리하는 중…';
      const msgs = [];
      try { for (const b of [].concat(bodies)) { try { msgs.push(await call(b)); } catch (ex) { msgs.push(ex.message && !ex.message.startsWith('{') && !ex.message.startsWith('<') ? ex.message : '처리하지 못했습니다. 새로 고침 뒤 다시 해 주세요'); } } } finally { busy = false; }
      await refresh(msgs.join(' · '), false, pick);
    };

    // ── 올리기 ──
    const upload = async (list) => {            // [{file, dir}]
      list = list.filter((x) => !JUNK.test(x.file.name));
      if (!list.length) return;
      if (busy || uploading) { toast('앞의 올리기가 끝난 뒤에 올려 주세요.'); return; }
      const errs = [], max = Number(wrap.dataset.max) * 1048576;
      list = list.filter(({ file }) => {
        const ext = file.name.includes('.') ? file.name.split('.').pop().toLowerCase() : '';
        if (!EXT.includes(ext)) { errs.push(file.name + ': 올릴 수 없는 종류'); return false; }
        if (file.size > max) { errs.push(file.name + ': ' + wrap.dataset.max + 'MB 넘음'); return false; }
        return true;
      });
      if (list.length > 1000) { toast('한 번에 파일 1,000개까지 올릴 수 있습니다. 나눠서 올려 주세요.'); return; }
      // 같은 이름: 그 폴더에 이미 있는 서류
      const have = {}; $$('.fx-file[data-id]').forEach((x) => { (have[x.dataset.dir] = have[x.dataset.dir] || {})[x.dataset.name.toLowerCase()] = x.dataset.id; });
      const dups = list.filter((x) => have[x.dir] && have[x.dir][x.file.name.toLowerCase()]);
      let how = 'rename';
      if (dups.length) { how = await dupAsk(dups.map((x) => (x.dir && x.dir !== cur ? x.dir.slice(cur ? cur.length + 1 : 0) + '/' : '') + x.file.name), dups.length, false); if (!how) return; }
      const jobs = [];
      let skipped = 0;
      for (const x of list) {
        const old = have[x.dir] && have[x.dir][x.file.name.toLowerCase()];
        if (old && how === 'skip') { skipped++; continue; }
        let name = x.file.name;
        if (old && how === 'rename') {
          const dot = name.lastIndexOf('.'), stem = dot > 0 ? name.slice(0, dot) : name, ext = dot > 0 ? name.slice(dot) : '';
          for (let k = 1; k < 500; k++) { name = stem + ' (' + k + ')' + ext; if (!have[x.dir][name.toLowerCase()]) break; }
          have[x.dir][name.toLowerCase()] = 'new';
        }
        jobs.push({ ...x, name, replace: old && how === 'replace' ? old : null });
      }
      if (!jobs.length) { if (skipped) toast(skipped + '개 건너뜀'); return; }
      busy = true; uploading++;
      const bar = upBar(), total = jobs.reduce((s, j) => s + j.file.size, 0), note = $('[data-fx-note]').value;
      let done = 0, ok = 0, replaced = 0, stopped = false;
      for (let i = 0; i < jobs.length; i++) {
        if (bar.stopped) { stopped = true; break; }
        const j = jobs[i];
        bar.set(i + 1, jobs.length, (j.dir ? j.dir + '/' : '') + j.name, done, total);
        const fd = new FormData(); fd.append('dir', j.dir); fd.append('note', note); fd.append('files', j.file, j.name);
        try {
          const res = await new Promise((resolve, reject) => {
            const xhr = new XMLHttpRequest(); bar.xhr = xhr;
            xhr.open('POST', url + '/upload'); xhr.setRequestHeader('X-FX', '1'); xhr.setRequestHeader('X-CSRF-Token', token());
            xhr.upload.onprogress = (e) => bar.set(i + 1, jobs.length, (j.dir ? j.dir + '/' : '') + j.name, done + e.loaded, total);
            xhr.onload = () => { if (xhr.status !== 200 || xhr.responseURL.indexOf('/upload') < 0) reject(new Error('')); else { try { resolve(JSON.parse(xhr.responseText)); } catch (_) { reject(new Error('')); } } };
            xhr.onerror = () => reject(new Error('')); xhr.onabort = () => reject(new Error('abort'));
            xhr.send(fd);
          });
          if (res.ok) {
            ok++;
            if (j.replace) { try { await call({ op: 'trash', ids: [j.replace], why: 'replaced' }); replaced++; } catch (_) { errs.push(j.name + ': 먼저 있던 파일을 지우지 못해 둘 다 남았습니다'); } }
          } else errs.push(res.msg.replace(/^ ?·? ?저장하지 못한 파일 — /, ''));
        } catch (ex) { if (ex.message === 'abort') { stopped = true; break; } errs.push(j.name + ': 올리지 못함 (연결이 끊겼거나 다시 로그인해야 합니다)'); }
        done += j.file.size;
      }
      bar.close(); busy = false; uploading--;
      $('[data-fx-note]').value = '';
      const parts = [ok ? ok + '개 올렸습니다' : '', replaced ? replaced + '개 바꿔 넣음' : '', skipped ? skipped + '개 건너뜀' : '', errs.length ? errs.length + '개 못 올림' : '', stopped ? '멈춤' : ''].filter(Boolean);
      await refresh(parts.join(' · '));
      if (errs.length) alert('올리지 못한 파일이 있습니다.\n\n' + errs.slice(0, 15).join('\n') + (errs.length > 15 ? '\n… 외 ' + (errs.length - 15) + '개' : ''));
    };
    // 탐색기에서 끌어온 것: 폴더면 안의 파일까지
    const walk = async (entry, dir, out) => {
      if (out.length >= 1000) return;
      if (entry.isFile) { out.push({ file: await new Promise((a, b) => entry.file(a, b)), dir }); return; }
      if (JUNK.test(entry.name)) return;
      const rd = entry.createReader(), here = (dir ? dir + '/' : '') + entry.name;
      for (;;) { const some = await new Promise((a, b) => rd.readEntries(a, b)); if (!some.length) break; for (const x of some) await walk(x, here, out); }
    };
    const dropped = async (dt, dir) => {
      const entries = [...dt.items].map((x) => x.webkitGetAsEntry && x.webkitGetAsEntry()).filter(Boolean), plain = [...dt.files], out = [];
      if (!entries.length) return upload(plain.map((file) => ({ file, dir })));
      $('[data-fx-busy]').textContent = '폴더 안 파일을 세는 중…';
      try { for (const x of entries) await walk(x, dir, out); } catch (_) { $('[data-fx-busy]').textContent = ''; return toast('끌어온 파일을 읽지 못했습니다'); }
      $('[data-fx-busy]').textContent = '';
      return upload(out);
    };

    // ── 동작 ──
    const dirsOf = (s) => s.filter((x) => !x.dataset.id).map((x) => x.dataset.path);
    const idsOf = (s) => s.filter((x) => x.dataset.id).map((x) => +x.dataset.id);
    const zipUrl = (s) => url + '/zip?ids=' + idsOf(s).join(',') + (dirsOf(s).length ? '&dirs=' + encodeURIComponent(JSON.stringify(dirsOf(s))) : '');
    const DOCS = [['hwpx', '한글 문서', 'bi-file-earmark-text'], ['docx', '워드 문서', 'bi-file-earmark-word'], ['xlsx', '엑셀 통합 문서', 'bi-file-earmark-excel'], ['pptx', '파워포인트 프레젠테이션', 'bi-file-earmark-ppt']];
    const NEWMENU = () => [['새 폴더', 'bi-folder-plus', act.mkdir], '-', ...DOCS.map(([k, t, ic]) => [t, ic, () => act.newDoc(k, t)])];
    const act = {
      newDoc: async (kind, label) => {
        if (mode !== 'dir') { toast('찾은 결과에서는 만들 수 없습니다. 폴더로 돌아가 주세요.'); return; }
        const i = el('input', 'form-control form-control-sm'); i.maxLength = 50; i.value = '새 ' + label;
        const v = await ask('새 ' + label + ' (.' + kind + ')', i, '만들기', { hint: '빈 문서를 이 폴더에 만듭니다. 두 번 눌러 내려받아 쓰신 뒤, 같은 이름으로 다시 올리고 [바꿔 넣기]를 고르면 됩니다.' });
        if (v && v.trim()) run({ op: 'new_doc', dir: cur, kind, name: v }, { name: v.trim().replace(/\s+/g, ' ').replace(/\.(hwpx|docx|xlsx|pptx)$/i, '') + '.' + kind, dir: cur });
      },
      unzip: (s) => { const x = s[0]; if (x && x.dataset.id) run({ op: 'unzip', ids: [x.dataset.id] }); },
      trashbox: async (_s, only) => {
        let j;
        try { const r = await fetch(url + '/trash', { headers: { 'X-FX': '1' } }); j = r.ok && !r.redirected ? await r.json() : null; } catch (_) { j = null; }
        if (!j || !j.ok) { toast('삭제함을 열지 못했습니다. 다시 로그인해 주세요'); return; }
        let items = j.items;
        if (only) items = items.filter((it) => it.orig_name.toLowerCase() === only.name.toLowerCase() && (it.subdir || '') === (only.dir || ''));
        const box = el('div');
        if (!items.length) { box.append(el('div', 'text-muted', only ? '이 파일의 이전 판이 없습니다. (같은 이름으로 [바꿔 넣기]를 하면 먼저 있던 파일이 여기에 남습니다)' : '최근 ' + j.days + '일 동안 지운 서류가 없습니다.')); await dialog(only ? '이전 판 — ' + only.name : '삭제함', [box], '닫기'); return; }
        box.append(el('div', 'small text-muted mb-2', only ? '[바꿔 넣기]·지우기 전에 있던 판입니다. 되살리면 지금 파일 옆에 "(되살림)"을 붙여 함께 둡니다.' : '최근 ' + j.days + '일 동안 이 건에서 지운 서류입니다. 고른 것을 원래 폴더로 되돌립니다 (같은 이름이 있으면 "(되살림)"을 붙임).'));
        const all = el('label', 'fx-opt py-1'), ca = el('input', 'form-check-input me-2'); ca.type = 'checkbox'; all.append(ca, el('b', 'small', '모두 고르기'));
        const list = el('div', 'fx-trash'); box.append(all, list);
        items.forEach((it) => {
          const l = el('label', 'fx-opt py-1'), c = el('input', 'form-check-input me-2'); c.type = 'checkbox'; c.value = it.id;
          const tx = el('span', 'text-truncate');
          tx.append(el('span', '', it.orig_name), el('br'), el('small', 'text-muted', (it.subdir ? it.subdir.split('/').join(' › ') + ' · ' : '') + it.deleted_at.slice(0, 16) + ' · ' + (it.deleted_by || '') + ' · ' + mb(it.size) + (it.trash_why ? ' · ' + (it.trash_why === '바꿔 넣기' ? '이전 판 (바꿔 넣기)' : it.trash_why + ' 지움') : '')));
          l.append(c, tx); list.append(l);
        });
        ca.addEventListener('change', () => list.querySelectorAll('input').forEach((c) => { c.checked = ca.checked; }));
        const ids = await dialog(only ? '이전 판 — ' + only.name : '삭제함 (' + items.length + '개)', [box], '되살리기', { wide: true, focus: ca, value: () => [...list.querySelectorAll('input:checked')].map((c) => +c.value) });
        if (ids === null) return;
        if (!ids.length) { toast('되살릴 것을 골라 주세요.'); return; }
        run({ op: 'restore', ids });
      },
      mkdir: async () => {
        const i = el('input', 'form-control form-control-sm'); i.maxLength = 60; i.value = '새 폴더';
        const v = await ask('새 폴더 이름', i, '만들기');
        if (v && v.trim()) run({ op: 'mkdir', dir: cur, name: v }, { name: v.trim().replace(/\s+/g, ' '), dir: cur });
      },
      rename: (s) => {
        const x = s[0], t = x && x.querySelector('.fx-t'); if (!t) return;
        if (x.hidden) return renDlg(x);
        const isFile = !!x.dataset.id, old = x.dataset.name, inp = el('input', 'fx-ren'); inp.maxLength = 120; inp.value = old;
        x.draggable = false; t.hidden = true; t.after(inp); inp.focus();
        const dot = old.lastIndexOf('.'); inp.setSelectionRange(0, isFile && dot > 0 ? dot : old.length);
        let fin = false;
        const end = (save) => {
          if (fin) return; fin = true;
          const v = inp.value.trim(); inp.remove(); t.hidden = false; x.draggable = true;
          if (!save || !v || v === old) return;
          run(isFile ? { op: 'rename', ids: [x.dataset.id], name: v } : { op: 'rename_dir', dir: x.dataset.path, name: v });
        };
        inp.addEventListener('keydown', (e) => { e.stopPropagation(); if (e.key === 'Enter') { e.preventDefault(); end(true); } if (e.key === 'Escape') { e.preventDefault(); end(false); } });
        inp.addEventListener('blur', () => end(true));
        ['click', 'dblclick', 'mousedown'].forEach((n) => inp.addEventListener(n, (e) => e.stopPropagation()));
      },
      move: async (s) => {
        const dirs = dirsOf(s), sel2 = el('select', 'form-select form-select-sm'); sel2.size = 9;
        const bad = (p) => dirs.some((d) => p === d || p.startsWith(d + '/'));
        [['', fx().dataset.root + ' (맨 위)'], ...folders().sort(KO).map((p) => [p, p.split('/').join(' › ')])].filter(([p]) => p !== cur && !bad(p)).forEach(([p, t]) => { const o = el('option', '', t); o.value = p; sel2.append(o); });
        if (!sel2.options.length) { toast('옮길 폴더가 없습니다. 먼저 [새로 만들기 › 새 폴더]를 만드세요'); return; }
        sel2.selectedIndex = 0;
        const v = await ask('옮기기 — ' + (s.length === 1 ? s[0].dataset.name : s.length + '개'), sel2, '옮기기', { hint: '옮길 폴더를 고르세요.' });
        if (v !== null) moveTo(s, v);
      },
      trash: async (s) => {
        const dirs = s.filter((x) => !x.dataset.id), x = s[0];
        const q = s.length === 1 ? (dirs.length ? "'" + x.dataset.name + "' 폴더를 안에 든 것까지 모두 지울까요? (파일 " + x.dataset.count + '개)' : "'" + x.dataset.name + "' 을(를) 지울까요?") : s.length + '개를 지울까요?' + (dirs.length ? ' (폴더 ' + dirs.length + '개는 안에 든 것까지)' : '');
        const ok = await dialog('지우기', [el('div', '', q), el('div', 'help mt-1', "없애지 않고 보관함의 '_삭제함' 폴더로 옮깁니다. 도구 줄의 [삭제함]에서 60일 안에 되살릴 수 있습니다.")], '삭제함으로', { danger: true });
        if (!ok) return;
        const ids = idsOf(s), list = [];
        if (ids.length) list.push({ op: 'trash', ids });
        dirsOf(s).forEach((d) => list.push({ op: 'trash_dir', dir: d }));
        clipDrop(s); run(list);
      },
      copy: (s) => clipTake('copy', s),
      cut: (s) => clipTake('cut', s),
      paste: (_s, into) => paste(into === undefined ? cur : into),
      clipx: () => { clipSet(null); toast('복사·잘라내기를 취소했습니다.'); },
      download: (s) => {
        if (!s.length) return;
        if (s.length === 1 && s[0].dataset.id) { location.href = '/files/get/' + s[0].dataset.id + '?dl=1'; return; }
        const u = zipUrl(s); if (u.length > 7000) { toast('한 번에 고른 것이 너무 많습니다. 폴더째 고르거나 나눠서 받아 주세요.'); return; }
        const n = idsOf(s).length + dirsOf(s).reduce((a, d) => a + (+(pickable().find((y) => y.dataset.path === d)?.dataset.count || 0)), 0);
        toast('압축해서 내려받습니다 — 파일 ' + n + '개 (크면 시간이 걸립니다)'); location.href = u;
      },
    };
    const renDlg = async (x) => {
      const i = el('input', 'form-control form-control-sm'); i.maxLength = 120; i.value = x.dataset.name; const dot = x.dataset.name.lastIndexOf('.');
      const v = await ask(x.dataset.id ? '파일 이름 바꾸기' : '폴더 이름 바꾸기', i, '바꾸기', { hint: x.dataset.id ? '파일 종류(확장자)는 그대로 둡니다.' : '', selectTo: x.dataset.id && dot > 0 ? dot : x.dataset.name.length });
      if (v && v.trim()) run(x.dataset.id ? { op: 'rename', ids: [x.dataset.id], name: v } : { op: 'rename_dir', dir: x.dataset.path, name: v });
    };
    const moveTo = (s, dir) => {
      const ids = idsOf(s).filter((i) => pickable().find((y) => y.dataset.id === String(i))?.dataset.dir !== dir), list = [];
      if (ids.length) list.push({ op: 'move', ids, dir });
      dirsOf(s).forEach((d) => { if (d === dir || dir.startsWith(d + '/')) { toast('폴더를 자기 안으로는 옮길 수 없습니다.'); return; } if (parentOf(d) !== dir) list.push({ op: 'move_dir', path: d, dir }); });
      if (list.length) { clipDrop(s); run(list); }
    };
    const clipDrop = (s) => { const c = clipGet(); if (c && c.src === src() && s.some((x) => (x.dataset.id ? c.ids.includes(+x.dataset.id) : c.dirs.includes(x.dataset.path)))) clipSet(null); };
    const clipTake = (m, s) => {
      if (!s.length) { if (clipGet()) act.clipx(); return; }
      const c = clipGet(), ids = idsOf(s), dirs = dirsOf(s);
      if (c && c.mode === m && c.src === src() && c.ids.length === ids.length && c.dirs.length === dirs.length && ids.every((i) => c.ids.includes(i)) && dirs.every((d) => c.dirs.includes(d))) { act.clipx(); return; }
      clipSet({ mode: m, src: src(), ids, dirs, from: cur });
      toast(s.length + '개를 ' + (m === 'copy' ? '복사했습니다. 붙여 넣을 폴더(다른 건의 서류함도 됨)에서 [붙여넣기]나 Ctrl+V를 누르세요. 취소는 Esc' : '잘라냈습니다. 옮길 폴더에서 [붙여넣기]나 Ctrl+V를 누르세요 (같은 건 안에서만). 취소는 Esc'));
    };
    const paste = async (dir) => {
      const c = clipGet(); if (!c) return;
      if (c.mode === 'cut') {
        if (c.src !== src()) { toast('다른 건으로는 잘라내서 옮길 수 없습니다. [복사]한 뒤 붙여 넣어 주세요.'); return; }
        if (c.dirs.some((d) => dir === d || dir.startsWith(d + '/'))) { toast('폴더를 자기 안으로는 옮길 수 없습니다.'); return; }
        const list = [];
        const ids = c.ids.filter((i) => { const y = $$('.fx-file').find((z) => z.dataset.id === String(i)); return y && y.dataset.dir !== dir; });
        if (ids.length) list.push({ op: 'move', ids, dir });
        c.dirs.forEach((d) => { if (parentOf(d) !== dir) list.push({ op: 'move_dir', path: d, dir }); });
        clipSet(null);
        if (list.length) run(list); else toast('이미 이 폴더에 있습니다.');
        return;
      }
      if (c.src === src() && c.dirs.some((d) => dir === d || dir.startsWith(d + '/'))) { toast('폴더를 자기 안으로는 복사할 수 없습니다.'); return; }
      run({ op: 'copy', src: c.src, ids: c.ids, dirs: c.dirs, dir });
    };
    const openFile = (x) => {
      if (Date.now() - opened < 900) return;                // 두 번 눌러도 한 번만
      opened = Date.now();
      if (!x.dataset.view) { location.href = '/files/get/' + x.dataset.id + '?dl=1'; return; }
      const all = $$('.fx-file:not([hidden])[data-view]');
      preview(all.map((y) => ({ id: y.dataset.id, name: y.dataset.name, view: y.dataset.view })), all.indexOf(x), all.some((y) => y.dataset.changed) ? () => refresh('', true) : null);
    };
    const openItem = (x) => { if (!x) return; if (x.classList.contains('fx-folder')) show(x.dataset.path); else if (x.dataset.id) openFile(x); };

    // ── 누르기 ──
    wrap.addEventListener('pointerdown', (e) => { pt = e.pointerType || 'mouse'; mine = wrap; });
    wrap.addEventListener('mousedown', (e) => { if (e.shiftKey && e.target.closest('.fx-item')) e.preventDefault(); });
    wrap.addEventListener('click', (e) => {
      const t = e.target;
      if (t.closest('.fx-ren, .fx-new, .fx-rz')) return;
      const mb2 = t.closest('[data-fx-menu]');
      if (mb2) { e.stopPropagation(); if (menu && menu.dataset.for === mb2.dataset.fxMenu) { closeMenu(); return; } toolMenu(mb2); return; }
      closeMenu();
      const back = t.closest('[data-fx-back]'); if (back) { e.preventDefault(); show(cur); return; }
      const tog = t.closest('[data-fx-tog]'); if (tog) { e.stopPropagation(); const p = tog.dataset.fxTog; if (open.has(p) || (cur + '/').startsWith(p + '/')) { open.delete(p); if ((cur + '/').startsWith(p + '/') && cur !== p) show(p); } else open.add(p); try { sessionStorage.setItem(KEEP + ':open', JSON.stringify([...open])); } catch (_) {} tree(); return; }
      const go = t.closest('[data-fx-go]'); if (go) { e.preventDefault(); show(go.dataset.fxGo); return; }
      if (t.closest('[data-fx-up]')) { show(mode === 'search' ? cur : parentOf(cur)); return; }
      if (t.closest('[data-fx-refresh]')) { refresh('새로 고쳤습니다'); return; }
      const v = t.closest('[data-fx-view]'); if (v) { view(v.dataset.fxView, true); return; }
      const h = t.closest('[data-fx-sort]'); if (h) { const c = h.dataset.fxSort; sort = !sort || sort.c !== c ? { c, d: 'a' } : (sort.d === 'a' ? { c, d: 'd' } : null); try { localStorage.setItem('bms_fx_sort', JSON.stringify(sort)); } catch (_) {} applySort(); return; }
      const a = t.closest('[data-fx-act]'); if (a) { act[a.dataset.fxAct](selected()); return; }
      if (t.closest('.fx-act a')) return;                   // 줄 끝 내려받기 단추
      const x = t.closest('.fx-item');
      if (!x) { if (t.closest('[data-fx-body]')) pickOnly(null); return; }
      if (!x.querySelector('.fx-sel')) return;              // 대장에 없는 새 파일(체크 상자로 고름)
      if (pt === 'touch' && !t.closest('.fx-sel')) { openItem(x); return; }      // 휴대폰·태블릿: 한 번 누르면 열기
      const k = keyOf(x);
      if (t.closest('.fx-sel')) { e.preventDefault(); if (sel.has(k)) sel.delete(k); else sel.add(k); anchor = k; paint(); return; }
      if (e.shiftKey && anchor) {
        const list = pickable(), i0 = list.findIndex((y) => keyOf(y) === anchor), i1 = list.indexOf(x);
        if (i0 >= 0) { if (!(e.ctrlKey || e.metaKey)) sel = new Set(); list.slice(Math.min(i0, i1), Math.max(i0, i1) + 1).forEach((y) => sel.add(keyOf(y))); paint(); return; }
      }
      if (e.ctrlKey || e.metaKey) { if (sel.has(k)) sel.delete(k); else sel.add(k); anchor = k; paint(); return; }
      pickOnly(x);
    });
    wrap.addEventListener('dblclick', (e) => {
      if (e.target.closest('.fx-ren, .fx-sel, .fx-act, .fx-rz')) return;
      const x = e.target.closest('.fx-item'); if (x && x.querySelector('.fx-sel')) { e.preventDefault(); openItem(x); }
    });
    wrap.addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target.classList.contains('fx-folder')) show(e.target.dataset.path); });
    wrap.addEventListener('keydown', (e) => {
      const q = e.target.closest('[data-fx-q]'); if (!q) return;
      if (e.key === 'Enter') { e.preventDefault(); if (q.value.trim()) search(q.value); else show(cur); }
      if (e.key === 'Escape' && mode === 'search') { e.preventDefault(); show(cur); }
    });
    wrap.addEventListener('search', (e) => { if (e.target.closest('[data-fx-q]') && !e.target.value && mode === 'search') show(cur); }, true);
    wrap.addEventListener('change', (e) => {
      if (e.target.closest('[data-fx-pick]')) { const l = [...e.target.files].map((file) => ({ file, dir: cur })); e.target.value = ''; upload(l); }
      if (e.target.closest('[data-fx-pickdir]')) {
        const l = [...e.target.files].map((file) => { const rel = (file.webkitRelativePath || file.name).split('/').slice(0, -1).join('/'); return { file, dir: [cur, rel].filter(Boolean).join('/') }; });
        e.target.value = ''; upload(l);
      }
    });
    const toolMenu = (b) => {
      const k = b.dataset.fxMenu;
      if (k === 'new') menuAt(NEWMENU(), 0, 0, b);
      if (k === 'up') menuAt([['파일 올리기', 'bi-file-earmark-arrow-up', () => $('[data-fx-pick]').click()], ['폴더 올리기', 'bi-folder-symlink', () => $('[data-fx-pickdir]').click()]], 0, 0, b);
      if (menu) menu.dataset.for = k;
    };

    // ── 키보드 (이 탐색기를 마지막으로 눌렀을 때만, 글 쓰는 칸·창이 열렸을 때는 빼고) ──
    document.addEventListener('keydown', (e) => {
      if (mine !== wrap || !document.contains(wrap) || e.altKey || document.querySelector('dialog[open]')) return;
      if (e.target.closest && e.target.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"]')) return;
      const k = e.key, c = e.ctrlKey || e.metaKey, s = selected();
      let done = true;
      if (k === 'Escape') { if (menu) closeMenu(); else if (clipGet()) act.clipx(); else if (sel.size) pickOnly(null); else done = false; }
      else if (mode === 'search' && !['Enter', 'a', 'A', 'c', 'C', 'Delete', 'F2'].includes(k)) done = false;
      else if (c && (k === 'c' || k === 'C')) { if (String(getSelection()) || !s.length) done = false; else clipTake('copy', s); }
      else if (c && (k === 'x' || k === 'X') && s.length) clipTake('cut', s);
      else if (c && (k === 'v' || k === 'V') && clipGet() && mode === 'dir') paste(cur);
      else if (c && (k === 'a' || k === 'A')) { sel = new Set(pickable().map(keyOf)); paint(); }
      else if (k === 'F2' && s.length === 1) act.rename(s);
      else if (k === 'Delete' && s.length) act.trash(s);
      else if (k === 'Enter' && s.length === 1) openItem(s[0]);
      else done = false;
      if (done) { e.preventDefault(); e.stopPropagation(); }
    }, true);
    document.addEventListener('bms:fxclip', () => { if (document.contains(wrap)) paint(); });
    addEventListener('storage', () => { if (document.contains(wrap)) paint(); });

    // ── 오른쪽 단추 메뉴 ──
    wrap.addEventListener('contextmenu', (e) => {
      const body = e.target.closest('[data-fx-body]'); if (!body) return;
      const x = e.target.closest('.fx-item'); if (x && !x.querySelector('.fx-sel')) return;
      e.preventDefault(); mine = wrap;
      if (x && !sel.has(keyOf(x))) pickOnly(x);
      const s = x ? selected() : [], c = clipGet(), n = c ? c.ids.length + c.dirs.length : 0, items = [];
      if (x) {
        if (s.length === 1) {
          if (x.classList.contains('fx-folder')) items.push(['열기', 'bi-folder2-open', () => show(x.dataset.path)], ['내려받기 (압축)', 'bi-file-earmark-zip', () => act.download(s)]);
          else items.push([x.dataset.view ? '미리보기' : '열기 (내려받기)', 'bi-eye', () => openFile(x)], ['내려받기', 'bi-download', () => act.download(s)]);
          if (x.dataset.changed) items.push(['NAS에서 고친 내용 반영', 'bi-arrow-repeat', () => run({ op: 'accept', ids: [x.dataset.id] })]);
          if (x.dataset.id && /\.zip$/i.test(x.dataset.name) && mode === 'dir') items.push(['압축 풀기 (같은 자리에 새 폴더로)', 'bi-file-earmark-zip', () => act.unzip(s)]);
          if (x.dataset.id) items.push(['이전 판 보기·되살리기', 'bi-clock-history', () => act.trashbox(s, { name: x.dataset.name, dir: x.dataset.dir || '' })]);
        } else items.push(['내려받기 (압축 ' + s.length + '개)', 'bi-file-earmark-zip', () => act.download(s)]);
        items.push('-', ['복사', 'bi-files', () => clipTake('copy', s)], ['잘라내기', 'bi-scissors', () => clipTake('cut', s)]);
        if (s.length === 1 && x.classList.contains('fx-folder') && c && mode === 'dir') items.push(['이 폴더에 붙여넣기 (' + n + ')', 'bi-clipboard', () => paste(x.dataset.path)]);
        items.push('-');
        if (s.length === 1) items.push(['이름 바꾸기', 'bi-pencil-square', () => act.rename(s)]);
        if (mode === 'dir') items.push(['옮기기', 'bi-folder-symlink', () => act.move(s)]);
        items.push(['지우기', 'bi-trash', () => act.trash(s)]);
      } else {
        pickOnly(null);
        if (mode === 'dir') items.push(['새 폴더', 'bi-folder-plus', act.mkdir], ['새 문서', 'bi-file-earmark-plus', () => menuAt(DOCS.map(([k, t, ic]) => [t, ic, () => act.newDoc(k, t)]), e.clientX, e.clientY)], '-', ['서류 올리기', 'bi-cloud-arrow-up', () => $('[data-fx-pick]').click()], ['폴더 올리기', 'bi-folder-symlink', () => $('[data-fx-pickdir]').click()]);
        if (c && mode === 'dir') items.push(['붙여넣기 (' + n + ')', 'bi-clipboard', () => paste(cur)]);
        items.push(['새로 고침', 'bi-arrow-clockwise', () => refresh('새로 고쳤습니다')], ['삭제함 (되살리기)', 'bi-trash3', () => act.trashbox()]);
      }
      menuAt(items, e.clientX, e.clientY);
    });

    // ── 끌어다 놓기 ──
    wrap.addEventListener('dragstart', (e) => {
      const x = e.target.closest('.fx-item[draggable="true"]'); if (!x || !x.querySelector('.fx-sel')) return;
      if (!sel.has(keyOf(x))) pickOnly(x);
      const s = selected(); drag = s.map(keyOf);
      e.dataTransfer.effectAllowed = 'copyMove'; e.dataTransfer.setData('text/plain', s.map((y) => y.dataset.name).join('\n'));
      try {                                                  // 바탕화면(윈도우 탐색기)으로 끌어 내면 내려받기 (크롬·엣지)
        if (s.length === 1 && s[0].dataset.id) e.dataTransfer.setData('DownloadURL', 'application/octet-stream:' + s[0].dataset.name.replace(/:/g, '_') + ':' + location.origin + '/files/get/' + s[0].dataset.id + '?dl=1');
        else { const u = location.origin + zipUrl(s); if (u.length < 7000) e.dataTransfer.setData('DownloadURL', 'application/zip:' + (s[0].dataset.name + (s.length > 1 ? ' 외 ' + (s.length - 1) + '개' : '')).replace(/[:.]/g, '_') + '.zip:' + u); }
      } catch (_) {}
    });
    wrap.addEventListener('dragend', () => { drag = null; clear(); });
    const clear = () => $$('.fx-drop').forEach((x) => x.classList.remove('fx-drop'));
    const spot = (e) => {
      const f = e.target.closest('.fx-folder'); if (f && !f.hidden) return [f, f.dataset.path];
      const g = e.target.closest('[data-fx-go]'); if (g) return [g, g.dataset.fxGo];
      const u = e.target.closest('[data-fx-up]'); if (u && cur && mode === 'dir') return [u, parentOf(cur)];
      if (mode !== 'dir') return [null, null];
      return [fx(), cur];
    };
    wrap.addEventListener('dragover', (e) => {
      const files = [...e.dataTransfer.types].includes('Files');
      if (!drag && !files) return;
      const [x, dir] = spot(e); clear();
      if (x === null) return;
      if (drag) {                                            // 하나라도 옮길 수 있는 자리여야 (자기 자신·자기 안·이미 있는 폴더는 안 됨)
        const can = (k) => (k[0] === 'd' ? !(dir === k.slice(1) || dir.startsWith(k.slice(1) + '/') || parentOf(k.slice(1)) === dir) : $$('.fx-file').find((z) => 'f' + z.dataset.id === k)?.dataset.dir !== dir);
        if (!drag.some(can)) return;
      }
      e.preventDefault(); e.dataTransfer.dropEffect = drag ? 'move' : 'copy'; x.classList.add('fx-drop');
    });
    wrap.addEventListener('dragleave', (e) => { if (!wrap.contains(e.relatedTarget)) clear(); });
    wrap.addEventListener('drop', (e) => {
      const [x, dir] = spot(e); clear();
      if (x === null) return;
      if (drag) { e.preventDefault(); const keys = drag; drag = null; moveTo(pickable().filter((y) => keys.includes(keyOf(y))), dir); return; }
      if (e.dataTransfer.files.length || e.dataTransfer.items.length) { e.preventDefault(); dropped(e.dataTransfer, dir); }
    });
    init();
  });
  // 창 밖에 잘못 놓았을 때 브라우저가 그 파일을 열어 버리지 않게
  ['dragover', 'drop'].forEach((n) => addEventListener(n, (e) => { if ([...(e.dataTransfer?.types || [])].includes('Files') && !e.target.closest?.('[data-fxwrap], input[type=file]')) e.preventDefault(); }));
})();
