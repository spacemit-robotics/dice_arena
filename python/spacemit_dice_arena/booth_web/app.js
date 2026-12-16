// Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
// SPDX-License-Identifier: Apache-2.0
'use strict';
const el = id => document.getElementById(id);
let action = '', timer, pending = false;
let shutdownToken = '';
const diceEntry = '/?start=dice';
const query = new URLSearchParams(location.search);
const quickEntry = query.get('start') === 'dice';
const waitingSince = Date.now();

async function request(path, data, signal) {
  const response = await fetch('/booth/' + path, data === undefined ? {cache:'no-store'} : {
    method:'POST', signal, headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || '操作未完成，请重新检查。');
  return payload;
}
function checked(id, good, name, missing) {
  el(id).textContent = good ? '✓ ' + name : missing;
  el(id).classList.toggle('ok', good);
}
function error(message) {
  el('error').textContent = message || '';
  el('error').hidden = !message;
}
function render(s) {
  clearTimeout(timer);
  for (const id of ['quick','prep','waiting','fault','playing','gate','audio','refresh','shutdown']) {
    el(id).hidden = true;
  }
  if (s.error) error(s.error);
  if (s.player && s.game && location.pathname === '/' && !query.has('mode')) {
    if (s.ready) { location.replace(quickEntry ? diceEntry : '/'); return; }
    el('waiting').hidden = false;
    if (Date.now() - waitingSince < 90000) {
      timer = setTimeout(refresh, 1300);
    } else {
      error('游戏加载时间较长，请重新连接或返回工作台检查服务。');
      el('retry').hidden = false;
    }
    return;
  }
  el('refresh').hidden = false;
  shutdownToken = s.shutdown_token || '';
  const shutdown = el('shutdown');
  shutdown.hidden = false;
  shutdown.disabled = Boolean(s.game || s.active || !shutdownToken);
  shutdown.title = s.game ? '请先停止接待，返回首页。'
    : s.active ? '请等设备操作结束后刷新状态。' : '';
  el('audio').hidden = false;
  el('audio').open = false;
  // Audio is optional. Never delay device checks while PipeWire is starting.
  sound(undefined, true);
  el('clear').checked = false;
  el('next').disabled = true;
  if (s.game || s.interrupted) {
    action = s.game ? 'stop' : 'recover';
    el(s.game ? 'playing' : 'fault').hidden = false;
    el('inspectFirst').hidden = !s.inspect_first;
    el('gate').hidden = !s.game && Boolean(s.inspect_first);
    el('next').textContent = s.game ? '停止接待，返回首页' : '确认空手，重新检查';
    if (!s.game) return;
  }

  el('quick').hidden = false;
  el('quickStatus').hidden = s.game;
  const start = el('start');
  start.disabled = false;
  if (s.game) {
    start.textContent = s.player ? '返回游戏' : '刷新游戏状态';
    start.onclick = s.player ? () => location.replace('/') : refresh;
    el('tip').textContent = s.player ? '游戏正在运行，返回后可继续体验。'
      : '游戏已在其他页面打开，请在原页面继续。';
    return;
  }

  el('prep').hidden = false;
  checked('quickHome', s.home, '已归位', '归位待检查');
  checked('quickCal', s.applied && s.calibrated, '标定已应用', '标定待确认');
  checked('quickTable', s.table, '桌面已登记', '桌面待登记');
  start.textContent = '开始游戏';
  start.onclick = quickStart;
  el('tip').textContent = s.active ? '设备正在使用，请在原页面完成操作后再开始游戏。'
    : '点击后自动检查设备。请确保相机已固定、未持杯、工作区内无人。';
}
async function refresh() {
  clearTimeout(timer);
  el('refresh').disabled = true;
  el('shutdown').disabled = true;
  el('retry').hidden = true;
  try {
    const state = await request('state');
    el('connection').textContent = '';
    render(state);
  } catch {
    el('connection').textContent = '暂时无法读取展台状态，请检查连接。';
    el('retry').hidden = false;
  } finally { el('refresh').disabled = false; }
}
async function quickStart() {
  if (pending) return;
  pending = true;
  clearTimeout(timer);
  error('');
  const button = el('start');
  const controller = new AbortController();
  const deadline = setTimeout(() => controller.abort(), 65000);
  button.disabled = true;
  button.textContent = '正在检查设备…';
  el('tip').textContent = '正在检查相机、机械臂和归位状态，请稍候。';
  el('connection').textContent = '';
  el('retry').hidden = true;
  el('prep').hidden = el('audio').hidden = el('refresh').hidden = el('shutdown').hidden = true;
  try {
    const {check} = await request('start', {}, controller.signal);
    if (!check) throw new Error('未收到设备检查结果，请重试。');
    for (;;) {
      await new Promise(resolve => setTimeout(resolve, 650));
      const progress = await request('check', {check}, controller.signal);
      if (progress.game) { location.replace(diceEntry); return; }
      if (!progress.checking) throw new Error('检查未完成，请重试。');
    }
  } catch (e) {
    const message = e.name === 'AbortError' || e instanceof TypeError
      ? '设备连接超时，请检查网络后重试。' : e.message;
    await refresh();
    error(message);
  } finally {
    clearTimeout(deadline);
    pending = false;
    button.disabled = false;
  }
}

async function change(path, data = {}) {
  if (pending) return;
  pending = true;
  el('refresh').disabled = el('next').disabled = true;
  error('');
  el('connection').textContent = '正在处理，请稍候…';
  try {
    await request(path, data);
    await refresh();
  } catch (e) {
    el('connection').textContent = '';
    el('clear').checked = false;
    el('next').disabled = true;
    el('retry').hidden = false;
    error(e.message);
  } finally {
    el('refresh').disabled = false;
    pending = false;
  }
}
el('shutdown').onclick = () => {
  if (!pending && !el('shutdown').disabled) el('shutdownDialog').showModal();
};
el('cancelShutdown').onclick = () => el('shutdownDialog').close();
el('confirmShutdown').onclick = async () => {
  if (pending || el('shutdown').disabled || !el('shutdownDialog').open) return;
  pending = true;
  el('shutdownDialog').close();
  el('shutdown').disabled = el('refresh').disabled = el('workspace').inert = true;
  el('shutdownLabel').textContent = '正在停止…';
  clearTimeout(timer);
  error('');
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 10000);
  try {
    const result = await request('shutdown', {confirmed:true, token:shutdownToken}, controller.signal);
    if (result.stopping !== true) throw new Error('未收到停止确认，请刷新状态。');
    el('workspace').hidden = el('refresh').hidden = el('shutdown').hidden = true;
    el('stopped').hidden = false;
  } catch (e) {
    el('shutdown').disabled = el('refresh').disabled = el('workspace').inert = false;
    el('shutdownLabel').textContent = '停止服务';
    error(e.name === 'AbortError' || e instanceof TypeError
      ? '未能确认服务是否已停止，请检查连接并刷新状态。' : e.message);
    pending = false;
  } finally { clearTimeout(timeout); }
};
el('clear').onchange = () => { el('next').disabled = !el('clear').checked; };
el('next').onclick = () => { if (el('clear').checked) change(action, {confirmed:true}); };
el('refresh').onclick = el('retry').onclick = () => { error(''); refresh(); };

let audioRequest = 0;
async function sound(data, summaryOnly = false) {
  const current = ++audioRequest;
  if (!summaryOnly) {
    el('audioInfo').textContent = '正在检查音频输出…';
    for (const id of ['test','output','volume','scan']) el(id).disabled = true;
  }
  try {
    const info = await request('audio', data);
    if (current !== audioRequest) return;
    const warning = !info.outputs.length ? '未检测到音箱'
      : info.selected == null ? '未选择音箱'
      : info.muted ? '音箱已静音' : info.volume === 0 ? '音量为零' : '';
    el('audioStatus').textContent = warning;
    if (summaryOnly) return;
    const output = el('output');
    output.replaceChildren(new Option('选择扬声器', ''));
    for (const device of info.outputs) output.add(new Option(device.label, device.id));
    output.value = info.selected ?? '';
    output.disabled = !info.outputs.length;
    el('volume').value = info.volume ?? 0;
    el('level').value = info.selected != null ? info.volume + '%' : '—';
    el('volume').disabled = el('test').disabled = info.selected == null;
    el('audioInfo').textContent = !info.outputs.length ? '请接好音箱后重新检测。仍可使用字幕和按键。'
      : info.selected == null ? '请选择音频输出，再点击试音。仍可使用字幕和按键。'
      : warning ? '请调高音量后试音。' : data?.test ? '测试音已发送，请确认能听到。' : '请点击试音确认音量。';
  } catch (e) {
    if (current !== audioRequest) return;
    el('audioStatus').textContent = '请检查音频输出';
    el('audioInfo').textContent = e.message;
  } finally {
    if (current === audioRequest && !summaryOnly) el('scan').disabled = false;
  }
}
el('audio').ontoggle = () => { if (el('audio').open) sound(); };
el('scan').onclick = () => sound();
el('output').onchange = e => { if (e.target.value) sound({output_id:Number(e.target.value)}); };
el('volume').oninput = e => { el('level').value = e.target.value + '%'; };
el('volume').onchange = e => sound({volume:Number(e.target.value)});
el('test').onclick = () => sound({test:true});
window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
refresh();
