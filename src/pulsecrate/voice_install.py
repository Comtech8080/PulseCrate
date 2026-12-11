"""Unprivileged, staged installation of the local voice runtime."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

PROBE = """from kokoro import KPipeline
import numpy as np
import soundfile as sf
import sys
p = KPipeline(lang_code='a', repo_id='hexgrad/Kokoro-82M', device='cpu')
for voice in ('af_heart','af_bella','af_sarah','am_adam','am_michael','am_onyx'):
    chunks = [np.asarray(a) for _,_,a in p('PulseCrate voice engine test.', voice=voice)]
    if not chunks or not np.any(np.concatenate(chunks)):
        raise RuntimeError('No audible speech for '+voice)
    sf.write(sys.argv[1], np.concatenate(chunks), 24000)
"""

def compatible_python(path):
    if not path:
        return False
    try:
        return subprocess.run([str(path), "-c",
            "import sys; raise SystemExit(0 if (3,10) <= sys.version_info[:2] < (3,13) else 1)"],
            timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class EngineInstaller:
    def __init__(self, root, runtime, gate):
        self.root, self.runtime, self.gate = root, runtime, gate
        self.lock = threading.Lock()
        self.state = {"stage":"idle","percent":0,"message":"Ready to install"}
        self.root.mkdir(parents=True, exist_ok=True)

    def status(self):
        with self.lock:
            return dict(self.state)

    def set(self, stage, percent, message):
        with self.lock:
            self.state = {"stage":stage,"percent":percent,"message":message}

    def start(self, mode):
        if mode not in ("install","repair","reinstall"):
            raise ValueError("Invalid installation mode")
        if self.runtime != self.root / "venv/bin/python":
            raise ValueError("Custom voice runtime must be managed by your administrator")
        if not self.gate.acquire(blocking=False):
            raise ValueError("Voice Studio is busy")
        self.set("installing", 0, "Preparing local AI engine")
        try:
            threading.Thread(target=self.work,args=(mode,),daemon=True).start()
        except Exception:
            self.gate.release()
            raise
        return self.status()

    def work(self, mode):
        stage = self.root / "venv-next"
        active = self.root / "venv"
        backup = self.root / "venv-previous"
        test = self.root / "engine-test.wav"
        log = self.root / "install.log"
        marker = self.root / "engine-ready"
        try:
            with log.open("w", encoding="utf-8") as out:
                def run(args, timeout, env=None):
                    subprocess.run(args,check=True,timeout=timeout,stdout=out,stderr=subprocess.STDOUT,env=env)
                if not shutil.which("espeak-ng") or not shutil.which("ffmpeg"):
                    raise RuntimeError("System dependencies missing. Reinstall the PulseCrate package.")
                self.set("installing",10,"Creating isolated Python environment")
                if backup.exists() and not active.exists():
                    backup.rename(active)
                shutil.rmtree(stage,ignore_errors=True)
                env = dict(os.environ,HF_HOME=str(self.root/"models"),PIP_DISABLE_PIP_VERSION_CHECK="1",PYTHONNOUSERSITE="1",
                           UV_PYTHON_INSTALL_DIR=str(self.root/"python"),UV_CACHE_DIR=str(self.root/"uv-cache"),
                           UV_PYTHON_BIN_DIR=str(self.root/"python-bin"))
                env.pop("HF_HUB_OFFLINE",None)
                python = next((p for p in (shutil.which("python3.12"),shutil.which("python3.11"),
                                           shutil.which("python3.10"),sys.executable) if compatible_python(p)),None)
                if python:
                    run([python,"-m","venv",str(stage)],180,env)
                else:
                    self.set("installing",12,"Installing isolated Python 3.12 for Kokoro")
                    bootstrap = self.root / "uv-bootstrap"
                    if not (bootstrap / "bin/python").is_file():
                        run([sys.executable,"-m","venv",str(bootstrap)],180,env)
                    uv_python = str(bootstrap/"bin/python")
                    run([uv_python,"-m","pip","install","--index-url","https://pypi.org/simple","uv==0.9.18"],300,env)
                    uv = str(bootstrap/"bin/uv")
                    run([uv,"python","install","3.12","--no-bin"],900,env)
                    run([uv,"venv","--managed-python","--python","3.12","--seed",str(stage)],300,env)
                py = str(stage / "bin/python")
                if not compatible_python(py):
                    raise RuntimeError("Kokoro requires Python 3.10–3.12; compatible environment could not be created")
                run([py,"--version"],15,env)
                self.set("installing",25,"Installing CPU speech dependencies")
                run([py,"-m","pip","install","--index-url","https://download.pytorch.org/whl/cpu","torch"],1800,env)
                self.set("installing",45,"Installing Kokoro and audio libraries")
                run([py,"-m","pip","install","kokoro==0.9.4","soundfile"],1800,env)
                self.set("installing",70,"Downloading models and testing six voices")
                run([py,"-c",PROBE,str(test)],1800,env)
                self.set("installing",85,"Verifying offline speech and MP3 encoding")
                env["HF_HUB_OFFLINE"]="1"
                run([py,"-c",PROBE,str(test)],900,env)
                run(["ffmpeg","-nostdin","-v","error","-y","-i",str(test),"-c:a","libmp3lame",str(self.root/"engine-test.mp3")],60)
                self.set("installing",95,"Activating tested runtime")
                shutil.rmtree(backup,ignore_errors=True)
                if active.exists():
                    active.rename(backup)
                try:
                    stage.rename(active)
                    marker.write_text(str(time.time()),encoding="utf-8")
                except Exception:
                    shutil.rmtree(active,ignore_errors=True)
                    if backup.exists():
                        backup.rename(active)
                    raise
                shutil.rmtree(backup,ignore_errors=True)
            self.set("complete",100,"All six voices passed offline generation and MP3 encoding")
        except Exception as exc:
            detail = ""
            try:
                with log.open("rb") as f:
                    f.seek(max(0,log.stat().st_size-1600))
                    detail = f.read().decode(errors="replace")
            except OSError:
                pass
            self.set("failed",self.status()["percent"],str(exc)+"\n"+detail)
        finally:
            shutil.rmtree(stage,ignore_errors=True)
            self.gate.release()
