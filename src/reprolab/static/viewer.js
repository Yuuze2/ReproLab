// Poll only while the current task can change. Replacing main preserves open logs and scroll.
let previous = null;
async function refreshTask() {
  const main = document.querySelector('main[data-run-id]');
  if (!main || !['prepared', 'running'].includes(main.dataset.status)) return;
  try {
    const response = await fetch(`/runs/${main.dataset.runId}/status`);
    if (!response.ok) throw new Error('status');
    const state = await response.json();
    const version = JSON.stringify(state);
    if (version !== previous) {
      const page = await fetch(`/runs/${main.dataset.runId}`);
      if (!page.ok) throw new Error('page');
      const next = new DOMParser().parseFromString(await page.text(), 'text/html').querySelector('main');
      if (!next) throw new Error('content');
      const opened = new Set([...main.querySelectorAll('details[open]')].map(item => item.id));
      const y = window.scrollY;
      main.replaceWith(next);
      next.querySelectorAll('details').forEach(item => { item.open = opened.has(item.id); });
      window.scrollTo(0, y);
      previous = version;
    }
    const notice = document.getElementById('refresh-status');
    if (notice) notice.textContent = '每 3 秒自动更新';
  } catch (_) {
    const notice = document.getElementById('refresh-status');
    if (notice) notice.textContent = '连接暂时中断，正在重试';
  }
  window.setTimeout(refreshTask, 3000);
}
window.setTimeout(refreshTask, 3000);
