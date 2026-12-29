"""Snapshot explicit stdout image lines once. Subsequent reads use only the log and exit record."""
from pathlib import Path

from .command import CapturedOutput, strip_terminal_control


def snapshot_images(log: Path, prefix: str, cwd: Path, snapshot) -> dict[str, dict]:
    marker = prefix.encode("ascii")
    lines = {}
    with log.open("rb") as stream:
        for number, line in enumerate(stream):
            if not line.startswith(marker):
                continue
            name = line[len(marker):].removesuffix(b"\n").removesuffix(b"\r").decode("utf-8", "replace")
            image = snapshot(cwd / name)
            if "error" in image:
                image = {"error": strip_terminal_control(f"[图片 {name} 读取失败：{image['error']}]\n")}
            lines[str(number)] = image
    return lines


def capture_stdout(log: Path, lines: dict[str, dict], *, preview: bool) -> dict:
    # Offsets count displayed characters, not raw log bytes. Preserve images even
    # when the corresponding text falls outside the background tail.
    images = []
    offsets = []
    chunks = []
    total = 0
    with log.open("rb") as stream:
        for number, line in enumerate(stream):
            item = lines.get(str(number))
            if item is None:
                text = strip_terminal_control(line.decode("utf-8", "replace"))
            elif "error" in item:
                text = item["error"]
            else:
                images.append(item)
                offsets.append(total)
                continue
            total += len(text)
            chunks.append(text)
            if preview and len(chunks) >= 128:
                chunks = ["".join(chunks)[-4000:]]
    content = "".join(chunks)
    if preview:
        content = content[-4000:]
    omitted = total - len(content)
    stdout = CapturedOutput(content, total, bool(omitted), omitted, tuple(offsets))
    return {"stdout": stdout.to_dict(), "images": images}
