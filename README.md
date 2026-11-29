# 视频助手 · VideoActionAgent

把 B 站视频链接和你的要求交给视频助手。它读取视频声音，按任务整理笔记、回答问题或生成操作清单。成果可以编辑、追问，也可以下载为 Markdown。

## 看一条真实任务

给定一段剪映教程，要求把三种加字幕方法整理成能照着做的清单，保留适用条件、操作顺序和原视频时间链接。视频助手选用了步骤提取方法，产出了一份可编辑、可下载的清单。

**[查看真实案例](examples/jianying-subtitles/README.md) · [查看生成的 Markdown](examples/jianying-subtitles/output.md)**

## 从源码体验

开发环境使用 Windows、PowerShell 7、Python 3.12、Node.js 和 pnpm。[运行说明](docs/run.md)

想验证工作流程，可以在仓库根目录运行下列命令。脚本会安装依赖、构建阅读器，并用固定的音频转写和模型响应运行真实任务接口，验证生成、编辑、追问和下载。验证过程无需模型密钥。

```powershell
pwsh -File scripts/verify-demo.ps1
```

处理实际视频时，在本机工作台配置自己的 DeepSeek 密钥，并提供硅基流动转写凭据及 FFmpeg。模型费用按各自服务的账户和实际用量结算。[运行说明](docs/run.md)

## 工程结构

| 模块 | 位置 |
|---|---|
| B 站音频获取、来源校验和云转写 | [`desktop/backend/app/video_action_agent`](desktop/backend/app/video_action_agent) |
| 任务处理、生成及连续工作 | [`desktop/backend/app/purpose_app.py`](desktop/backend/app/purpose_app.py) |
| 系统方法与按任务选择的内容 Skill | [`video_methods`](desktop/backend/app/video_methods) · [`task_skills`](desktop/backend/app/task_skills) |
| 阅读、编辑和下载 | [`desktop/reader-src`](desktop/reader-src) |
| Windows 应用与桌宠宿主 | [`desktop/electron`](desktop/electron) · [`desktop/renderer`](desktop/renderer) |

本仓库是 0.1.7 源码首发。当前真实任务使用视频声音转写进行处理，用户资料保存在本机。项目代码采用 [GPL-3.0-or-later](LICENSE)。BiliNote、Claude Pet、第三方方法及依赖的原有许可和来源说明随相应源码保留。[第三方声明](desktop/THIRD_PARTY_NOTICES.md)
