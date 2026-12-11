"""Executed inside the selected voice runtime."""
import sys
import numpy as np
import soundfile as sf

def main():
    voice, speed, output = sys.argv[1:4]
    engine = sys.argv[4] if len(sys.argv)>4 else "kokoro"
    text = sys.stdin.read()
    if engine == "chatterbox":
        from chatterbox.tts import ChatterboxTTS
        model = ChatterboxTTS.from_pretrained(device="cpu")
        energy = {"natural":0.5,"expressive":0.7,"hype":0.9}[voice]
        audio = model.generate(text,exaggeration=energy,cfg_weight=0.5)
        sf.write(output,audio.detach().cpu().numpy().reshape(-1),model.sr)
    else:
        from kokoro import KPipeline
        pipeline = KPipeline(lang_code="a",repo_id="hexgrad/Kokoro-82M",device="cpu")
        chunks = [np.asarray(audio) for _,_,audio in pipeline(text,voice=voice,speed=float(speed))]
        if not chunks:
            raise RuntimeError("No speech generated")
        sf.write(output,np.concatenate(chunks),24000)
if __name__ == "__main__":
    main()
