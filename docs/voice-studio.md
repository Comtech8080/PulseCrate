# Voice Studio (optional local AI)

Voice Studio uses Kokoro 82M (https://huggingface.co/hexgrad/Kokoro-82M, Apache-2.0 model weights) and FFmpeg. No paid API or external speech generation is required. Install the runtime explicitly; package upgrades do not download model weights or install Python ML dependencies. The server runs as pulsecrate. Use a Python 3.12 interpreter compatible with Kokoro and its dependencies (on newer Ubuntu versions provision a separate Python 3.12 interpreter first). Run the following after installing espeak-ng and the appropriate Python venv support, replacing /path/to/python3.12 with your interpreter:

    sudo apt install espeak-ng ffmpeg
    sudo -u pulsecrate mkdir -p /var/lib/pulsecrate/voice-studio
    sudo -u pulsecrate /path/to/python3.12 -m venv /var/lib/pulsecrate/voice-studio/venv
    sudo -u pulsecrate /var/lib/pulsecrate/voice-studio/venv/bin/pip install 'kokoro==0.9.4' soundfile
    sudo -u pulsecrate env HF_HOME=/var/lib/pulsecrate/voice-studio/models /var/lib/pulsecrate/voice-studio/venv/bin/python -c "from kokoro import KPipeline; p=KPipeline(lang_code='a',repo_id='hexgrad/Kokoro-82M',device='cpu'); [list(p('Test',voice=v)) for v in ('af_heart','af_bella','af_sarah','am_adam','am_michael','am_onyx')]"

Initial setup needs internet to download model and voices; generation subsequently uses offline mode. Confirm that the setup command succeeds for every voice. Runtime is CPU-only by default. The UI is under Library Tools. Select a template, edit text, pick voice and effects, generate, then preview or export either format. The controls are speech and audio processing, not singing or genuine emotional voice models. Generation is limited to 1000 characters and one job at a time. Local clips are retained in data_dir/voice-studio/clips. The configured active drive must be mounted; exports go to PulseCrate/ShoutOuts/<category>. Existing music files are not overwritten. Back up this folder if you want to preserve the local clip library.

If data_dir is customized, substitute that directory throughout. Use the existing LAN-only deployment precautions. Do not expose the unauthenticated interface to the internet. Runtime setup and audio quality must be validated on the target Ubuntu host before production deployment.
