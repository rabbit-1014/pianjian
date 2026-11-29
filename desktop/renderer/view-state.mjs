const TERMINAL = new Set([
  'available', 'partial', 'needs_clarification', 'unsupported',
  'failed', 'canceled', 'interrupted', 'rejected',
]);

export function skinPose(snapshot = {}) {
  if (!snapshot.task || snapshot.submission_unknown) return 'idle';
  const status=snapshot.status || {};
  if(status.state==='available' && status.result_id && !status.partial) return 'complete';
  if(['queued','extracting','building','running','cancel_requested'].includes(status.state)) return 'processing';
  return 'idle';
}
const LABELS = {
  queued: '这次任务已排队',
  extracting: '正在读取视频',
  building: '正在整理你的答复',
  running: '正在整理你的答复',
  cancel_requested: '正在取消这次任务',
  available: '已完成',
  partial: '已保存部分成果，还有缺口',
  needs_clarification: '已有答复，还需要你确认',
  unsupported: '这次要求暂时无法完成',
  failed: '这次处理没有成功',
  canceled: '这次任务已取消',
  interrupted: '处理已中断',
  unknown: '任务状态还未确认',
  submitting: '正在提交这次任务',
  pending: '正在提交这次任务',
  rejected: '任务未提交，请调整链接或要求后重新开始',
};

/** Pure UI decisions. Task identity and admission remain owned by the main process. */
export function deriveView(snapshot = {}, draft = {}, commandPending = false) {
  const status = snapshot.status || {};
  const hasTask = Boolean(snapshot.task);
  const unknown = snapshot.submission_unknown === true;
  const working = snapshot.busy === true;
  const connected = snapshot.connected === true;
  const connecting = snapshot.connecting === true;
  const state = status.state || 'idle';
  const gaps = Array.isArray(status.gaps) ? status.gaps : [];
  const limited = status.partial === true || ['partial', 'needs_clarification', 'unsupported'].includes(state);
  const formLocked = hasTask || working || connecting || unknown || commandPending;
  const filled = typeof draft.source === 'string' && draft.source.trim().length > 0
    && typeof draft.user_request === 'string' && draft.user_request.trim().length > 0
    && draft.user_request.trim().length <= 4000;
  const permitted = draft.allow_local_audio_read === true && draft.allow_model_text === true;

  let label = hasTask ? (LABELS[state] || LABELS.unknown) : '点击新建任务';
  let animation = 'idle';
  let tone = 'neutral';
  let help = hasTask ? '可以收起窗口，处理将在后台继续。' : '填写视频链接和本次要求。';
  if (connecting) {
    label = '正在连接本机服务';
    animation = 'read';
  } else if (unknown) {
    label = '这次提交是否成功还未确认';
    help = '请先保留这次任务并查看状态。确认前不会再次提交，也不能新建任务。';
    animation = 'notification';
    tone = 'warning';
  } else if (hasTask || working) {
    if (limited) {
      animation = 'notification';
      tone = 'warning';
      help = '请先看看下面的缺口，再打开已有答复核对。';
    } else if (state === 'available') {
      animation = 'success';
      tone = 'success';
      help = '保存成功不代表内容已逐项核对。请到工作台查看和继续处理。';
    } else if (['failed', 'interrupted', 'rejected'].includes(state)) {
      animation = 'error';
      tone = 'warning';
      help = '已有记录会保留；这里不会自动重新提交任务。';
    } else if (state === 'extracting' || state === 'queued') {
      animation = 'read';
    } else if (['building', 'running'].includes(state)) {
      animation = 'write';
    } else if (state !== 'canceled') {
      animation = 'notification';
      if (!hasTask) label = '正在提交这次任务';
    }
  } else if (!connected) {
    label = '尚未连接本机服务';
    help = '连接后即可提交视频任务。';
  }
  if (limited && state === 'available' && !unknown) label = LABELS.partial;

  return {
    hasTask, unknown, formLocked, label, help, animation, tone, gaps,
    canSubmit: connected && !formLocked && filled && permitted,
    canNew: hasTask && TERMINAL.has(state) && !working && !connecting && !unknown && !commandPending,
    canCancel: hasTask && connected && status.can_cancel === true && !unknown && !commandPending,
    canOpen: connected && hasTask && Boolean(status.result_id) && TERMINAL.has(state)
      && !unknown && !commandPending,
    canRefresh: connected && !connecting && !commandPending && (hasTask || unknown),
    petButton: hasTask || unknown || working ? '查看任务' : '新建任务',
  };
}

export function friendlyError(error) {
  const message = typeof error === 'string' ? error : (error?.code || error?.message || '');
  const failures = {
    intake_failed:'读取视频内容时失败，具体原因暂未确定。可打开工作台查看这次记录。',
    platform_request_failed:'读取视频信息或音轨时请求未成功，具体原因暂未确定。',
    identity_stream_cid_mismatch:'视频音轨的来源校验未通过，本次没有继续处理。',
    audio_stream_unavailable:'暂未获取到可用音轨，本次没有继续处理。',
    speech_key_missing:'暂时无法完成语音转写，请稍后重试。',
    speech_auth_failed:'暂时无法完成语音转写，请稍后重试。',
    speech_balance_insufficient:'暂时无法完成语音转写，请稍后重试。',
    speech_rate_limited:'语音转写服务繁忙，请稍后重试。',
    speech_service_unavailable:'暂时无法完成语音转写，请稍后重试。',
    transcription_timeout:'语音转写超时，请重试。',
    model_auth_failed:'DeepSeek 密钥不可用，请在设置中更新。',
    model_balance_insufficient:'DeepSeek 余额不足，补充后重试。',
    model_rate_limited:'DeepSeek 请求过多，请稍后再试。',
    processing_failed:'这次处理未成功，具体原因暂未确定。可打开工作台查看这次记录。',
  };
  if (Object.hasOwn(failures, message)) return failures[message];
  if (message === 'flow_not_found') return '未找到这次任务，可以重新提交。';
  if (/submission_unknown/.test(message)) return '这次提交是否成功还未确认。请保留任务，先查看状态。';
  if (message === 'model_setup_required') return '';
  if (message === 'platform_runtime_not_verified') return '本地处理组件正在准备，请稍后再试。';
  if (/invalid_flow_request|invalid_request|invalid_source/.test(message)) return '请检查视频链接，并写下这次希望解决的事。';
  if (/flow_busy|outputs_busy|task_busy|task_active/.test(message)) return '已有任务正在处理，请先查看当前任务。';
  if (/state_restore_failed/.test(message)) return '本地任务记录无法读取，暂不能新建任务。';
  if (/result_too_large|response_too_large/.test(message)) return '内容太长，打开工作台查看。';
  if (/result_unavailable|output_not_ready|result_changed/.test(message)) return '暂时无法显示答复，请重新查看状态或打开工作台。';
  if (/session|authentication|unavailable|ECONNREFUSED|backend/.test(message)) return '暂时没有连接上本机服务，可以重新连接。';
  if (/launcher/.test(message)) return '工作台暂时没有打开，请稍后再试。';
  return '刚才的操作没有确认成功，请先查看任务状态。';
}
