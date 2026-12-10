"""Executed only inside the optional voice runtime virtualenv."""
import sys
import numpy as np
import soundfile as sf
from kokoro import KPipeline

def main():
    voice, speed, output = sys.argv[1:]
    text = sys.stdin.read()
    pipeline = KPipeline(lang_code="a", repo_id="hexgrad/Kokoro-82M", device="cpu")
    chunks = [np.asarray(audio) for _, _, audio in pipeline(text, voice=voice, speed=float(speed))]
    if not chunks:
        raise RuntimeError("No speech generated")
    sf.write(output, np.concatenate(chunks), 24000)

if __name__ == "__main__":
    main()
