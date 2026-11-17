/* Owner-only native form. Unknown outcomes keep the same request only in memory. */
(() => {
  'use strict';
  const form = document.querySelector('[data-adjustment-review]');
  if (!form) return;
  const button = form.querySelector('button[type="submit"]');
  const status = form.querySelector('[data-review-status]');
  const field = (name) => form.elements.namedItem(name);
  const originalPath = form.dataset.reviewPage;
  let active = true, busy = false, pending = null, finished = false, controller;
  const current = () => active && form.isConnected && window.location.pathname === originalPath && document.querySelector('[data-adjustment-review]') === form;
  const lock = (value) => form.querySelectorAll('input').forEach(input => { input.disabled = value; });
  const unknown = () => {
    status.textContent = '尚未确认提交结果，请重试本次提交；不要另建重核意见。';
    button.textContent = '重试本次提交'; button.disabled = false;
  };
  button.disabled = false;
  window.addEventListener('pagehide', () => {
    active = false; pending = null; field('confirm_password').value = '';
    if (controller) controller.abort();
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (!current() || busy || finished) return;
    if (!pending) {
      const note = field('note').value.trim();
      if (!form.reportValidity() || !field('confirmed').checked || note.length < 8 || note.length > 1000 || /[\u0000-\u001f\u007f]/.test(note)) {
        status.textContent = '请填写你本次实际核对的意见，并明确勾选确认。'; return;
      }
      const data = new FormData(form);
      pending = new URLSearchParams(data).toString();
    }
    busy = true; lock(true); button.disabled = true; status.textContent = '正在保存本次核对意见，请稍候。';
    controller = new AbortController();
    try {
      const response = await fetch(form.action, {method:'POST', credentials:'same-origin',
        headers:{'Content-Type':'application/x-www-form-urlencoded;charset=UTF-8','Accept':'application/json'},
        body:pending, signal:controller.signal});
      if (!current()) return;
      field('confirm_password').value = '';
      if (response.status === 200) {
        const result = await response.json();
        if (!current()) return;
        const posted = new URLSearchParams(pending);
        if (result.request_id !== posted.get('request_id') || result.basis_fingerprint !== posted.get('basis_fingerprint') ||
            result.sequence !== Number(posted.get('expected_sequence')) + 1 || typeof result.id !== 'string') {
          unknown(); return;
        }
        finished = true; pending = null; status.textContent = '本次重核意见已保存，原关联及此前意见仍保留。';
        button.textContent = '本次意见已保存'; return;
      }
      if ([401,403,404,409,422].includes(response.status)) {
        pending = null; finished = true;
        const messages = {401:'登录已失效，请重新登录后打开本页核对。',403:'确认未通过，请重新打开本页核对并输入登录密码。',
          404:'没有找到对应关系，请返回票据重新选择。',409:'记录已变化，请重新打开本页核对后再提交。',
          422:'本次未保存，请核对两张票据、原件及意见后重新打开。'};
        status.textContent = messages[response.status]; button.textContent = '请重新打开页面'; return;
      }
      unknown();
    } catch (_) {
      if (current()) { field('confirm_password').value = ''; unknown(); }
    } finally { busy = false; }
  });
})();
