/* ================= 图床（imgbed v2）设置 ================= */
let imgbedLoaded = false;

function renderImgbed(d) {
  if (!d) return;
  if (!imgbedLoaded) {
    $('imgbedMode').value = d.mode === 'on' ? 'on' : 'off';
    $('imgbedUrl').value = d.url || '';
    imgbedLoaded = true;
  }
  $('imgbedKey').placeholder = d.has_key ? '已配置，留空不修改' : '填写图床 Key';
  $('imgbedStatus').innerHTML = d.enabled
    ? '当前：<b style="color:var(--ok)">已启用</b>，生成完成直传图床' +
      (d.url ? '（' + esc(d.url) + '）' : '') + '；失败自动回退本地直链'
    : '当前：未启用（返回本地 /v1/media 直链）';
}

async function loadImgbed() {
  if (!$('imgbedPanel')) return;
  try {
    renderImgbed(await api('/admin/imgbed'));
  } catch (e) {
    if ($('imgbedStatus') && authOK !== false) $('imgbedStatus').textContent = e.message;
  }
}

function imgbedRequestBody() {
  const body = { mode: $('imgbedMode').value, url: $('imgbedUrl').value.trim() };
  const key = $('imgbedKey').value.trim();
  if (key) body.key = key;                 // 留空 = 沿用已保存的 Key
  return body;
}

async function saveImgbed() {
  const btn = $('imgbedSave');
  btn.disabled = true;
  try {
    const d = await api('/admin/imgbed', { method: 'PUT', body: JSON.stringify(imgbedRequestBody()) });
    imgbedLoaded = false;
    $('imgbedKey').value = '';
    renderImgbed(d);
    toast(d.message || '图床设置已保存', 'ok');
  } catch (e) {
    toast(e.message, 'bad');
  } finally {
    btn.disabled = false;
  }
}

async function testImgbed() {
  const btn = $('imgbedTest');
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = '测试中…';
  try {
    const d = await api('/admin/imgbed/test', { method: 'POST', body: JSON.stringify(imgbedRequestBody()) });
    toast(d.message || '图床测试通过', 'ok');
    $('imgbedStatus').textContent = d.message || '图床测试通过';
  } catch (e) {
    toast(e.message, 'bad');
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}
