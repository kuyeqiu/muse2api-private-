/* ================= 代理池（分组 / 节点 / 测试） ================= */
let PV = null;
const PG_STATUS = {};

function pgFind(gid) { return ((PV && PV.groups) || []).find(g => g.id === gid); }
function pgFindNode(gid, nid) {
  const g = pgFind(gid);
  return g ? (g.nodes || []).find(n => n.id === nid) : null;
}
function pgGroupField(gid, field, value) { const g = pgFind(gid); if (g) g[field] = value; }
function pgNodeField(gid, nid, field, value) { const n = pgFindNode(gid, nid); if (n) n[field] = value; }

function pgStrategyChanged(gid, value) {
  pgGroupField(gid, 'strategy', value);
  const on = value === 'time_window';          // 只有「按时间窗口轮换」才用轮换间隔
  const rot = $('pgrot_' + gid);
  if (rot) rot.disabled = !on;
  const lbl = $('pgrotlabel_' + gid);
  if (lbl) lbl.style.display = on ? '' : 'none';
}
function syncNewGroupRotation() {
  const on = $('newGroupStrategy').value === 'time_window';
  const rot = $('newGroupRotation');
  if (rot) rot.disabled = !on;
  if (rot && rot.parentElement) rot.parentElement.style.opacity = on ? '1' : '.45';
}

function pgStatus(gid, text) {
  PG_STATUS[gid] = text || '';
  const el = $('pgstatus_' + gid);
  if (el) el.textContent = text || '';
}

function proxyHealthBadge(h) {
  const state = h && h.state;
  if (state === 'healthy') {
    const lat = (h.latency_ms != null ? ' · ' + h.latency_ms + 'ms' : '');
    return `<span class="badge ok" title="${esc(h.checked_at || '')}">可用${lat}</span>`;
  }
  if (state === 'unhealthy') {
    return `<span class="badge bad" title="${esc(((h.error || '') + ' ' + (h.checked_at || '')).trim())}">不可用</span>`;
  }
  return '<span class="badge mute">未测试</span>';
}

function proxyRefOpts() {
  const groups = (PV && PV.groups) || [];
  return '<option value="direct">直连（不使用代理）</option>' +
    groups.map(g => `<option value="group:${esc(g.id)}">${esc(g.name)}${g.enabled ? '' : '（已停用）'}</option>`).join('');
}
function proxyRefFromValue(v) {
  return (v && v.startsWith('group:')) ? { mode: 'group', group_id: v.slice(6) } : { mode: 'direct' };
}

function proxyNodeRowHtml(g, n) {
  const h = n.health || {};
  const tip = h.state === 'unhealthy' ? (h.error || '') : (h.exit_ip ? '出口 IP: ' + h.exit_ip : '');
  return `<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;padding:6px 0;border-bottom:1px dashed var(--line)">
    <input type="checkbox" ${n.enabled ? 'checked' : ''} title="启用"
           onchange="pgNodeField('${g.id}','${n.id}','enabled',this.checked)">
    <input type="text" style="width:130px" placeholder="名称" value="${esc(n.name)}"
           oninput="pgNodeField('${g.id}','${n.id}','name',this.value)">
    <input type="text" style="flex:1;min-width:230px;max-width:520px" spellcheck="false"
           placeholder="http://user:pass@host:port 或 socks5://..."
           value="${esc(n.url)}" oninput="pgNodeField('${g.id}','${n.id}','url',this.value)">
    <input type="number" style="width:78px" min="0" max="10000" title="并发上限（0=不限）"
           value="${Number(n.concurrency_limit || 0)}"
           oninput="pgNodeField('${g.id}','${n.id}','concurrency_limit',Math.max(0,parseInt(this.value||'0',10)||0))">
    <input type="text" style="width:150px" placeholder="备注" value="${esc(n.notes)}"
           oninput="pgNodeField('${g.id}','${n.id}','notes',this.value)">
    <span title="${esc(tip)}">${proxyHealthBadge(h)}</span>
    ${n.has_password ? '<span class="badge mute" title="密码已保存，不回显">有密码</span>' : ''}
    <button type="button" class="ghost mini" id="pgtest_${g.id}_${n.id}"
            onclick="testProxyNode('${g.id}','${n.id}')">测试</button>
    <button type="button" class="danger mini" onclick="deleteProxyNodeRow('${g.id}','${n.id}')">删除</button>
  </div>`;
}

function proxyGroupCardHtml(g) {
  const strategies = ((PV && PV.strategies) || []).map(s =>
    `<option value="${s.value}" ${s.value === g.strategy ? 'selected' : ''}>${esc(s.label)}</option>`).join('');
  const refs = [];
  if (PV.default_reference && PV.default_reference.mode === 'group' && PV.default_reference.group_id === g.id) refs.push('默认出口');
  if (PV.fallback_reference && PV.fallback_reference.mode === 'group' && PV.fallback_reference.group_id === g.id) refs.push('备用出口');
  const refBadges = refs.map(r => `<span class="badge info">${r}</span>`).join(' ');
  const nodes = (g.nodes || []).map(n => proxyNodeRowHtml(g, n)).join('') ||
    '<div class="hint" style="margin:6px 0">该分组还没有节点。</div>';
  return `<div class="card" style="margin-bottom:14px;background:var(--bg2)" data-gid="${esc(g.id)}">
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <input type="text" style="max-width:200px;font-weight:600" value="${esc(g.name)}"
             oninput="pgGroupField('${g.id}','name',this.value)">
      <label style="display:flex;gap:5px;align-items:center;margin:0;font-size:12.5px">
        <input type="checkbox" ${g.enabled ? 'checked' : ''}
               onchange="pgGroupField('${g.id}','enabled',this.checked)"> 启用
      </label>
      <select style="width:180px" onchange="pgStrategyChanged('${g.id}',this.value)">${strategies}</select>
      <input type="number" id="pgrot_${g.id}" style="width:90px" min="0" max="1440"
             title="仅「按时间窗口轮换」策略使用：每隔 N 分钟换一个节点"
             value="${Number(g.rotation_interval_minutes || 0)}"
             ${g.strategy === 'time_window' ? '' : 'disabled'}
             onchange="pgGroupField('${g.id}','rotation_interval_minutes',Number(this.value||0))">
      <span class="hint" id="pgrotlabel_${g.id}" style="margin:0;${g.strategy === 'time_window' ? '' : 'display:none'}">分钟（轮换间隔）</span>
      <input type="text" style="width:170px" placeholder="备注" value="${esc(g.notes)}"
             oninput="pgGroupField('${g.id}','notes',this.value)">
      ${proxyHealthBadge(g.health || {})}
      ${refBadges}
      <span style="margin-left:auto;display:flex;gap:6px;flex-wrap:wrap">
        <button type="button" class="mini" onclick="saveProxyGroup('${g.id}')">保存改动</button>
        <button type="button" class="ghost mini" onclick="testProxyGroup('${g.id}')">测试整组</button>
        ${g.can_delete ? `<button type="button" class="danger mini" onclick="deleteProxyGroup('${g.id}')">删除分组</button>` : ''}
      </span>
    </div>
    <div class="hint" style="margin:6px 0">${esc(g.id)} · ${g.node_count} 个节点，${g.enabled_node_count} 个启用</div>
    <div style="margin-top:4px">${nodes}</div>
    <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px;align-items:center">
      <input type="text" id="pgadd_${g.id}" style="flex:1;min-width:260px;max-width:560px" spellcheck="false"
             placeholder="添加节点：http://user:pass@host:port 或 socks5://...">
      <button type="button" class="mini" onclick="addProxyNode('${g.id}')">＋ 添加节点</button>
    </div>
    <details style="margin-top:8px">
      <summary style="cursor:pointer;font-size:12.5px;color:var(--muted)">批量导入（每行一个代理）</summary>
      <textarea id="pgimport_${g.id}" rows="4" spellcheck="false" style="margin-top:6px"
                placeholder="http://user:pass@host:port&#10;socks5://user:pass@host:port"></textarea>
      <div style="margin-top:6px"><button type="button" class="ghost mini" onclick="importProxyNodes('${g.id}')">导入</button></div>
    </details>
    <div class="hint" id="pgstatus_${g.id}" style="margin:8px 0 0;white-space:pre-line">${esc(PG_STATUS[g.id] || '')}</div>
  </div>`;
}

function renderProxyView() {
  if (!PV || !$('proxyGroups')) return;
  const opts = proxyRefOpts();
  $('proxyDefaultRef').innerHTML = opts;
  $('proxyFallbackRef').innerHTML = opts;
  const dref = PV.default_reference || { mode: 'direct' };
  $('proxyDefaultRef').value = dref.mode === 'group' ? 'group:' + dref.group_id : 'direct';
  const fref = PV.fallback_reference;
  $('proxyFallbackRef').value = (fref && fref.mode === 'group') ? 'group:' + fref.group_id : 'direct';
  const eff = PV.effective_default;
  $('proxyEffectiveInfo').textContent = '当前生效：' + (eff
    ? ((eff.label || '直连') + (eff.source === 'group' ? (eff.available ? '（按策略选节点）' : '（无可用节点）') : ''))
    : '直接连接');
  $('proxyGroupCount').textContent = (PV.groups || []).length + ' 组';
  $('proxyGroups').innerHTML = (PV.groups || []).map(proxyGroupCardHtml).join('') ||
    '<div class="hint">还没有代理分组，点「新建分组」开始。</div>';
}

async function loadProxyView() {
  if (!$('tab-proxy')) return;
  try {
    PV = await api('/admin/proxy/view');
    renderProxyView();
  } catch (e) {
    if (authOK !== false) toast(e.message, 'bad');
  }
}

function proxyGroupFields(g) {
  return { id: g.id, name: g.name, strategy: g.strategy,
           rotation_interval_minutes: Number(g.rotation_interval_minutes || 0),
           enabled: !!g.enabled, notes: g.notes || '' };
}
function proxyGroupNodes(g) {
  return (g.nodes || []).map(n => ({ id: n.id || '', name: n.name || '', url: n.url || '',
    enabled: !!n.enabled, concurrency_limit: Number(n.concurrency_limit || 0), notes: n.notes || '' }));
}

async function saveProxyGroup(gid) {
  const g = pgFind(gid);
  if (!g) return;
  try {
    const body = { ...proxyGroupFields(g), nodes: proxyGroupNodes(g) };
    const res = await api('/admin/proxy/groups', { method: 'POST', body: JSON.stringify(body) });
    PV = res.view;
    renderProxyView();
    pgStatus(gid, '已保存');
    toast('分组已保存', 'ok');
  } catch (e) {
    toast(e.message, 'bad');
  }
}

async function addProxyNode(gid) {
  const el = $('pgadd_' + gid);
  const url = el ? el.value.trim() : '';
  if (!url) return toast('先填节点地址', 'warn');
  const g = pgFind(gid);
  if (!g) return;
  const nodes = proxyGroupNodes(g);
  nodes.push({ id: '', name: '', url, enabled: true, concurrency_limit: 0, notes: '' });
  try {
    const res = await api('/admin/proxy/groups', { method: 'POST',
      body: JSON.stringify({ ...proxyGroupFields(g), nodes }) });
    PV = res.view;
    renderProxyView();
    pgStatus(gid, '已添加节点');
    toast('节点已添加', 'ok');
  } catch (e) {
    toast(e.message, 'bad');
  }
}

async function deleteProxyNodeRow(gid, nid) {
  const g = pgFind(gid);
  if (!g) return;
  g.nodes = (g.nodes || []).filter(n => n.id !== nid);
  await saveProxyGroup(gid);
  pgStatus(gid, '节点已删除');
}

async function importProxyNodes(gid) {
  const ta = $('pgimport_' + gid);
  const text = ta ? ta.value.trim() : '';
  if (!text) return toast('先粘贴代理文本', 'warn');
  try {
    const res = await api('/admin/proxy/nodes/import', { method: 'POST',
      body: JSON.stringify({ group_id: gid, text }) });
    PV = res.view;
    renderProxyView();
    const r = res.result;
    let msg = `导入完成：新增 ${r.added_count} 个，重复 ${r.duplicate_count} 个，无效 ${r.invalid_count} 个`;
    if ((r.invalid_items || []).length) {
      msg += '\n' + r.invalid_items.slice(0, 10).map(x => `第 ${x.line} 行：${x.reason}`).join('\n');
    }
    pgStatus(gid, msg);
    toast(`导入完成：新增 ${r.added_count} 个`, 'ok');
  } catch (e) {
    toast(e.message, 'bad');
  }
}

async function testProxyGroup(gid) {
  pgStatus(gid, '测试中…（逐节点走代理探测出口）');
  try {
    const res = await api('/admin/proxy/groups/test', { method: 'POST',
      body: JSON.stringify({ group_id: gid }) });
    PV = res.view;
    renderProxyView();
    pgStatus(gid, res.summary.message || '测试完成');
    toast(`${res.summary.label}：${res.summary.succeeded}/${res.summary.total}`,
          res.summary.tone === 'success' ? 'ok' : 'warn');
  } catch (e) {
    pgStatus(gid, e.message);
    toast(e.message, 'bad');
  }
}

async function testProxyNode(gid, nid) {
  try {
    const res = await api('/admin/proxy/test', { method: 'POST',
      body: JSON.stringify({ group_id: gid, node_id: nid }) });
    PV = res.view;
    renderProxyView();
    pgStatus(gid, res.ok
      ? `节点可用 · ${res.latency_ms} ms · 出口 ${res.exit_ip || '—'}`
      : `节点不可用：${res.error || '未知错误'}`);
    toast(res.ok ? '节点可用' : ('节点不可用：' + (res.error || '')), res.ok ? 'ok' : 'bad');
  } catch (e) {
    toast(e.message, 'bad');
  }
}

async function deleteProxyGroup(gid) {
  const g = pgFind(gid);
  if (!g) return;
  if (!confirm(`删除分组「${g.name}」？`)) return;
  try {
    const res = await api('/admin/proxy/groups/' + encodeURIComponent(gid), { method: 'DELETE' });
    PV = res.view;
    delete PG_STATUS[gid];
    renderProxyView();
    toast('分组已删除', 'ok');
  } catch (e) {
    toast(e.message, 'bad');
  }
}

async function saveProxyDefaults() {
  const dval = $('proxyDefaultRef').value;
  const fval = $('proxyFallbackRef').value;
  const body = {
    default_reference: proxyRefFromValue(dval),
    fallback_reference: (dval === fval) ? null : proxyRefFromValue(fval),
  };
  try {
    const res = await api('/admin/proxy/defaults', { method: 'POST', body: JSON.stringify(body) });
    PV = res.view;
    renderProxyView();
    toast('默认出口已保存', 'ok');
  } catch (e) {
    toast(e.message, 'bad');
  }
}

/* ---------- 新建分组对话框 ---------- */
function openNewProxyGroup() {
  if (!PV) return;
  $('newGroupName').value = '';
  $('newGroupNotes').value = '';
  $('newGroupRotation').value = 30;
  $('newGroupStrategy').innerHTML = (PV.strategies || []).map(s =>
    `<option value="${s.value}" ${s.value === 'sticky' ? 'selected' : ''}>${esc(s.label)}</option>`).join('');
  syncNewGroupRotation();
  $('newGroupDialog').showModal();
  $('newGroupName').focus();
}
function closeNewProxyGroup() {
  $('newGroupDialog').close();
}
async function createProxyGroup() {
  if (!$('newGroupForm').reportValidity()) return;
  const btn = $('newGroupSubmit');
  btn.disabled = true;
  try {
    const res = await api('/admin/proxy/groups', { method: 'POST', body: JSON.stringify({
      id: '', name: $('newGroupName').value.trim(), strategy: $('newGroupStrategy').value,
      rotation_interval_minutes: Number($('newGroupRotation').value || 0),
      enabled: true, notes: $('newGroupNotes').value.trim(),
    }) });
    PV = res.view;
    closeNewProxyGroup();
    renderProxyView();
    toast('分组已创建', 'ok');
  } catch (e) {
    toast(e.message, 'bad');
  } finally {
    btn.disabled = false;
  }
}
