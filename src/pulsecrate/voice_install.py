"""Unprivileged, staged installation of the local voice runtime."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from .voice_catalog import CATALOG, SAMPLES, CLOUD
from .voice_cloud import configured, synthesize
from importlib.metadata import version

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
    def __init__(self, root, runtime, gate, engine='kokoro'):
        self.engine = engine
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
        if mode not in ("install","repair","reinstall","samples"):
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
        if mode == "samples":
            try:
                if not (configured(self.engine) if self.engine in CLOUD else self.runtime.is_file()):
                    raise RuntimeError("Install the engine first")
                self.build_samples(self.runtime)
                self.set("complete",100,"Voice samples cached")
            except Exception as exc:
                self.set("failed",self.status()["percent"],str(exc))
            finally:
                self.gate.release()
            return
        if self.engine in CLOUD:
            self.set("failed",0,"Cloud engines require server credentials; no local install needed")
            self.gate.release()
            return
        stage = self.root / "venv-next"
        active = self.root / "venv"
        backup = self.root / "venv-previous"
        test = self.root / "engine-test.wav"
        log = self.root / "install.log"
        marker = self.root / "engine-ready"
        try:
            with log.open("w", encoding="utf-8") as out:
                def run(args, timeout, env=None):
                    subprocess.run(args,check=True,timeout=timeout,stdout=out,stderr=subprocess.STDOUT,env=env,input=b"Welcome to PulseCrate. This is a voice test.")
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
                python = next((p for p in (shutil.which("python3.11"),shutil.which("python3.12"),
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
                    target = "3.11" if self.engine in ("chatterbox","turbo") else "3.12"
                    run([uv,"python","install",target,"--no-bin"],900,env)
                    run([uv,"venv","--managed-python","--python",target,"--seed",str(stage)],300,env)
                py = str(stage / "bin/python")
                if not compatible_python(py):
                    raise RuntimeError("Kokoro requires Python 3.10–3.12; compatible environment could not be created")
                run([py,"--version"],15,env)
                self.set("installing",25,"Installing CPU speech dependencies")
                if self.engine in ("kokoro","chatterbox","turbo"):
                    run([py,"-m","pip","install","--index-url","https://download.pytorch.org/whl/cpu","torch"],1800,env)
                self.set("installing",45,"Installing Kokoro and audio libraries")
                packages = {"kokoro":["kokoro==0.9.4","soundfile"],"chatterbox":["chatterbox-tts==0.1.7","soundfile"],"turbo":["chatterbox-tts","soundfile"],"edge":["edge-tts"],"piper":["piper-tts==1.3.0"]}[self.engine]
                run([py,"-m","pip","install","--extra-index-url","https://download.pytorch.org/whl/cpu",*packages],1800,env)
                if self.engine in ("chatterbox","turbo"):
                    self.set("installing",60,"Checking Perth watermarking compatibility")
                    run([py,"-m","pip","install","setuptools==80.9.0"],300,env)
                    run([py,"-c","import pkg_resources; import perth; assert callable(perth.PerthImplicitWatermarker), 'Perth watermarking import failed'; perth.PerthImplicitWatermarker()"],180,env)
                    run([py,"-m","pip","check"],120,env)
                self.set("installing",70,"Preparing and testing voices")
                if self.engine == "piper":
                    models=self.root/"models"
                    models.mkdir(exist_ok=True)
                    run([py,"-m","piper.download_voices","--data-dir",str(models),"en_US-lessac-medium","en_US-ryan-medium"],900,env)
                if self.engine == "kokoro":
                    run([py,"-c",PROBE,str(test)],1800,env)
                else:
                    run([py,str(Path(__file__).with_name("voice_worker.py")),next(iter(CATALOG[self.engine])),"1",str(test),self.engine],1800,env)
                self.set("installing",85,"Verifying speech and MP3 encoding" if self.engine=="edge" else "Verifying offline speech and MP3 encoding")
                env["HF_HUB_OFFLINE"]="1"
                if self.engine == "kokoro":
                    run([py,"-c",PROBE,str(test)],900,env)
                else:
                    run([py,str(Path(__file__).with_name("voice_worker.py")),next(iter(CATALOG[self.engine])),"1",str(test),self.engine],900,env)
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
            self.build_samples(self.runtime)
            self.set("complete",100,"Engine verified and voice samples cached")
        except Exception as exc:
            detail = ""
            try:
                with log.open("rb") as f:
                    f.seek(max(0,log.stat().st_size-12000))
                    detail = f.read().decode(errors="replace")
            except OSError:
                pass
            self.set("failed",self.status()["percent"],str(exc)+"\n"+detail)
        finally:
            shutil.rmtree(stage,ignore_errors=True)
            self.gate.release()

    def build_samples(self, python):
        import tempfile
        folder = self.root / "samples"
        folder.mkdir(exist_ok=True)
        env = dict(os.environ, HF_HOME=str(self.root/"models"), HF_HUB_OFFLINE="1")
        jobs = [(voice, style, script) for voice in CATALOG[self.engine] for style, script in SAMPLES.items()]
        for n, (voice, style, script) in enumerate(jobs):
            self.set("installing",int(100*n/len(jobs)),f"Caching voice samples {n+1}/{len(jobs)}")
            with tempfile.TemporaryDirectory(dir=self.root) as tmp:
                raw = Path(tmp)/"sample.wav"
                mp3 = Path(tmp)/"sample.mp3"
                if self.engine in CLOUD:
                    synthesize(self.engine,voice,script,raw)
                else:
                    subprocess.run([str(python),str(Path(__file__).with_name("voice_worker.py")),voice,"1",str(raw),self.engine],input=script.encode(),env=env,check=True,timeout=900,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                subprocess.run(["ffmpeg","-nostdin","-v","error","-i",str(raw),"-c:a","libmp3lame","-b:a","128k",str(mp3)],check=True,timeout=60)
                mp3.replace(folder/(voice+"-"+style+".mp3"))
        if self.engine in CLOUD:
            return
        package = {"kokoro":"kokoro","chatterbox":"chatterbox-tts","turbo":"chatterbox-tts","edge":"edge-tts","piper":"piper-tts"}[self.engine]
        result = subprocess.check_output([str(python),"-c","from importlib.metadata import version; print(version("+repr(package)+"))"],timeout=15,text=True).strip()
        (self.root/"engine-version").write_text(result,encoding="utf-8")
