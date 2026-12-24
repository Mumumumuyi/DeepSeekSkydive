# DeepSeek Skydive

Windows 桌面上的 AI 电脑操作助手：你说一句或打一句，它看着屏幕，替你点鼠标、敲键盘，做完为止。模型用 DeepSeek，语音识别在本机完成。

*A Windows computer-use agent driven by DeepSeek: it watches the screen and operates mouse and keyboard from typed or spoken requests. Docs are in Chinese.*

![界面预览](docs/preview.png)

> 这是独立的个人项目，与 OpenAI、DeepSeek 均无关联，也未获其认可。交互形式受 OpenAI Skydive 启发；代码、图标、图形和提示音均为本项目自制，不含其官方素材。

## 能做什么

- **边想边做**：模型每写完一行命令就立刻执行，不等整段回复。
- **随时插话**：执行中直接再说或再打一句，就能补充或纠正；说“停”立刻停下。
- **你一动鼠标它就让开**，等你停手再继续。
- **读取真实按钮**：通过 Windows UI Automation 拿到控件名称和位置，密集小字也点得准。
- **危险操作先问你**：点到发送、删除类按钮而你没明说时会先确认，付款每次都确认。
- **简单指令本地直接做**：“打开记事本”“向下滚动”这类话不经过模型。
- **实时语音**：边说边出字，说完再用带常用词表的模型复核整句。

## 运行

需要 Windows 10/11、Python 3.11 以上（开发环境是 3.14）和一个 [DeepSeek API key](https://platform.deepseek.com)。

```powershell
git clone https://github.com/Mumumumuyi/DeepSeekSkydive.git
cd DeepSeekSkydive
python -m pip install -r requirements.txt

setx DEEPSEEK_API_KEY "你的 key"     # 设完重新打开终端
python src\main.py                    # 或双击 run.cmd
```

- 左键点屏幕顶部的小花说话，右键点小花或按 `Ctrl+Alt+Space` 打字
- `Esc` 或 `Ctrl+Alt+End` 停止，`Ctrl+Alt+V` 开始说话
- 右键点输入胶囊可以打开设置、查看会话记录、退出

环境有问题时运行 `python tools\doctor.py`。

## 语音（可选）

不装也能用，会退回 Windows 自带的听写，但准确率差很多。

1. 按说明安装 [cc-voice](https://github.com/Mumumumuyi/cc-voice)，本项目复用它的运行环境和复核模型。
2. 下载流式识别模型（约 134MB，自动校验）：

```powershell
python tools\fetch_voice_model.py
```

经常听错的名字，加到 设置 → 语音 → 常用词。语音引擎大约占 1.5GB 内存。

## 隐私与费用

- 执行任务时，**屏幕截图会发送给你配置的模型接口**（默认 DeepSeek 官方）。屏幕上有密码、支付等内容时请不要使用。
- 声音在本机识别，不上传。
- API key 默认从环境变量读取，不写进文件。会话记录存在本机 `runs/`，可以在设置里关掉。
- 接口按用量收费。“提前问模型”会多用一些额度，可以在 设置 → 操控 里关闭。

它会真的操作你的电脑，模型也会犯错。请先在不重要的窗口里试用，并看着它做。

## 打包成 exe

```powershell
python -m pip install pyinstaller
build_exe.cmd        # 产物：dist\DeepSeekSkydive.exe
```

## 开发

```powershell
python -m unittest discover -s tests     # 单元测试，不动鼠标、不调用模型
```

`tests\e2e_*.py` 会**真实移动鼠标并调用模型**，运行前先腾出桌面。

| 文件 | 作用 |
|---|---|
| `src/ui.py` | 任务、语音、热键、托盘的调度 |
| `src/realtime.py` | 观察 → 决策 → 执行的主循环，打断与提前提问 |
| `src/llm.py` / `src/prompts.py` | DeepSeek 流式客户端 / 系统提示词 |
| `src/dsl.py` / `src/input_win.py` | 命令解析与执行 / 鼠标键盘注入 |
| `src/controls.py` | 读取窗口控件、风险判断 |
| `src/stream.py` | 连续截屏与画面变化检测 |
| `src/asr.py` / `assets/voice_runner.py` | 语音接入 / 独立的识别进程 |
| `src/glass_hud.py` / `src/gl_surface.py` | 玻璃界面 / GPU 渲染 |
| `skills/*.md` | 针对具体应用的操作提示，可以自己加 |

全部配置项及说明见 `src/config.py`。

## 许可证

[AGPL-3.0](LICENSE)。语音模型不随仓库分发：X-ASR 为 Apache-2.0，silero-vad 为 MIT。

Skydive、OpenAI、DeepSeek 等名称归各自权利人所有，此处仅用于说明。
