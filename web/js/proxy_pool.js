/* ================= 代理池（按账号稳定分配） ================= */
let proxyPoolState = null;
let proxyPoolLoaded = false;

function proxyPoolFill() {
  if (!proxyPoolState || !$('proxyPoolNodes')) return;
  if (!proxyPoolLoaded) {
    $('proxyPoolStrategy').value = proxyPoolState.strategy === 'sticky' ? 'sticky' : 'off';
    // 密码不回显：有用户名就拼 user@host，保存时后端按 id 补回密码
    $('proxyPoolNodes').value = (proxyPoolState.nodes || []).map(n => {
      if (!n.username) return n.server;
      return n.server.replace('://', '://' + encodeURIComponent(n.username) + '@');
    }).join('\n');
    proxyPoolLoaded = true;
  }
  const p = $('proxyPoolStatus');
  if (proxyPoolState.enabled) {
    const bad = (proxyPoolState.nodes || []).length
      ? '' : '（还没有节点，未设代理的账号暂时直连）';
    p.innerHTML = '当前：<b style="color:var(--ok)">已启用</b> · ' +
      (proxyPoolState.nodes || []).length + ' 个节点' +
      (proxyPoolState.assigned_accounts ? ' · 已分配 ' + proxyPoolState.assigned_accounts + ' 个账号' : '') +
      bad;
  } else {
    p.innerHTML = '当前：未启用（未单独设置代理的账号走直连）';
  }
}

async function loadProxyPool(force) {
  if (!$('proxyPoolPanel')) return;
  try {
    if (force) proxyPoolLoaded = false;
    proxyPoolState = await api('/admin/proxy-pool');
    proxyPoolFill();
  } catch (e) {
    if ($('proxyPoolStatus') && authOK !== false) $('proxyPoolStatus').textContent = e.message;
  }
}

function proxyPoolNodesFromText() {
  const lines = ($('proxyPoolNodes').value || '').split('\n').map(s => s.trim()).filter(Boolean);
  const saved = (proxyPoolState && proxyPoolState.nodes) || [];
  return lines.map(line => {
    const bare = line.replace(/\/\/[^@/]*@/, '//');
    const prev = saved.find(n => n.server === bare || n.server === line);
    const node = { server: line };
    if (prev && prev.id) node.id = prev.id;
    return node;
  });
}

async function saveProxyPool() {
  const btn = $('proxyPoolSave');
  btn.disabled = true;
  try {
    const body = { strategy: $('proxyPoolStrategy').value, nodes: proxyPoolNodesFromText() };
    const d = await api('/admin/proxy-pool', { method: 'PUT', body: JSON.stringify(body) });
    proxyPoolState = d;
    proxyPoolLoaded = false;
    proxyPoolFill();
    toast(d.message || '代理池已保存', 'ok');
  } catch (e) {
    toast(e.message, 'bad');
  } finally {
    btn.disabled = false;
  }
}

async function testProxyPool() {
  const btn = $('proxyPoolTest');
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = '测试中…';
  try {
    const body = { strategy: $('proxyPoolStrategy').value, nodes: proxyPoolNodesFromText() };
    const d = await api('/admin/proxy-pool/test', { method: 'POST', body: JSON.stringify(body) });
    const bad = (d.results || []).filter(r => !r.ok);
    if (!bad.length) {
      $('proxyPoolStatus').innerHTML = '测试通过：' + d.passed + '/' + d.count + ' 个节点可用' +
        '（出口 ' + (d.results[0] && d.results[0].exit_ip ? esc(d.results[0].exit_ip) : '—') + '）';
      toast('代理池测试通过 ' + d.passed + '/' + d.count, 'ok');
    } else {
      $('proxyPoolStatus').textContent = '测试：' + d.passed + '/' + d.count +
        ' 通过；失败 → ' + bad.map(r => r.server + '：' + r.error).join(' | ').slice(0, 300);
      toast('有 ' + bad.length + ' 个节点测试失败', 'bad');
    }
  } catch (e) {
    toast(e.message, 'bad');
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}
