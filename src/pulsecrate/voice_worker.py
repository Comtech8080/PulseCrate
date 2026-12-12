"""Executed inside the selected voice runtime."""
import sys
import os
from pathlib import Path

def main():
    voice, speed, output = sys.argv[1:4]
    engine = sys.argv[4] if len(sys.argv)>4 else "kokoro"
    text = sys.stdin.read()
    if engine == "edge":
        import edge_tts
        names={"jenny":"en-US-JennyNeural","guy":"en-US-GuyNeural","aria":"en-US-AriaNeural","davis":"en-US-DavisNeural","sonia":"en-GB-SoniaNeural","ryan":"en-GB-RyanNeural"}
        edge_tts.Communicate(text,names[voice]).save_sync(output)
    elif engine == "piper":
        import wave
        from piper import PiperVoice
        model=Path(os.environ["HF_HOME"])/("en_US-"+voice+"-medium.onnx")
        with wave.open(output,"wb") as wav:
            PiperVoice.load(str(model)).synthesize_wav(text,wav)
    elif engine == "turbo":
        import soundfile as sf
        from chatterbox.tts_turbo import ChatterboxTurboTTS
        model = ChatterboxTurboTTS.from_pretrained(device="cpu")
        audio = model.generate(text)
        sf.write(output,audio.detach().cpu().numpy().reshape(-1),model.sr)
    elif engine == "chatterbox":
        import soundfile as sf
        from chatterbox.tts import ChatterboxTTS
        model = ChatterboxTTS.from_pretrained(device="cpu")
        energy = {"natural":0.5,"expressive":0.7,"hype":0.9}[voice]
        audio = model.generate(text,exaggeration=energy,cfg_weight=0.5)
        sf.write(output,audio.detach().cpu().numpy().reshape(-1),model.sr)
    else:
        import numpy as np
        import soundfile as sf
        from kokoro import KPipeline
        pipeline = KPipeline(lang_code="a",repo_id="hexgrad/Kokoro-82M",device="cpu")
        chunks = [np.asarray(audio) for _,_,audio in pipeline(text,voice=voice,speed=float(speed))]
        if not chunks:
            raise RuntimeError("No speech generated")
        sf.write(output,np.concatenate(chunks),24000)
if __name__ == "__main__":
    main()
