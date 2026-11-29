'use strict';
const code = new URLSearchParams(location.search).get('error');
if (code) {
  const messages = {
    'resource_missing:python': '应用的本机运行组件缺失。请重新安装完整版本；已保存的个人资料无需删除。',
    'resource_missing:service': '应用的工作台组件缺失。请重新安装完整版本。',
    'resource_missing:reader': '应用的阅读页面缺失。请重新安装完整版本。',
    backend_start_timeout: '本机工作台启动超时。请关闭应用后重新打开。',
    backend_exited: '本机工作台已停止。请关闭应用后重新打开；未确认完成的任务请先核对状态。',
    backend_start_failed: '本机工作台未能启动。请关闭应用后重新打开，若仍失败请重新安装完整版本。',
    backend_invalid_url: '本机工作台返回了无效地址。请重新安装完整版本。',
    backend_invalid_readiness: '本机工作台启动信息异常。请重新安装完整版本。',
  };
  document.getElementById('title').textContent = '视频助手未能就绪';
  document.getElementById('detail').textContent = messages[code] || messages.backend_start_failed;
  document.getElementById('help').textContent = '已保存的资料保留在个人应用目录。重新打开应用不会自动重发任务。';
}
