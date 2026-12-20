// MineAstr 配对页。所有加解密都在服务端完成，浏览器只做表单与展示。

const $ = (selector) => document.querySelector(selector);

// AstrBot 内嵌视图里没有可直接 fetch 的同源接口：视图跑在
// /api/v1/plugins/<plugin>/views/link/_t/<token>/ 下，接口必须经 bridge 代理到
// 插件注册的 /astrbot_plugin_mineastr/link/api/* 路由，否则会 404。
// 独立进程（python -m views.link.link_page）时没有 bridge，直接用本地 /api/*。
const bridge = window.AstrBotPluginView ?? window.AstrBotPluginPage ?? null;
const API_BASE = '/api';

async function api(path, body) {
  if (bridge) {
    try {
      const data = body === undefined
        ? await bridge.apiGet('link/api' + path)
        : await bridge.apiPost('link/api' + path, body);
      return { ok: true, data: data ?? {} };
    } catch (error) {
      return { ok: false, data: { message: error?.message || '请求失败', kind: error?.kind } };
    }
  }
  const response = await fetch(API_BASE + path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  return { ok: response.ok, data };
}

async function getState() {
  if (bridge) {
    try {
      return (await bridge.apiGet('link/api/state')) ?? {};
    } catch {
      return null;
    }
  }
  return fetch(API_BASE + '/state')
    .then((response) => response.ok ? response.json() : null).catch(() => null);
}

function setText(selector, text, className) {
  const element = $(selector);
  element.textContent = text || '';
  element.className = className || 'hint';
}

async function loadState() {
  const state = await getState();
  $('#quick-row').hidden = !state?.quick_available;
  if (!state) {
    setText('#deployment', '无法读取配对服务状态，请重新登录 AstrBot 后台或重启独立配对页。', 'error');
    $('#state').textContent = '未能读取端点记录。';
    return;
  }
  // Imported records are not the running platform. Populate from the active
  // listener when available, never from an unrelated imported endpoint.
  const endpoint = state.defaults?.port ? state.defaults : state.endpoint;
  const next = state.deployment === 'Docker' ? '检查端口映射，填写 Minecraft 能访问的宿主机地址。'
    : state.deployment === '未配置消息平台' ? '先在消息平台添加并启用 MineAstr，再回来刷新。'
    : '请核对游戏可访问的地址。';
  setText('#deployment', state.deployment
    ? [state.deployment, '插件 ' + state.version, '协议 1', '已连接 ' + state.connected + ' 个实例', next].join(' · ')
    : '独立页面只管理配对记录，不知道 AstrBot 的连接状态。');
  $('#state').textContent = state.endpoint
    ? JSON.stringify(state.endpoint, null, 2)
    : '尚未导入端点。生成一个码或在下方导入即可。';
  if (state.migration_error) {
    setText('#migration', '旧配置迁移失败：' + state.migration_error, 'error');
  } else if (state.endpoint?.source === 'legacy-v1-migration') {
    setText('#migration', '已从旧版手工配置迁移，原文件保留为 endpoint.json.v1.bak。');
  } else {
    setText('#migration', '');
  }
  const form = $('#generate-form');
  if (endpoint && !form.dataset.filled) {
    for (const key of ['serverId', 'serverName', 'host', 'port', 'path']) {
      const field = form.elements.namedItem(key);
      if (!field) continue;
      const value = key === 'serverId' ? endpoint.serverId
        : key === 'serverName' ? endpoint.serverName
        : endpoint[key];
      if (value !== undefined && value !== null && value !== '') field.value = value;
    }
    const protocol = form.elements.namedItem('proto');
    if (protocol) protocol.value = state.defaults?.proto ?? endpoint.protocol ?? 1;
    form.dataset.filled = '1';
  }
}

$('#check-link').addEventListener('click', loadState);

$('#generate-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.target;
  const buttons = [...form.querySelectorAll('button[type="submit"]')];
  buttons.forEach((button) => { button.disabled = true; });
  setText('#generate-hint', '正在生成…');
  try {
    const body = Object.fromEntries(new FormData(form).entries());
    if (event.submitter?.name === 'quick') {
      body.quick = 'on';
      delete body.passphrase;
    }
    const { ok, data } = await api('/generate', body);
    if (!ok || data.ok === false) {
      setText('#generate-hint', data.message || '生成失败', 'error');
      $('#generate-result').hidden = true;
      return;
    }
    $('#generate-result').hidden = false;
    $('#generated-code').value = data.code;
    setText('#generate-note',
      `码长 ${data.length} 字符。${data.summary}。${data.note}`);
    // 未加密提示必须比可达性提示更醒目：它说的是「这张码可以公开分享吗」，
    // 而不只是「另一台机器连不连得上」。
    const unencrypted = $('#unencrypted-warning');
    if (data.unencrypted_warning) {
      unencrypted.hidden = false;
      unencrypted.className = 'warn unencrypted';
      unencrypted.textContent = `⚠ ${data.unencrypted_warning}`;
      unencrypted.setAttribute('role', 'alert');
    } else {
      unencrypted.hidden = true;
      unencrypted.textContent = '';
      unencrypted.removeAttribute('role');
    }
    const warning = $('#reach-warning');
    warning.hidden = false;
    if (data.reachability && !data.reachability.available) {
      warning.className = 'warn';
      warning.textContent = `⚠ ${data.reachability.message}`;
    } else {
      warning.className = 'hint';
      warning.textContent = data.reachability?.message ? `✓ ${data.reachability.message}` : '';
    }
    setText('#generate-hint', '');
  } catch {
    setText('#generate-hint', '无法连接配对服务，请检查插件版本和后台登录状态。', 'error');
  } finally {
    buttons.forEach((button) => { button.disabled = false; });
  }
});

$('#copy-code').addEventListener('click', async () => {
  const text = $('#generated-code').value;
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    setText('#generate-hint', '已复制到剪贴板。');
  } catch {
    $('#generated-code').select();
    setText('#generate-hint', '浏览器拒绝了剪贴板访问，已选中文本，请手动复制。');
  }
});

$('#import-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const button = event.target.querySelector('button');
  button.disabled = true;
  $('#import-result').hidden = true;
  try {
    const body = Object.fromEntries(new FormData(event.target).entries());
    const { ok, data } = await api('/import', body);
    $('#import-result').hidden = false;
    if (!ok || data.ok === false) {
      setText('#import-summary', `导入失败（${data.kind || 'format'}）：${data.message}`, 'error');
      $('#import-detail').textContent = '';
      return;
    }
    setText('#import-summary', `记录已保存，未应用或验证连接：${data.summary}`, 'hint');
    const detail = { ...data.meta, saved: data.saved };
    if (data.migrated) detail.backup = data.backup;
    $('#import-detail').textContent = JSON.stringify(detail, null, 2);
    await loadState();
  } catch {
    $('#import-result').hidden = false;
    setText('#import-summary', '无法连接配对服务，请检查插件版本和后台登录状态。', 'error');
  } finally {
    button.disabled = false;
  }
});

loadState().then(() => {
  // 便于截图与手工演示：?demo=1 自动填一组示例并生成一次码。
  const params = new URLSearchParams(location.search);
  if (!params.has('demo')) return;
  const form = $('#generate-form');
  const demo = {
    serverId: 'survival-1', serverName: '生存一服', host: 'mc.example.com',
    port: '8765', path: '/ws', proto: '1',
  };
  for (const [key, value] of Object.entries(demo)) {
    const field = form.elements.namedItem(key);
    if (field) field.value = params.get(key) || value;
  }
  form.requestSubmit(form.querySelector('button[type="submit"]:not([name="quick"])'));
});
