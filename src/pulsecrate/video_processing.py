"""Non-destructive, explicitly authorized video region processing."""
import subprocess
from pathlib import Path

def validate_processing(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("Invalid video processing options")
    method = value.get("method", "none")
    if method == "none":
        return None
    if method not in {"crop", "blur", "delogo"}:
        raise ValueError("Unsupported video processing method")
    if value.get("authorized") is not True:
        raise ValueError("Confirm permission to modify this video")
    corner = value.get("corner", "bottom-right")
    if corner not in {"top-left", "top-right", "bottom-left", "bottom-right"}:
        raise ValueError("Invalid region")
    width, height = int(value.get("width", 15)), int(value.get("height", 12))
    if not (2 <= width <= 40 and 2 <= height <= 40):
        raise ValueError("Region dimensions must be between 2 and 40 percent")
    return {"method": method, "corner": corner, "width": width, "height": height, "authorized": True}

def filter_for(options, width, height):
    w = max(2, int(width * options["width"] / 100) // 2 * 2)
    h = max(2, int(height * options["height"] / 100) // 2 * 2)
    x = 0 if options["corner"].endswith("left") else width - w
    y = 0 if options["corner"].startswith("top") else height - h
    method = options["method"]
    if method == "crop":
        # Remove horizontal edge, keeping a rectangular image.
        return f"crop={width}:{height-h}:0:{h if y == 0 else 0},scale={width}:{height},setsar=1"
    if method == "delogo":
        # delogo requires a rectangle strictly inside the frame.
        x, y = max(2, x), max(2, y)
        w, h = min(w, width-x-2), min(h, height-y-2)
        if min(w, h) < 4:
            raise ValueError("Video is too small for this region")
        return f"delogo=x={x}:y={y}:w={w}:h={h}:show=0"
    return f"split[base][region];[region]crop={w}:{h}:{x}:{y},boxblur=10:2[blurred];[base][blurred]overlay={x}:{y}"

def process_video(source, output, options, probe):
    source, output = Path(source), Path(output)
    stream = next((s for s in probe.get("streams", []) if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    if not stream:
        raise ValueError("No video stream found")
    width, height = int(stream["width"]) // 2 * 2, int(stream["height"]) // 2 * 2
    if min(width, height) < 32:
        raise ValueError("Video dimensions are too small")
    vf = filter_for(options, width, height)
    try:
        result = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-n", "-i", str(source),
            "-map", "0:v:0", "-map", "0:a?", "-vf", vf, "-c:v", "libx264", "-preset", "fast",
            "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "320k",
            "-map_metadata", "0", "-movflags", "+faststart", str(output)],
            capture_output=True, text=True, timeout=3600)
        if result.returncode or not output.is_file() or not output.stat().st_size:
            raise ValueError("Video processing failed: " + result.stderr[-400:])
    except Exception:
        output.unlink(missing_ok=True)
        raise
    return output
