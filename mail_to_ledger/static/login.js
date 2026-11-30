document.getElementById('f').addEventListener('submit', async (e) => {
  e.preventDefault();
  const msg = document.getElementById('msg');
  msg.textContent = '...';
  const r = await fetch('/api/login', {
    method: 'POST', headers: {'Content-Type': 'application/json', 'X-M2L': '1'},
    body: JSON.stringify({passphrase: document.getElementById('p').value}),
  });
  if (r.ok) { location.href = '/'; return; }
  let d = 'failed';
  try { d = (await r.json()).detail || d; } catch (_) {}
  msg.textContent = d;
});
fetch('/api/session').then(r => r.json()).then(s => { document.getElementById('demo-banner').hidden = !s.demo; }).catch(() => {});
