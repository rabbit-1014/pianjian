# 从源码运行片笺

## 环境

- Windows x64，PowerShell 7。
- Python 3.12。以下命令使用 `uv` 管理隔离的 Python 环境。
- Node.js 22 或更新版本、pnpm 9.15.9。使用仓库内的锁定依赖构建阅读器。
- 处理真实视频时，需要能在命令行运行的 `ffmpeg.exe`，以及自己的 DeepSeek 和硅基流动凭据。

## 无密钥演示

在仓库根目录执行下列命令。第一次安装依赖需要网络，业务请求使用固定样本和模型响应。运行结果包含模型按要求选择方法、任务提交与保存、编辑、追问及 Markdown 下载的断言。

```powershell
pwsh -File scripts/verify-demo.ps1
```

实际生成的公开案例可直接在 GitHub 阅读。[剪映字幕操作清单案例](../examples/jianying-subtitles/README.md)

## 打开本机工作台

完成演示构建后，在仓库根目录执行下列命令准备音频读取环境。后端与音频读取使用独立的 Python 环境，分别保留已验证的依赖版本。

```powershell
uv venv --python 3.12 .venv-media
uv pip install --python .venv-media\Scripts\python.exe -r requirements-media.txt
$env:VAA_MEDIA_PYTHON_EXECUTABLE = (Resolve-Path '.venv-media\Scripts\python.exe').Path
$env:VAA_FFMPEG = (Get-Command ffmpeg.exe -CommandType Application | Select-Object -First 1).Source
$env:VAA_SILICONFLOW_API_KEY = Read-Host '请输入硅基流动 API Key' -MaskInput
try {
    & .\.venv\Scripts\python.exe -B -X utf8 desktop\backend\desktop_service.py --data-dir .local\data --reader-dir desktop\reader --port 0
} finally {
    Remove-Item Env:VAA_SILICONFLOW_API_KEY -ErrorAction SilentlyContinue
}
```

1. 打开终端输出中 `base_url` 的本机地址。
2. 首次配置自己的 DeepSeek API Key，保存后进入工作台。
3. 粘贴可正常访问的 B 站视频链接，填写想得到的结果，点击「开始处理」。生成完毕可在「我的内容」打开、编辑、追问或下载。
4. 在终端按 `Ctrl+C` 停止。源码运行的数据位于仓库的 `.local/data`。

这条开发入口使用产品自身的本机后台及阅读器。Windows 桌面宿主与桌宠的源码在 `desktop/electron` 和 `desktop/renderer`，需要另行准备 Electron 与桌面运行时资源。
