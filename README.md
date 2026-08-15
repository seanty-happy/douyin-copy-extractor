# 抖音文案提取

独立小工具：粘贴抖音分享文案或短链，提取发布文案，并用阿里百炼转写口播。

项目路径：`C:\Life\Study\Self-built project\douyin-copy-extractor`

## 第一次使用

1. 双击 `安装依赖.bat`
2. 如果还没有 Key，把 `.env.example` 复制为 `.env`，填入百炼 API Key：https://bailian.console.aliyun.com/
3. 双击 `启动UI.bat`，浏览器会打开 http://127.0.0.1:8765/

页面里也可以直接保存 API Key。建议安装 [FFmpeg](https://ffmpeg.org/)，口播转写更稳。

## 日常使用

双击 `启动UI.bat`，把抖音分享内容贴进去，点「开始提取」。

也可以只贴短链：

```text
https://v.douyin.com/xxxxxx/
```

## 命令行

```powershell
cd "C:\Life\Study\Self-built project\douyin-copy-extractor"
.\.venv\Scripts\python.exe extract.py "https://v.douyin.com/xxxxxx/"
.\.venv\Scripts\python.exe extract.py --no-asr "https://v.douyin.com/xxxxxx/"
```

MSYS2 Python 的虚拟环境可执行文件在 `.venv\bin\`。

## 会得到什么

- **发布文案**：作者写在视频下面的描述
- **口播转写**：百炼语音识别出的说话内容
- **整理文案**：把口播整理成可读正文

结果可在页面里复制，或保存到 `output\`。
