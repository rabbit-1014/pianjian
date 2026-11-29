import { initThemes, setTheme, getCharacterForState } from '../build/claude-pet/src/themes.js';
import { STATE_IDLE, TOOL_STATES, STATE_SUCCESS, STATE_ERROR, STATE_NOTIFICATION } from '../build/claude-pet/src/states.js';
import { deriveView, friendlyError, skinPose } from './view-state.mjs';

const $ = (id) => document.getElementById(id);
const isPanel = new URLSearchParams(window.location.search).get('panel') === '1';
document.body.dataset.view = isPanel ? 'panel' : 'pet';
$('pet-view').hidden = isPanel;
$('panel-view').hidden = !isPanel;
document.title = isPanel ? '视频助手 · 新建任务' : '视频助手桌宠';
const api = window.videoAssistant;
const animations = { idle:STATE_IDLE, read:TOOL_STATES.Read, write:TOOL_STATES.Write, success:STATE_SUCCESS, error:STATE_ERROR, notification:STATE_NOTIFICATION };
const nativeCommands = new Set(['show_panel', 'hide_panel', 'mark_seen', 'panel_height', 'pet_height', 'begin_drag', 'drag_pet', 'end_drag', 'pet_hit', 'quit']);
let snapshot = { connected:false, connecting:false, task:null, status:{state:'idle', result_id:null, can_cancel:false, partial:false, gaps:[]}, busy:false, submission_unknown:false, error:null };
let commandPending = false;
let localUnknown = false;
let localError = '';
let boundTaskId = null;
let activityExpanded = true;
let toolsPinned = false;
let lastActivityKey = '';
let localSkin = null;
let lastPanelHeight = 0;
let lastPetHeight = 230;
let resizing = false;
let resizeAgain = false;
const characters = new Map();

function parseInput(input) {
  for (const candidate of input.matchAll(/https?:\/\/[^\s\u3000-\u9fff<>"“”]+/gi)) {
    const source = candidate[0].replace(/[.,!?;:，。！？；：)）\]】]+$/, '');
    try {
      const url = new URL(source), host = url.hostname.toLowerCase();
      const pages = url.searchParams.getAll('p');
      const validPage = pages.length === 0 || (pages.length === 1 && /^[1-9][0-9]{0,4}$/.test(pages[0]));
      const video = url.protocol === 'https:' && ['bilibili.com', 'www.bilibili.com'].includes(host)
        && /^\/video\/BV[0-9A-Za-z]{10}\/?$/.test(url.pathname) && validPage;
      const share = url.protocol === 'https:' && host === 'b23.tv' && /^\/[A-Za-z0-9_-]+\/?$/.test(url.pathname);
      if (!url.username && !url.password && !url.port && (video || share)) return { source, user_request:input.slice(0, candidate.index) + input.slice(candidate.index + source.length) };
    } catch { /* Try the next link. */ }
  }
  const videoId = /\bBV[0-9A-Za-z]{10}\b/.exec(input);
  if (videoId && !/https?:\/\//i.test(input)) {
    return { source:videoId[0], user_request:input.slice(0, videoId.index) + input.slice(videoId.index + videoId[0].length) };
  }
  return { source:'', user_request:input };
}
function readDraft() {
  return { ...parseInput($('task-input').value), allow_local_audio_read:true, allow_model_text:true };
}
function clearDraft() { $('task-input').value = ''; }
function currentView() {
  return deriveView({ ...snapshot, submission_unknown:snapshot.submission_unknown || localUnknown }, readDraft(), commandPending);
}
function activityState() {
  const view = currentView();
  const unread = snapshot.overlay?.unread === true;
  // A retained result is not a ready notification while access or user input is blocked.
  const canCelebrate = !snapshot.overlay || (unread && snapshot.overlay.activity === 'ready');
  const presentation = !canCelebrate && view.animation === 'success' ? 'idle' : view.animation;
  const pose = !canCelebrate && skinPose(snapshot) === 'complete' ? 'idle' : skinPose(snapshot);
  return { ...view, unread, presentation, pose, active:view.hasTask || view.unknown || snapshot.busy || snapshot.connecting || !snapshot.connected || Boolean(localError || snapshot.error) };
}
function renderCharacter(element, state, pose) {
  const character = localSkin?.images?.[pose] ? { type:'image', content:localSkin.images[pose] } : getCharacterForState(state);
  const key = `${localSkin ? pose : state.animClass}:${character.type}:${character.content}`;
  if (characters.get(element.id) === key) return;
  characters.set(element.id, key);
  element.className = localSkin?.images?.[pose] ? 'recorded-motion' : state.animClass;
  if (character.type === 'image') {
    const image = document.createElement('img'); image.src = character.content; image.alt = ''; image.draggable = false;
    element.replaceChildren(image);
  } else element.textContent = character.content;
}
function activityDetail(view, error) {
  if (view.unknown) return '提交状态未确认，可重查或打开工作台；不会自动重发';
  if (error) return error;
  if (view.gaps.length) {
    const gap = view.gaps.find((item) => typeof item?.description === 'string');
    return gap ? gap.description : '还有未完成的部分。';
  }
  return '';
}
function render() {
  const view = activityState();
  const setup = snapshot.error === 'model_setup_required';
  const error = localError || (snapshot.error ? friendlyError(snapshot.error) : '');
  const newAllowed = (!view.hasTask && !view.unknown && !snapshot.busy) || view.canNew;
  document.body.dataset.pose = view.pose;
  document.body.dataset.tools = toolsPinned ? 'yes' : 'no';
  $('pet-task-button').disabled = commandPending || snapshot.connecting || !newAllowed;
  $('pet-task-button').title = newAllowed ? '新建任务' : '先查看当前活动';
  $('hide-activity').setAttribute('aria-expanded', String(activityExpanded));
  $('hide-activity').setAttribute('aria-label', activityExpanded ? '收起任务操作' : '展开任务操作');
  $('hide-activity').title = activityExpanded ? '收起' : '展开';
  $('hide-activity').textContent = activityExpanded ? '−' : '+';
  $('activity-body').hidden = !activityExpanded;
  $('pet-platform').hidden = !view.active && snapshot.connected;
  $('activity-card').hidden = !view.active;
  $('activity-card').dataset.tone = error ? 'warning' : view.tone;
  $('activity-card').dataset.simple = snapshot.busy && !view.unknown && !error && ['queued','extracting','building','running'].includes(snapshot.status?.state) ? 'yes' : 'no';
  $('status-text').textContent = setup ? '连接 DeepSeek' : view.label;
  $('activity-detail').textContent = activityDetail(view, error);
  $('activity-detail').hidden = !$('activity-detail').textContent;
  $('open-result-button').hidden = !view.canOpen;
  $('open-result-button').disabled = commandPending;
  $('refresh-button').hidden = !(view.hasTask || view.unknown) || (view.canOpen && !error && snapshot.status?.state === 'available');
  $('refresh-button').disabled = !view.canRefresh;
  $('cancel-button').hidden = !view.canCancel;
  $('cancel-button').disabled = commandPending;
  $('connect-button').hidden = snapshot.connected || snapshot.connecting;
  $('connect-button').disabled = commandPending;
  $('connect-button').textContent = setup ? '去设置' : '重新连接';
  $('activity-platform').hidden = !view.unknown && !error && snapshot.connected && !(view.hasTask && !view.canOpen && !snapshot.busy);
  renderCharacter($('emoji'), animations[view.presentation] || STATE_IDLE, view.pose);
  renderCharacter($('panel-character'), STATE_IDLE, 'idle');
  $('connection-bar').hidden = snapshot.connected;
  $('connection-label').textContent = setup ? '连接 DeepSeek' : snapshot.connecting ? '正在连接' : '尚未连接';
  $('composer-connect').hidden = snapshot.connecting;
  $('composer-connect').disabled = commandPending;
  $('composer-connect').textContent = setup ? '去设置' : '重新连接';
  $('error-message').hidden = !error;
  $('error-message').textContent = error;
  const blocked = view.hasTask || view.unknown || snapshot.busy;
  $('task-form').hidden = blocked;
  $('composer-blocked').hidden = !blocked;
  $('task-input').disabled = view.formLocked;
  $('start-button').disabled = view.formLocked || !snapshot.connected;
  requestPanelHeight();
  requestPetHeight();
}
function receive(next) {
  if (!next || typeof next !== 'object' || typeof next.connected !== 'boolean') return;
  const nextId = next.task?.request_id || null;
  if (nextId !== boundTaskId) {
    clearDraft(); boundTaskId = nextId;
  }
  if (!next.submission_unknown && (next.task?.flow_id && next.task?.notes_job_id || !next.task && next.connected && !next.busy)) localUnknown = false;
  const activityKey = `${nextId}:${next.status?.state}:${next.submission_unknown}:${next.busy}:${next.connected}:${next.connecting}:${next.error || ''}`;
  if (!isPanel && activityKey !== lastActivityKey) activityExpanded = true;
  lastActivityKey = activityKey;
  snapshot = next;
  render();
}
async function command(name, payload = {}, block = !nativeCommands.has(name)) {
  if (!api?.command) { localError = '桌宠还没有连接到本机程序，请重新打开桌宠。'; render(); return null; }
  if (block && commandPending) return null;
  if (block) { commandPending = true; localError = ''; render(); }
  try {
    const next = await api.command(name, payload);
    if (!['pet_hit','begin_drag','drag_pet','end_drag','panel_height','pet_height'].includes(name)) receive(next);
    return next;
  } catch (error) {
    if (name === 'submit') localUnknown = true;
    if (!['panel_height','pet_height','begin_drag','drag_pet','end_drag','pet_hit','mark_seen'].includes(name)) {
      localError = friendlyError(name === 'submit' ? 'submission_unknown' : error);
      if (!isPanel) activityExpanded = true;
    }
    return null;
  } finally { if (block) commandPending = false; if (!['panel_height','pet_height','begin_drag','drag_pet','end_drag','pet_hit'].includes(name)) render(); }
}
function requestPetHeight() {
  if (isPanel || !api?.command) return;
  const simple = $('activity-card').dataset.simple === 'yes';
  const height = activityState().active ? (simple ? 280 : activityExpanded ? 320 : 260) : 230;
  if (height === lastPetHeight) return;
  lastPetHeight = height;
  // Native resizing preserves the character's screen position; ignore the returned snapshot.
  api.command('pet_height', { height }).catch(() => {});
}
function requestPanelHeight() {
  if (!isPanel || !api?.command) return;
  const height = Math.max(64, Math.min(540, Math.ceil($('panel-view').getBoundingClientRect().height)));
  if (height === lastPanelHeight) return;
  if (resizing) { resizeAgain = true; return; }
  lastPanelHeight = height; resizing = true;
  // Size updates never occupy the business command lock.
  api.command('panel_height', { height }).catch(() => {}).finally(() => {
    resizing = false;
    if (resizeAgain) { resizeAgain = false; requestPanelHeight(); }
  });
}
function showActivity() { activityExpanded = true; render(); command('mark_seen'); }
function hideActivity() { activityExpanded = false; toolsPinned = false; render(); command('mark_seen'); }
async function newTask() {
  const view = currentView();
  if (view.unknown || snapshot.busy || commandPending) { showActivity(); return; }
  if (view.hasTask) {
    if (!view.canNew) { showActivity(); return; }
    const next = await command('new_task');
    if (!next || next.task || next.submission_unknown || next.busy) return;
  }
  activityExpanded = false; toolsPinned = false; render();
  await command('show_panel');
}
$('task-input').addEventListener('input', event => {
  if (isPanel) api?.storeComposerDraft?.(event.target.value);
  localError = '';
  render();
});
$('task-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (currentView().formLocked || !snapshot.connected) return;
  const draft = readDraft();
  if (!draft.source) localError = '请粘贴 B 站视频链接。';
  else if (!draft.user_request.trim()) localError = '请写下你的要求。';
  else if (draft.user_request.trim().length > 4000) localError = '要求请控制在 4000 字以内。';
  else {
    const next = await command('submit', draft);
    if (next?.task || next?.busy || next?.submission_unknown || localUnknown) await command('hide_panel');
  }
  render();
});
$('pet-task-button').addEventListener('click', newTask);
$('hide-activity').addEventListener('click', () => activityExpanded ? hideActivity() : showActivity());
$('hide-panel').addEventListener('click', () => command('hide_panel'));
$('compact-close').addEventListener('click', () => command('hide_panel'));
$('return-to-pet').addEventListener('click', () => command('hide_panel'));
for (const id of ['connect-button','composer-connect']) $(id).addEventListener('click', () => command(snapshot.error === 'model_setup_required' ? 'open_platform' : 'connect'));
$('refresh-button').addEventListener('click', () => { if (currentView().canRefresh) command('refresh'); });
$('cancel-button').addEventListener('click', () => { if (currentView().canCancel) command('cancel'); });
$('open-result-button').addEventListener('click', async () => {
  if (!currentView().canOpen) return;
  const next = await command('show_result');
  if (next) hideActivity();
});
for (const id of ['open-platform','pet-platform','activity-platform']) $(id).addEventListener('click', () => command('open_platform'));
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') { if (isPanel) command('hide_panel'); else hideActivity(); }
  if (isPanel && event.target === $('task-input') && event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing) {
    event.preventDefault();
    $('task-form').requestSubmit();
  }
});

// Screen coordinates remain stable while the native window moves under the cursor.
let pointer = null;
let dragReady = null;
let dragInFlight = Promise.resolve();
let dragSending = false;
let latestDrag = null;
function sendDrag() {
  if (dragSending || !latestDrag || !pointer?.dragging) return;
  const coordinates = latestDrag; latestDrag = null; dragSending = true;
  dragInFlight = Promise.resolve(dragReady).then(() => command('drag_pet', coordinates)).finally(() => { dragSending = false; sendDrag(); });
}
let hitFrame = null;
let lastMouse = null;
let lastHit = null;
const hitCanvas = !isPanel ? document.createElement('canvas') : null;
const hitContext = hitCanvas?.getContext('2d', { willReadFrequently:true });
if (hitCanvas) { hitCanvas.width = 176; hitCanvas.height = 176; }
function inside(rect, x, y) { return x >= rect.left && x < rect.right && y >= rect.top && y < rect.bottom; }
function characterHit(x, y) {
  const bounds = $('emoji').getBoundingClientRect();
  if (!inside(bounds, x, y)) return false;
  const image = $('emoji').querySelector('img');
  if (!image) {
    // Text emoji fallback: its visible glyph occupies the center of the character box.
    return Math.pow((x - bounds.left - bounds.width / 2) / (bounds.width * .32), 2)
      + Math.pow((y - bounds.top - bounds.height / 2) / (bounds.height * .36), 2) <= 1;
  }
  if (!hitContext || !image.complete || !image.naturalWidth) return false;
  try {
    hitContext.clearRect(0, 0, 176, 176);
    const scale = Math.min(176 / image.naturalWidth, 176 / image.naturalHeight);
    const width = image.naturalWidth * scale, height = image.naturalHeight * scale;
    hitContext.drawImage(image, (176 - width) / 2, (176 - height) / 2, width, height);
    const px = Math.max(0, Math.min(175, Math.floor((x - bounds.left) / bounds.width * 176)));
    const py = Math.max(0, Math.min(175, Math.floor((y - bounds.top) / bounds.height * 176)));
    return hitContext.getImageData(px, py, 1, 1).data[3] > 16;
  } catch { return false; }
}
function controlHit(id, x, y) {
  const element = $(id), style = getComputedStyle(element);
  return !element.hidden && style.visibility !== 'hidden' && Number(style.opacity) > .01
    && inside(element.getBoundingClientRect(), x, y);
}
function updateHit(interactive) {
  if (isPanel || interactive === lastHit) return;
  lastHit = interactive;
  // Pointer routing is native and independent of a pending business operation.
  api?.command?.('pet_hit', { interactive }).catch(() => { lastHit = null; });
}
function sampleHit() {
  hitFrame = null;
  if (!lastMouse) return;
  const { x, y } = lastMouse;
  const interactive = Boolean(pointer || controlHit('activity-card', x, y) || controlHit('pet-toolbar', x, y) || characterHit(x, y));
  document.body.dataset.hoverPet = interactive ? 'yes' : 'no';
  updateHit(interactive);
}
if (!isPanel) {
  document.addEventListener('mousemove', (event) => {
    lastMouse = { x:event.clientX, y:event.clientY };
    if (hitFrame === null) hitFrame = requestAnimationFrame(sampleHit);
  });
  document.addEventListener('mouseleave', () => { if (!pointer) { lastMouse = null; document.body.dataset.hoverPet = 'no'; updateHit(false); } });
  $('character-area').addEventListener('pointerdown', (event) => {
    if (event.button !== 0 || !characterHit(event.clientX, event.clientY)) return;
    pointer = { id:event.pointerId, x:event.screenX, y:event.screenY, dragging:false };
    updateHit(true);
    $('character-area').setPointerCapture(event.pointerId);
  });
  $('character-area').addEventListener('pointermove', (event) => {
    if (!pointer || pointer.id !== event.pointerId) return;
    if (!pointer.dragging && Math.hypot(event.screenX - pointer.x, event.screenY - pointer.y) >= 5) {
      pointer.dragging = true; document.body.dataset.dragging = 'yes';
      dragReady = command('begin_drag', { x:pointer.x, y:pointer.y });
    }
    if (pointer.dragging) { latestDrag = { x:event.screenX, y:event.screenY }; sendDrag(); }
  });
  async function finishPointer(event, canceled = false) {
    if (!pointer || pointer.id !== event.pointerId) return;
    const dragged = pointer.dragging;
    const coordinates = { x:event.screenX, y:event.screenY };
    pointer = null; latestDrag = null; document.body.dataset.dragging = 'no';
    if ($('character-area').hasPointerCapture(event.pointerId)) $('character-area').releasePointerCapture(event.pointerId);
    if (dragged) {
      await dragReady; await dragInFlight;
      if (!canceled) await command('drag_pet', coordinates);
      await command('end_drag');
    } else if (!canceled) { toolsPinned = !toolsPinned; render(); }
    sampleHit();
  }
  $('character-area').addEventListener('pointerup', (event) => finishPointer(event));
  $('character-area').addEventListener('pointercancel', (event) => finishPointer(event, true));
  $('character-area').addEventListener('lostpointercapture', (event) => { if (pointer?.id === event.pointerId) finishPointer(event, true); });
  $('character-area').addEventListener('keydown', (event) => {
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); toolsPinned = true; render(); $('pet-task-button').focus(); }
  });
}

render();
const unsubscribe = api?.onState?.(receive);
const unsubscribeReveal = !isPanel ? api?.onRevealActivity?.(showActivity) : null;
const unsubscribeComposer = isPanel ? api?.onComposerOpen?.(draft=>{
  if (typeof draft === 'string' && !snapshot.task && !snapshot.busy && !snapshot.submission_unknown && !localUnknown) $('task-input').value = draft;
  localError='';render();$('task-input').focus();
}) : null;
window.addEventListener('beforeunload', () => {
  if (typeof unsubscribe === 'function') unsubscribe();
  if (typeof unsubscribeReveal === 'function') unsubscribeReveal();
  if (typeof unsubscribeComposer === 'function') unsubscribeComposer();
}, { once:true });
if (isPanel && typeof ResizeObserver !== 'undefined') new ResizeObserver(requestPanelHeight).observe($('panel-view'));
await initThemes();
await setTheme('cat');
try { localSkin = await window.__TAURI__.core.invoke('get_local_character_pack'); }
catch { /* The original licensed theme remains usable without a local pack. */ }
document.body.dataset.localSkin = localSkin ? 'yes' : 'no';
characters.clear();
render();
await command('snapshot', {}, false);
