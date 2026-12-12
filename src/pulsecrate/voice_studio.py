"""Local voice generation with an isolated, optional Kokoro runtime."""
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import tempfile
import time
import uuid
from pathlib import Path
from .voice_install import EngineInstaller
from .voice_catalog import CATALOG, SAMPLES, LABELS, CLOUD, NOTICES
from .voice_cloud import configured, synthesize

VOICES = {
    "af_heart": "Heart (female)", "af_bella": "Bella (female)",
    "af_sarah": "Sarah (female)", "am_adam": "Adam (male)",
    "am_michael": "Michael (male)", "am_onyx": "Onyx (male)",
}
ID = re.compile(r"^[a-f0-9]{32}$")


def bounded(values, key, default, low, high):
    try:
        n = float(values.get(key, default))
    except (ValueError, TypeError):
        raise ValueError(f"Invalid {key}") from None
    if not math.isfinite(n) or not low <= n <= high:
        raise ValueError(f"{key} must be between {low} and {high}")
    return n


class VoiceStudio:
    def __init__(self, config):
        self.config = config
        self.root = Path(config["data_dir"]) / "voice-studio"
        self.runtime = Path(config.get("voice_python", self.root / "venv/bin/python"))
        self.gate = threading.Lock()
        self.progress_lock = threading.Lock()
        self.preview_progress = {}
        self.installer = EngineInstaller(self.root, self.runtime, self.gate)
        alt = self.root / "chatterbox"
        self.engines = {"kokoro":self.installer,"chatterbox":EngineInstaller(alt,alt/"venv/bin/python",self.gate,"chatterbox")}

        for name in ("edge","piper","elevenlabs","azure","google","turbo"):
            folder=self.root/name
            self.engines[name]=EngineInstaller(folder,folder/"venv/bin/python",self.gate,name)

    def engine(self, name):
        if not isinstance(name,str) or name not in self.engines:
            raise ValueError("Unsupported voice engine")
        return self.engines[name]

    def sample(self, engine, voice, style):
        inst = self.engine(engine)
        if voice not in CATALOG[engine] or style not in SAMPLES:
            raise ValueError("Unknown sample")
        path = inst.root/"samples"/(voice+"-"+style+".mp3")
        if not path.is_file():
            raise ValueError("Sample not cached yet")
        return path

    def engine_info(self):
        result = {}
        for name, inst in self.engines.items():
            version = inst.root/"engine-version"
            result[name] = {"installed":configured(name) if name in CLOUD else inst.runtime.is_file(),"label":LABELS[name],"notice":NOTICES[name],"cost":"potentially paid" if name in CLOUD else ("unofficial free access" if name=="edge" else "local, no usage fee"),"cloud":name in CLOUD,"online":name in CLOUD or name=="edge","version":version.read_text().strip() if version.is_file() else ("API" if name in CLOUD else "unknown"),"installation":inst.status(),"voices":CATALOG[name],"samples":{voice:[style for style in SAMPLES if (inst.root/"samples"/(voice+"-"+style+".mp3")).is_file()] for voice in CATALOG[name]}}
        return result

    def set_preview_progress(self, job, percent, message):
        if not job:
            return
        with self.progress_lock:
            now = time.monotonic()
            self.preview_progress = {k:v for k,v in self.preview_progress.items() if now-v[0]<900}
            if len(self.preview_progress) >= 64 and job not in self.preview_progress:
                self.preview_progress.pop(next(iter(self.preview_progress)))
            self.preview_progress[job] = (now, {"percent":percent,"message":message})

    def status(self):
        with self.progress_lock:
            progress = {k:v[1] for k,v in self.preview_progress.items() if time.monotonic()-v[0]<900}
        return {"ready": self.runtime.is_file() and bool(shutil.which("ffmpeg")) and self.installer.status()["stage"] != "installing",
                "installation": self.installer.status(), "engines":self.engine_info(),"preview_progress": progress,
                "voices": VOICES, "drive": self.drive_available()}

    def drive_available(self):
        drive = self.config.get("active_drive_path", "")
        return bool(drive and os.path.ismount(drive))

    def library(self):
        rows = []
        for item in (self.root / "clips").glob("*/metadata.json"):
            try:
                if ID.fullmatch(item.parent.name):
                    rows.append(json.loads(item.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return sorted(rows, key=lambda r: r["created"], reverse=True)

    def clip(self, clip_id, fmt):
        if not ID.fullmatch(clip_id) or fmt not in ("wav", "mp3"):
            raise ValueError("Invalid audio file")
        path = self.root / "clips" / clip_id / ("audio." + fmt)
        if not path.is_file():
            raise ValueError("Audio file not found")
        return path

    def run(self, cmd, timeout, **kwargs):
        try:
            subprocess.run(cmd, check=True, timeout=timeout, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, **kwargs)
        except subprocess.TimeoutExpired:
            raise ValueError("Voice processing timed out") from None
        except (subprocess.CalledProcessError, OSError) as exc:
            detail = getattr(exc, "stderr", b"") or b""
            raise ValueError("Voice processing failed: " + detail.decode(errors="replace")[-500:]) from None

    def preview(self, values):
        if not isinstance(values, dict):
            raise ValueError("Invalid request")
        job = values.get("preview_job")
        if job is not None and (not isinstance(job,str) or not ID.fullmatch(job)):
            raise ValueError("Invalid preview job")
        if values.get("kind") == "voice":
            values = {"engine":values.get("engine","kokoro"),"allow_paid":values.get("allow_paid",False),"voice": values.get("voice", "af_heart"), "text": "Welcome to PulseCrate. Let's get this party started!"}
        return self.generate(values, preview=True, job=job)

    def generate(self, values, preview=False, job=None):
        if not isinstance(values, dict):
            raise ValueError("Invalid request")
        text = str(values.get("text", "")).strip()
        title = str(values.get("title", "")).strip() or "DJ announcement"
        engine = values.get("engine","kokoro")
        inst = self.engine(engine)
        voice = values.get("voice", "af_heart")
        if not text or len(text) > 1000 or len(title) > 100 or voice not in CATALOG[engine]:
            raise ValueError("Enter up to 1000 characters, a valid voice and a short title")
        speed = bounded(values, "speed", 1, .7, 1.4)
        pitch = bounded(values, "pitch", 0, -6, 6)
        reverb = bounded(values, "reverb", 0, 0, 1)
        echo = bounded(values, "echo", 0, 0, 1)
        volume = bounded(values, "volume", 0, -12, 6)
        if engine in CLOUD and values.get("allow_paid") is not True:
            raise ValueError("Paid-capable cloud generation requires explicit approval")
        if not (configured(engine) if engine in CLOUD else inst.runtime.is_file()) or not shutil.which("ffmpeg"):
            raise ValueError("Install or configure the selected voice engine first")
        if not self.gate.acquire(blocking=False):
            raise ValueError("Another voice is being generated; try again after it finishes")
        folder = None
        try:
            self.set_preview_progress(job, 5, "Preparing audio engine")
            clip_id = uuid.uuid4().hex
            if preview:
                folder = Path(tempfile.mkdtemp(prefix="voice-preview-", dir=self.root))
            else:
                folder = self.root / "clips" / clip_id
                folder.mkdir(parents=True)
            raw = folder / "raw.wav"
            env = dict(os.environ, HF_HOME=str(inst.root / "models"), HF_HUB_OFFLINE="1")
            self.set_preview_progress(job, 15, "Generating speech")
            if engine in CLOUD:
                synthesize(engine,voice,text,raw)
            else:
                self.run([str(inst.runtime), str(Path(__file__).with_name("voice_worker.py")),
                          voice, str(speed), str(raw),engine], 900, input=text.encode("utf-8"), env=env)
            self.set_preview_progress(job, 65, "Applying audio effects")
            ratio = 2 ** (pitch / 12)
            filters = ["aresample=24000",f"asetrate={24000*ratio:.5f}", "aresample=24000", f"atempo={1/ratio:.6f}"]
            if engine != "kokoro":
                filters.append(f"atempo={speed:.6f}")
            if reverb:
                filters.append(f"aecho=0.8:0.9:35|70|110:{.2*reverb:.3f}|{.12*reverb:.3f}|{.07*reverb:.3f}")
            if echo:
                filters.append(f"aecho=0.8:0.9:220:{.45*echo:.3f}")
            filters.extend([f"volume={volume}dB", "alimiter=limit=0.95"])
            wav = folder / "audio.wav"
            self.run(["ffmpeg","-nostdin","-v","error","-i",str(raw),"-af",",".join(filters),
                      "-ar","44100","-c:a","pcm_s16le",str(wav)], 60)
            self.set_preview_progress(job, 85, "Encoding MP3")
            self.run(["ffmpeg","-nostdin","-v","error","-i",str(wav),"-c:a","libmp3lame",
                      "-b:a","192k",str(folder / "audio.mp3")], 60)
            if preview:
                audio = (folder / "audio.mp3").read_bytes()
                self.set_preview_progress(job, 95, "Sending preview to browser")
                return audio
            raw.unlink()
            row = {"id": clip_id, "title": title, "text": text, "voice": voice,"engine":engine,
                   "created": time.time(), "speed": speed, "pitch": pitch, "reverb": reverb,
                   "echo": echo, "volume": volume}
            (folder / "metadata.json").write_text(json.dumps(row), encoding="utf-8")
            return row
        except Exception:
            if folder:
                shutil.rmtree(folder, ignore_errors=True)
            raise
        finally:
            if preview and folder:
                shutil.rmtree(folder, ignore_errors=True)
            self.gate.release()

    def save(self, values):
        clip_id, fmt = str(values.get("id","")), str(values.get("format","wav"))
        source = self.clip(clip_id, fmt)
        if not self.drive_available():
            raise ValueError("Select and connect an active DJ drive in Settings first")
        drive = Path(self.config["active_drive_path"]).resolve()
        destination = drive / "PulseCrate" / "ShoutOuts"
        category = str(values.get("category", "DJ Drops"))
        if category not in ("DJ Drops", "Weddings", "Birthdays", "Corporate", "Announcements"):
            raise ValueError("Invalid category")
        destination = destination / category
        if not destination.resolve().is_relative_to(drive):
            raise ValueError("Invalid drive folder")
        destination.mkdir(parents=True, exist_ok=True)
        row = json.loads((source.parent / "metadata.json").read_text(encoding="utf-8"))
        name = re.sub(r"[^a-zA-Z0-9 _-]", "_", row["title"]).strip(" .") or "Announcement"
        target = destination / (name[:80] + "-" + clip_id[:8] + "." + fmt)
        if not self.drive_available():
            raise ValueError("DJ drive disconnected")
        try:
            with target.open("xb") as out, source.open("rb") as inp:
                shutil.copyfileobj(inp, out)
        except FileExistsError:
            raise ValueError("This audio file already exists on the drive") from None
        return {"path": str(target)}
