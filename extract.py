#!/usr/bin/env python3
"""从抖音分享文案提取发布文案，并用阿里百炼转写口播。"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import requests

MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 "
    "Mobile/15E148 Safari/604.1"
)
URL_RE = re.compile(
    r"https?://(?:v\.douyin\.com|www\.douyin\.com|www\.iesdouyin\.com)/[^\s]+",
    re.IGNORECASE,
)
AWEME_ID_RE = re.compile(r"/(?:video|note|share/video|share/note)/(\d+)")
ROUTER_DATA_RE = re.compile(
    r"window\._ROUTER_DATA\s*=\s*(\{.*?})\s*</script>",
    re.DOTALL,
)
RENDER_DATA_RE = re.compile(
    r'<script[^>]*id="RENDER_DATA"[^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)
ASR_LIMIT_MS = 5 * 60 * 1000
DEFAULT_ASR_MODEL = "qwen3-asr-flash"
DEFAULT_FILETRANS_MODEL = "qwen3-asr-flash-filetrans"
DEFAULT_POLISH_MODEL = "qwen-plus"


@dataclass
class VideoInfo:
    aweme_id: str
    source_url: str
    resolved_url: str
    desc: str
    author: str = ""
    author_id: str = ""
    duration_ms: int = 0
    cover_url: str = ""
    play_url: str = ""
    is_note: bool = False
    statistics: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExtractResult:
    video: VideoInfo
    caption: str
    transcript: str = ""
    polished: str = ""
    media_path: str = ""


def load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        os.environ.setdefault(key, value)


def extract_share_url(text: str) -> str:
    match = URL_RE.search(text.strip())
    if not match:
        raise ValueError("没有在输入里找到抖音链接（v.douyin.com / douyin.com）")
    return match.group(0).rstrip(".,，。)")


def new_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": MOBILE_UA,
            "Referer": "https://www.douyin.com/",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
    )
    session.max_redirects = 8
    return session


def resolve_aweme_id(session: requests.Session, url: str) -> tuple[str, str]:
    response = session.get(url, timeout=20, allow_redirects=True)
    response.raise_for_status()
    resolved = response.url
    match = AWEME_ID_RE.search(urllib.parse.urlparse(resolved).path)
    if match:
        return match.group(1), resolved
    match = AWEME_ID_RE.search(response.text)
    if match:
        return match.group(1), resolved
    raise ValueError(f"无法从跳转结果中解析作品 ID: {resolved}")


def _looks_like_item(value: Any) -> bool:
    return isinstance(value, dict) and ("video" in value or "desc" in value or "images" in value)


def find_item(obj: Any) -> dict[str, Any] | None:
    if isinstance(obj, dict):
        items = obj.get("item_list")
        if isinstance(items, list):
            for item in items:
                if _looks_like_item(item):
                    return item
        for value in obj.values():
            found = find_item(value)
            if found:
                return found
    elif isinstance(obj, list):
        for value in obj:
            found = find_item(value)
            if found:
                return found
    return None


def parse_share_html(html: str) -> dict[str, Any]:
    match = ROUTER_DATA_RE.search(html)
    if match:
        return json.loads(match.group(1))
    match = RENDER_DATA_RE.search(html)
    if match:
        raw = urllib.parse.unquote(match.group(1).strip())
        return json.loads(raw)
    raise ValueError("分享页未包含 _ROUTER_DATA / RENDER_DATA，抖音页面结构可能已变化")


def item_from_html(html: str) -> dict[str, Any] | None:
    try:
        return find_item(parse_share_html(html))
    except (ValueError, json.JSONDecodeError):
        return None


def fetch_item(aweme_id: str, is_note: bool, resolved_url: str = "") -> dict[str, Any]:
    kind = "note" if is_note else "video"
    urls = [
        f"https://www.iesdouyin.com/share/{kind}/{aweme_id}/",
        f"https://m.douyin.com/share/{kind}/{aweme_id}",
    ]
    if resolved_url:
        urls.append(resolved_url)

    last_error = "分享页里没有作品数据"
    for attempt in range(3):
        session = new_session()
        for url in urls:
            try:
                response = session.get(url, timeout=20)
                response.raise_for_status()
            except requests.RequestException as exc:
                last_error = str(exc)
                continue
            item = item_from_html(response.text)
            if item:
                return item
            if "抱歉出错了" in response.text or "请尝试在抖音内观看" in response.text:
                last_error = "抖音返回了 App 内观看页，正在换地址重试"
        time.sleep(1.2 * (attempt + 1))
    raise ValueError(
        f"{last_error}。作品 {aweme_id} 可能触发了风控，请稍等半分钟后再试，"
        "或只传短链：https://v.douyin.com/xxxxxx/"
    )


def pick_play_url(item: dict[str, Any]) -> str:
    video = item.get("video") or {}
    play_addr = video.get("play_addr") or {}
    urls = play_addr.get("url_list") or []
    if urls:
        return str(urls[0]).replace("playwm", "play")
    uri = play_addr.get("uri") or video.get("uri")
    if uri:
        return (
            "https://aweme.snssdk.com/aweme/v1/play/"
            f"?video_id={uri}&ratio=1080p&line=0"
        )
    return ""


def to_video_info(item: dict[str, Any], source_url: str, resolved_url: str, aweme_id: str) -> VideoInfo:
    author = item.get("author") or {}
    video = item.get("video") or {}
    cover = (video.get("cover") or {}).get("url_list") or []
    duration = video.get("duration") or item.get("duration") or 0
    try:
        duration_ms = int(duration)
    except (TypeError, ValueError):
        duration_ms = 0
    images = item.get("images") or []
    return VideoInfo(
        aweme_id=aweme_id,
        source_url=source_url,
        resolved_url=resolved_url,
        desc=(item.get("desc") or "").strip(),
        author=(author.get("nickname") or "").strip(),
        author_id=(author.get("unique_id") or author.get("short_id") or "").strip(),
        duration_ms=duration_ms,
        cover_url=cover[0] if cover else "",
        play_url=pick_play_url(item),
        is_note=bool(images) and not pick_play_url(item),
        statistics=item.get("statistics") or {},
    )


def parse_video(text: str) -> VideoInfo:
    source_url = extract_share_url(text)
    session = new_session()
    aweme_id, resolved_url = resolve_aweme_id(session, source_url)
    is_note = "/note/" in urllib.parse.urlparse(resolved_url).path
    item = fetch_item(aweme_id, is_note, resolved_url)
    return to_video_info(item, source_url, resolved_url, aweme_id)


def download_file(session: requests.Session, url: str, dest: Path) -> Path:
    with session.get(url, timeout=60, stream=True, allow_redirects=True) as response:
        response.raise_for_status()
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=1024 * 256):
                if chunk:
                    handle.write(chunk)
    if dest.stat().st_size < 1024:
        raise RuntimeError(f"下载文件过小，可能被拦截: {dest}")
    return dest


def extract_audio(video_path: Path, audio_path: Path) -> Path | None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(video_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "libmp3lame",
        "-q:a",
        "4",
        str(audio_path),
    ]
    completed = subprocess.run(cmd, capture_output=True, text=True)
    if completed.returncode != 0 or not audio_path.is_file():
        return None
    return audio_path


def dashscope_base_url() -> str:
    return os.getenv("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/api/v1").rstrip("/")


def dashscope_headers(api_key: str, resolve_oss: bool = False, async_task: bool = False) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if resolve_oss:
        headers["X-DashScope-OssResourceResolve"] = "enable"
    if async_task:
        headers["X-DashScope-Async"] = "enable"
    return headers


def raise_dashscope_error(action: str, payload: dict[str, Any]) -> None:
    code = payload.get("code") or payload.get("status_code")
    message = payload.get("message") or payload.get("output") or payload
    raise RuntimeError(f"{action}失败: {code} {message}")


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("transcript") or ""))
        return "\n".join(part for part in parts if part).strip()
    return str(content or "").strip()


def get_upload_policy(api_key: str, model: str) -> dict[str, Any]:
    response = requests.get(
        f"{dashscope_base_url()}/uploads",
        headers=dashscope_headers(api_key),
        params={"action": "getPolicy", "model": model},
        timeout=30,
    )
    response.raise_for_status()
    data = response.json().get("data")
    if not data:
        raise RuntimeError(f"获取百炼上传凭证失败: {response.text}")
    return data


def upload_temp_oss(api_key: str, model: str, file_path: Path) -> str:
    policy = get_upload_policy(api_key, model)
    key = f"{policy['upload_dir']}/{file_path.name}"
    with file_path.open("rb") as handle:
        files = {
            "OSSAccessKeyId": (None, policy["oss_access_key_id"]),
            "Signature": (None, policy["signature"]),
            "policy": (None, policy["policy"]),
            "x-oss-object-acl": (None, policy["x_oss_object_acl"]),
            "x-oss-forbid-overwrite": (None, policy["x_oss_forbid_overwrite"]),
            "key": (None, key),
            "success_action_status": (None, "200"),
            "file": (file_path.name, handle),
        }
        response = requests.post(policy["upload_host"], files=files, timeout=120)
        if response.status_code != 200:
            raise RuntimeError(f"上传临时文件失败: {response.text}")
    return f"oss://{key}"


def transcribe_short(media_path: Path, api_key: str, model: str) -> str:
    oss_url = upload_temp_oss(api_key, model, media_path)
    response = requests.post(
        f"{dashscope_base_url()}/services/aigc/multimodal-generation/generation",
        headers=dashscope_headers(api_key, resolve_oss=True),
        json={
            "model": model,
            "input": {
                "messages": [
                    {"role": "user", "content": [{"audio": oss_url}]},
                ]
            },
            "parameters": {
                "asr_options": {"language": "zh", "enable_itn": True},
            },
        },
        timeout=180,
    )
    payload = response.json()
    if response.status_code != 200 or payload.get("code"):
        raise_dashscope_error("百炼转写", payload)
    output = payload.get("output") or {}
    choices = output.get("choices") or []
    if not choices:
        raise RuntimeError(f"百炼转写没有返回文本: {payload}")
    message = choices[0].get("message") or {}
    text = _content_to_text(message.get("content"))
    if not text:
        raise RuntimeError(f"百炼转写结果为空: {payload}")
    return text


def _download_transcript(url: str) -> str:
    downloaded = requests.get(url, timeout=30)
    downloaded.raise_for_status()
    body = downloaded.json()
    transcripts = body.get("transcripts") or []
    if transcripts:
        return str(transcripts[0].get("text") or "").strip()
    return _content_to_text(body)


def _filetrans_text(output: dict[str, Any]) -> str:
    candidates: list[Any] = [output, output.get("result")]
    candidates.extend(output.get("results") or [])
    for item in candidates:
        if isinstance(item, str) and item.strip() and not item.startswith("http"):
            return item.strip()
        if isinstance(item, dict):
            url = item.get("transcription_url")
            if url:
                return _download_transcript(url)
            text = item.get("text") or item.get("transcript") or item.get("transcription")
            if isinstance(text, str) and text.strip():
                return text.strip()
            transcripts = item.get("transcripts") or []
            if transcripts:
                first = transcripts[0]
                if isinstance(first, dict):
                    return str(first.get("text") or "").strip()
                if isinstance(first, str):
                    return first.strip()
    return ""


def transcribe_long(media_path: Path, api_key: str, model: str) -> str:
    oss_url = upload_temp_oss(api_key, model, media_path)
    submit = requests.post(
        f"{dashscope_base_url()}/services/audio/asr/transcription",
        headers=dashscope_headers(api_key, resolve_oss=True, async_task=True),
        json={
            "model": model,
            "input": {"file_url": oss_url},
            "parameters": {"enable_itn": True, "language": "zh"},
        },
        timeout=60,
    )
    submit_payload = submit.json()
    task_id = (submit_payload.get("output") or {}).get("task_id")
    if submit.status_code != 200 or not task_id:
        raise_dashscope_error("提交百炼长音频转写", submit_payload)

    for _ in range(90):
        time.sleep(2)
        query = requests.get(
            f"{dashscope_base_url()}/tasks/{task_id}",
            headers=dashscope_headers(api_key, resolve_oss=True, async_task=True),
            timeout=30,
        )
        payload = query.json()
        output = payload.get("output") or {}
        status = (output.get("task_status") or "").upper()
        if status == "SUCCEEDED":
            text = _filetrans_text(output)
            if not text:
                raise RuntimeError(f"百炼长音频转写结果为空: {payload}")
            return text
        if status in {"FAILED", "UNKNOWN"}:
            raise RuntimeError(f"百炼长音频转写失败: {payload}")
    raise RuntimeError("百炼长音频转写超时")


def transcribe(media_path: Path, api_key: str, duration_ms: int, asr_model: str) -> str:
    if duration_ms > ASR_LIMIT_MS:
        return transcribe_long(media_path, api_key, DEFAULT_FILETRANS_MODEL)
    return transcribe_short(media_path, api_key, asr_model)


def polish_copy(api_key: str, caption: str, transcript: str, model: str) -> str:
    prompt = (
        "你是短视频文案整理助手。根据「作者发布文案」和「口播转写」，"
        "整理出一份完整、通顺、保留原意的口播文案。\n"
        "要求：不要扩写、不要加标题党、不要加表情包堆砌；"
        "删掉明显的口头禅和重复，保留关键观点和结构。\n"
        "只输出整理后的文案正文。\n\n"
        f"【作者发布文案】\n{caption or '（无）'}\n\n"
        f"【口播转写】\n{transcript or '（无）'}\n"
    )
    response = requests.post(
        f"{dashscope_base_url()}/services/aigc/text-generation/generation",
        headers=dashscope_headers(api_key),
        json={
            "model": model,
            "input": {"messages": [{"role": "user", "content": prompt}]},
            "parameters": {"result_format": "message"},
        },
        timeout=120,
    )
    payload = response.json()
    if response.status_code != 200 or payload.get("code"):
        raise_dashscope_error("百炼文案整理", payload)
    output = payload.get("output") or {}
    choices = output.get("choices") or []
    if choices:
        message = choices[0].get("message") or {}
        return _content_to_text(message.get("content"))
    return str(output.get("text") or "").strip()


def render_markdown(result: ExtractResult) -> str:
    video = result.video
    if video.duration_ms:
        seconds = video.duration_ms / 1000
        duration = f"{int(seconds // 60)}:{int(seconds % 60):02d}"
    else:
        duration = "未知"
    lines = [
        f"# {video.desc or video.aweme_id}",
        "",
        "## 视频信息",
        f"- 作者：{video.author or '未知'}（{video.author_id or '-'}）",
        f"- 作品 ID：{video.aweme_id}",
        f"- 时长：{duration}",
        f"- 原链接：{video.source_url}",
        "",
        "## 发布文案",
        result.caption or "（无）",
    ]
    if result.transcript:
        lines += ["", "## 口播转写", result.transcript]
    if result.polished:
        lines += ["", "## 整理文案", result.polished]
    return "\n".join(lines).strip() + "\n"


def require_api_key() -> str:
    key = os.getenv("DASHSCOPE_API_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "未找到 DASHSCOPE_API_KEY。请复制 .env.example 为 .env 后填入百炼 API Key，"
            "或在当前终端设置环境变量。"
        )
    return key


def extract_copy(
    text: str,
    *,
    transcribe_audio: bool = True,
    polish: bool = True,
    keep_media: bool = False,
    workdir: str | Path | None = None,
    asr_model: str = DEFAULT_ASR_MODEL,
    polish_model: str = DEFAULT_POLISH_MODEL,
) -> ExtractResult:
    info = parse_video(text)
    result = ExtractResult(video=info, caption=info.desc)
    need_asr = transcribe_audio and not info.is_note
    if not need_asr:
        return result
    if not info.play_url:
        raise RuntimeError("没有解析到可下载的视频地址")

    api_key = require_api_key()
    media_dir = Path(workdir or (Path(__file__).resolve().parent / "downloads")).resolve()
    media_dir.mkdir(parents=True, exist_ok=True)
    video_path = media_dir / f"{info.aweme_id}.mp4"
    session = new_session()
    download_file(session, info.play_url, video_path)
    result.media_path = str(video_path)

    audio_path = extract_audio(video_path, media_dir / f"{info.aweme_id}.mp3")
    media_for_asr = audio_path or video_path
    result.transcript = transcribe(media_for_asr, api_key, info.duration_ms, asr_model)
    if polish and result.transcript:
        result.polished = polish_copy(api_key, result.caption, result.transcript, polish_model)

    if not keep_media:
        for path in (video_path, audio_path):
            if path and Path(path).is_file():
                Path(path).unlink(missing_ok=True)
        result.media_path = ""
    return result


def run(args: argparse.Namespace) -> ExtractResult:
    return extract_copy(
        args.text,
        transcribe_audio=not args.no_asr,
        polish=not args.no_polish,
        keep_media=args.keep_media,
        workdir=args.workdir,
        asr_model=args.asr_model,
        polish_model=args.polish_model,
    )


def self_test() -> None:
    sample = (
        "8.28 复制打开抖音，看看【AI大模型入门教程的作品】面试官：当上百个skill塞爆system pro... "
        "https://v.douyin.com/6Nl5P9cF8d0/ :3pm m@q.EH SYM:/ 04/27"
    )
    url = extract_share_url(sample)
    assert url == "https://v.douyin.com/6Nl5P9cF8d0/", url
    print("self-test ok:", url)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="提取抖音视频发布文案和口播转写")
    parser.add_argument("text", nargs="?", help="抖音分享文案或链接")
    parser.add_argument("--no-asr", action="store_true", help="只提取发布文案，不调用百炼转写")
    parser.add_argument("--no-polish", action="store_true", help="只要原始转写，不整理文案")
    parser.add_argument("--keep-media", action="store_true", help="保留下载的视频/音频")
    parser.add_argument("--json", action="store_true", dest="as_json", help="以 JSON 输出")
    parser.add_argument("--out", type=Path, help="把结果写入文件")
    parser.add_argument("--workdir", default=str(Path(__file__).resolve().parent / "downloads"))
    parser.add_argument("--asr-model", default=DEFAULT_ASR_MODEL)
    parser.add_argument("--polish-model", default=DEFAULT_POLISH_MODEL)
    parser.add_argument("--self-test", action="store_true", help="只跑链接解析自检")
    return parser


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    load_dotenv(Path(__file__).resolve().parent / ".env")
    args = build_parser().parse_args()
    if args.self_test:
        self_test()
        return
    if not args.text:
        raise SystemExit("请传入抖音分享文案或链接。示例：python extract.py \"复制打开抖音... https://v.douyin.com/xxx/\"")

    try:
        result = run(args)
    except requests.HTTPError as exc:
        raise SystemExit(f"请求抖音失败: {exc}") from exc
    except Exception as exc:
        raise SystemExit(str(exc)) from exc

    if args.as_json:
        payload = {
            "video": asdict(result.video),
            "caption": result.caption,
            "transcript": result.transcript,
            "polished": result.polished,
            "media_path": result.media_path,
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2)
    else:
        text = render_markdown(result)

    print(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"\n已写入 {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
