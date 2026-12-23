// 인사평가(경영관리팀): 한꺼번에 넣기, 확인 창
(() => {
  let dirty = false;
  document.querySelectorAll('form[data-ask]').forEach(f => f.addEventListener('submit', e => {
    if (dirty) { alert('저장하지 않은 대상자 변경이 있습니다. [대상자 저장]을 먼저 눌러 주세요'); e.preventDefault(); return; }
    if (!confirm(f.dataset.ask)) e.preventDefault();
  }));
  const form = document.getElementById('apPeople');
  if (!form) return;
  const picks = [...form.querySelectorAll('.ap-pick')];
  document.getElementById('apAll').addEventListener('change', e => picks.forEach(p => { p.checked = e.target.checked; }));
  form.addEventListener('input', e => { if (e.target.name) dirty = true; });
  form.addEventListener('submit', () => { dirty = false; });
  window.addEventListener('beforeunload', e => { if (dirty) e.preventDefault(); });
  document.getElementById('apFill').addEventListener('click', () => {
    const rows = picks.filter(p => p.checked).map(p => p.closest('tr'));
    if (!rows.length) { alert('먼저 표에서 사람을 골라 주세요'); return; }
    form.querySelectorAll('[data-bulk]').forEach(b => {
      if (b.value) rows.forEach(r => { form.elements[`${b.dataset.bulk}_${r.dataset.row}`].value = b.value; dirty = true; });
    });
  });
})();
