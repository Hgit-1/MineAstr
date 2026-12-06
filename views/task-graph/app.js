import {drawFlow} from './flow.js';

const bridge = window.AstrBotPluginView;
const runs = document.querySelector('#runs');
const notice = document.querySelector('#notice');
const actionError = document.querySelector('#action-error');
const goal = document.querySelector('#goal');
const server = document.querySelector('#server');
const start = document.querySelector('#start');
const refreshButton = document.querySelector('#refresh');
let busy = false;
let pendingRefresh;
let panel = {servers: [], runs: []};

const labels = {
  running: '运行中', pausing: '正在暂停', paused: '已暂停', stopping: '正在停止', finishing: '正在核验结束',
  stopped: '已停止', completed: '已完成', blocked: '已阻塞', pending: '等待依赖', recovering: '正在核对未决动作',
  active: '执行或核验中', verified: '已核验', held: '已挂起', canceled: '已取消', done: '已完成本轮',
};
const actionLabels = {
  explore: '观察地形', survey_terrain: '换到新观察点', soil_staircase: '下挖回程台阶', stair_exit: '沿台阶返回',
  cave_enter: '步行进入洞口', cave_inspect: '检查洞内铁矿', cave_exit: '沿原路出洞',
  dig_block: '挖掘', collect_items: '拾取', craft: '合成', hunt: '狩猎并拾取掉落',
  place_block: '放置方块', furnace_process: '熔炼并取出产物', goto: '移动',
  eat: '进食', equip_best: '换上最好的装备', barter: '与猪灵交易', follow_eye: '跟随末影之眼',
  dragon_fight: '与末影龙交战', build_portal: '搭建传送门', ignite_portal: '点燃传送门',
  enter_portal: '进入传送门', insert_eye: '装入末影之眼', fill_bucket: '取水',
  pour_water: '倒水', mine_descent: '开凿下行通道',
};
const navigationSafetyLabels = {
  protecting: '导航已暂停，游戏端正在处理危险', resumed: '游戏端已恢复原导航',
  interrupted: '本次导航结束，未能恢复',
};
const transitions = {
  pausing: '已请求暂停，等待 Minecraft 确认。',
  stopping: '已请求停止，等待 Minecraft 确认。',
  stopped: '运行已停止；已经发生的游戏变更不会回滚。',
};
const resumable = new Set(['paused', 'blocked']);
const nodeControlStates = new Set(['running', 'paused', 'blocked']);

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

function button(label, data) {
  const node = el('button', label, 'secondary');
  node.type = 'button';
  node.dataset.control = JSON.stringify([data.run_id, data.node_id, data.action]);
  node.addEventListener('click', () => control(data));
  return node;
}

function worldKey(entry) {
  return JSON.stringify([entry.server_id, entry.world_id]);
}

function worldStatus(entry) {
  if (!entry.available || !entry.world_id) return '未授权或不可用';
  if (!entry.owner_online) return '世界主人不在线';
  if (entry.paused) return '游戏已暂停';
  return '';
}

function selectedWorld() {
  return panel.servers.find(entry => worldKey(entry) === server.value && !worldStatus(entry));
}

function syncControls() {
  start.disabled = busy || !panel.goal || !!panel.error || !selectedWorld();
  refreshButton.setAttribute('aria-disabled', String(busy));
  runs.setAttribute('aria-busy', String(busy));
  for (const control of runs.querySelectorAll('button')) {
    control.setAttribute('aria-disabled', String(busy));
  }
}

function render() {
  const previousWorld = server.value;
  const placeholder = el('option', '选择已授权的存档');
  placeholder.value = '';
  server.replaceChildren(placeholder);
  for (const entry of panel.servers) {
    const status = worldStatus(entry);
    const option = el('option', status ? `${entry.server_id}（${status}）` : entry.server_id);
    option.value = worldKey(entry);
    option.disabled = Boolean(status);
    option.selected = !status && option.value === previousWorld;
    server.append(option);
  }
  server.disabled = panel.servers.length === 0;
  goal.textContent = panel.goal ? `目标：${panel.goal}` : '';
  renderRuns();
  syncControls();
}

function observedText(observed) {
  if (observed == null) return '未观测到';
  if (typeof observed === 'boolean') return observed ? '已观测到' : '未观测到';
  if (typeof observed === 'object') return JSON.stringify(observed);
  return String(observed);
}

function evidenceText(fact, milestoneTitles) {
  const observed = observedText(fact.observed);
  let description;
  switch (fact.kind) {
    case 'inventory_at_least':
      description = `背包 ${fact.item}：观测 ${observed} / 需要 ${fact.count}`;
      break;
    case 'block_is':
      description = `方块：观测 ${observed} / 要求 ${fact.block}`;
      break;
    case 'milestone':
      description = `里程碑 ${milestoneTitles.get(fact.mark) ?? fact.mark}：${observed}`;
      break;
    case 'dimension_is':
      description = `维度：${observed}`;
      break;
    default:
      description = `${fact.kind}：${observed}`;
  }
  return `${description}（服务端刻 ${fact.tick}）`;
}

function renderRuns() {
  const focusedControl = runs.contains(document.activeElement) && document.activeElement.dataset.control;
  const scroll = new Map([...runs.querySelectorAll('.flow-scroll')].map(view => [view.dataset.run, view.scrollLeft]));
  const cards = document.createDocumentFragment();
  for (const run of panel.runs) {
    const card = el('article', null, 'run');
    const heading = el('header', null, 'run-heading');
    heading.append(el('h2', run.goal), el('span', labels[run.state] ?? run.state, 'badge'));
    card.append(heading, el('p', `${run.server_id} · 阶段：${run.stage}`, 'muted'));
    const {verified, total} = run.progress;
    card.append(el('p', `已核验里程碑 ${verified} / ${total}`));
    const meter = el('progress');
    meter.max = Math.max(total, 1);
    meter.value = verified;
    meter.setAttribute('aria-label', '已核验里程碑');
    card.append(meter);
    if (run.reason) card.append(el('p', run.reason));
    const transition = transitions[run.state];
    if (transition && transition !== run.reason) card.append(el('p', transition, 'muted'));

    const base = {run_id: run.run_id, version: run.version};
    const controls = el('div', null, 'controls');
    if (!run.read_only && run.state === 'running') controls.append(button('暂停', {...base, action: 'pause'}));
    if (!run.read_only && resumable.has(run.state)) controls.append(button('继续', {...base, action: 'resume'}));
    if (!run.read_only && (nodeControlStates.has(run.state) || run.state === 'pausing')) {
      controls.append(button('停止', {...base, action: 'stop'}));
    }
    if (controls.childElementCount) card.append(controls);

    const milestones = el('ol', null, 'milestones');
    const milestoneTitles = new Map();
    for (const milestone of run.milestones) {
      milestoneTitles.set(milestone.id, milestone.title);
      const item = el('li');
      item.append(el('span', milestone.title), el('span', milestone.verified ? '已核验' : '待核验', 'badge'));
      milestones.append(item);
    }
    card.append(el('h3', '里程碑'), milestones);

    // 铁镐之后还差什么。服务端按同一张里程碑表算好，页面不重复实现一遍；
    // 兼容旧快照（字段不存在时整段不渲染）。
    const remaining = Array.isArray(run.milestones_remaining) ? run.milestones_remaining : null;
    if (remaining) {
      if (remaining.length) {
        const list = el('ul', null, 'milestones-remaining');
        for (const entry of remaining) list.append(el('li', entry));
        card.append(el('h3', '下一步（铁镐之后）'), list);
      } else {
        card.append(el('p', '铁镐之后的三个里程碑都已完成。', 'muted'));
      }
    }
    const goals = Array.isArray(run.goals_remaining) ? run.goals_remaining : null;
    if (goals && goals.length) {
      const list = el('ul', null, 'goals-remaining');
      for (const entry of goals) {
        const detail = entry.missing?.length ? `（缺 ${entry.missing.join('、')}）` : '';
        list.append(el('li', `${entry.item}${detail}`));
      }
      card.append(el('h3', '未完成的产出链'), list);
    }

    const graph = el('ol', null, 'graph');
    const names = new Map(run.nodes.map(node => [node.id, node.title]));
    for (const node of run.nodes) {
      const item = el('li', null, 'node');
      item.append(el('h4', node.title), el('span', labels[node.state] ?? node.state, 'badge'));
      if (node.depends_on.length) {
        item.append(el('p', `依赖：${node.depends_on.map(id => names.get(id) ?? id).join('、')}`, 'muted'));
      }
      if (node.action) item.append(el('p', `当前步骤：${actionLabels[node.action] ?? node.action}`, 'muted'));
      if (node.implementation?.length) {
        const code = el('details');
        const steps = node.implementation.map(step => typeof step === 'string' ? step : JSON.stringify(step));
        code.append(el('summary', '节点实现代码'), el('pre', steps.join('\n')));
        item.append(code);
      }
      for (const requirement of node.requires ?? []) {
        if (requirement.from_any?.length) item.append(el('p', `可替换来源：${requirement.from_any.map(id => names.get(id) ?? id).join(' / ')}`, 'muted'));
      }
      if (node.reason) item.append(el('p', node.reason));
      const safety = node.navigation_safety;
      if (safety && Object.hasOwn(navigationSafetyLabels, safety.state)) {
        const branch = el('ul', null, 'evidence');
        const trigger = safety.reason === 'low_health' ? '低生命值' : '高危生物';
        const threat = safety.threat ? `（${safety.threat}）` : '';
        branch.append(el('li', `避险：${trigger}${threat} → ${navigationSafetyLabels[safety.state]}`));
        item.append(branch);
      }
      const evidence = el('ul', null, 'evidence');
      for (const fact of node.evidence ?? []) {
        evidence.append(el('li', evidenceText(fact, milestoneTitles)));
      }
      if (evidence.childElementCount) item.append(evidence);
      if (!run.read_only && nodeControlStates.has(run.state) && !['verified', 'active'].includes(node.state)) {
        const row = el('div', null, 'controls');
        const data = {...base, node_id: node.id};
        if (['held', 'blocked', 'canceled'].includes(node.state)) {
          row.append(button('重试', {...data, action: 'retry'}));
        }
        if (node.state !== 'held') row.append(button('挂起', {...data, action: 'hold'}));
        if (node.state !== 'canceled') row.append(button('取消节点', {...data, action: 'cancel'}));
        row.append(button('重规划', {...data, action: 'replan'}));
        item.append(row);
      }
      graph.append(item);
    }
    card.append(el('h3', '实时流程图'));
    if (graph.childElementCount) {
      const diagram = el('div', null, 'flow-scroll');
      diagram.dataset.run = run.run_id;
      diagram.tabIndex = 0;
      diagram.setAttribute('role', 'region');
      diagram.setAttribute('aria-label', '任务依赖流程图，可横向滚动；文字详情见下方');
      diagram.append(drawFlow(run.nodes, labels, run.state === 'running'));
      card.append(diagram, el('p', '箭头指向依赖此步骤的节点。下方显示操作、失败原因和服务端证据。', 'muted'), graph);
    } else card.append(el('p', '尚未生成任务节点。', 'muted'));
    cards.append(card);
  }
  if (!cards.childElementCount) cards.append(el('p', '暂无运行记录。', 'notice'));
  runs.replaceChildren(cards);
  for (const view of runs.querySelectorAll('.flow-scroll')) {
    const previous = scroll.get(view.dataset.run);
    if (previous != null) view.scrollLeft = previous;
  }
  if (focusedControl) {
    const replacement = [...runs.querySelectorAll('button')].find(node => node.dataset.control === focusedControl);
    (replacement ?? refreshButton).focus({preventScroll: true});
  }
}

async function refresh() {
  if (pendingRefresh || busy) return;
  const request = bridge.apiGet('survival');
  pendingRefresh = request;
  try {
    const nextPanel = await request;
    if (pendingRefresh !== request) return;
    if (typeof nextPanel.goal !== 'string') throw new Error('生存任务接口版本不匹配。');
    if (JSON.stringify(nextPanel) !== JSON.stringify(panel)) {
      panel = nextPanel;
      render();
    }
    notice.textContent = panel.error || (panel.servers.length || panel.runs.some(run => run.read_only) ? '' : '等待支持生存任务的 Minecraft 单人存档连接。');
  } catch (error) {
    if (pendingRefresh === request) notice.textContent = `刷新失败：${error.message || error}`;
  } finally {
    if (pendingRefresh === request) pendingRefresh = null;
  }
}

async function control(data) {
  if (busy) return;
  busy = true;
  // A poll started before the change may return stale state after the POST.
  pendingRefresh = null;
  syncControls();
  actionError.textContent = '';
  try {
    const updated = await bridge.apiPost('survival/control', data);
    panel.runs = data.action === 'start' ? [updated, ...panel.runs] :
      panel.runs.map(run => run.run_id === updated.run_id ? updated : run);
    renderRuns();
  } catch (error) {
    actionError.textContent = `操作未确认：${error.message || error}`;
  } finally {
    busy = false;
    syncControls();
  }
  await refresh();
}

server.addEventListener('change', syncControls);
start.addEventListener('click', () => {
  const entry = selectedWorld();
  if (entry && !start.disabled) {
    control({action: 'start', server_id: entry.server_id, world_id: entry.world_id, goal: panel.goal});
  }
});
refreshButton.addEventListener('click', () => {
  actionError.textContent = '';
  refresh();
});
if (bridge) {
  try {
    await bridge.ready();
    refreshButton.disabled = false;
    await refresh();
    const timer = window.setInterval(refresh, 1000);
    window.addEventListener('pagehide', () => window.clearInterval(timer), {once: true});
  } catch (error) {
    notice.textContent = `无法连接 AstrBot 后台：${error.message || error}`;
  }
} else {
  notice.textContent = '请在支持插件视图的 AstrBot 后台打开此页。';
}
