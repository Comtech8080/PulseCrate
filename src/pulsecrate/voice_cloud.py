"""Explicitly configured cloud providers. No credentials in status responses."""
import os
import json
import re
import base64
import urllib.request
import urllib.error
from xml.sax.saxutils import escape
from pathlib import Path

KEYS = {"elevenlabs":"PULSECRATE_ELEVENLABS_KEY","azure":"PULSECRATE_AZURE_KEY","google":"PULSECRATE_GOOGLE_TTS_KEY"}
ELEVEN = {"rachel":"21m00Tcm4TlvDq8ikWAM","adam":"pNInz6obpgDQGcFmaJgB","bella":"EXAVITQu4vr4xnSDxMaL"}
AZURE = {"jenny":"en-US-JennyNeural","guy":"en-US-GuyNeural","aria":"en-US-AriaNeural","davis":"en-US-DavisNeural"}
GOOGLE = {"female":"en-US-Neural2-F","male":"en-US-Neural2-D"}

def configured(engine):
    return bool(os.environ.get(KEYS[engine])) and (engine!="azure" or bool(re.fullmatch(r"[a-z0-9]+",os.environ.get("PULSECRATE_AZURE_REGION",""))))

def request(url, body, headers):
    try:
        req=urllib.request.Request(url,data=body,headers=headers,method="POST")
        with urllib.request.urlopen(req,timeout=90) as response:
            data=response.read(16*1024*1024+1)
        if not data or len(data)>16*1024*1024:
            raise ValueError("Invalid cloud audio response size")
        return data
    except urllib.error.HTTPError as exc:
        raise ValueError("Cloud provider returned HTTP "+str(exc.code)+"; check credentials, quota and voice access") from None
    except (urllib.error.URLError,TimeoutError):
        raise ValueError("Cloud voice provider could not be reached") from None

def synthesize(engine,voice,text,output):
    if not configured(engine):
        raise ValueError("Configure the cloud provider credentials on the server first")
    key=os.environ[KEYS[engine]]
    if engine=="elevenlabs":
        data=request("https://api.elevenlabs.io/v1/text-to-speech/"+ELEVEN[voice]+"?output_format=mp3_44100_128",json.dumps({"text":text,"model_id":"eleven_multilingual_v2"}).encode(),{"xi-api-key":key,"Content-Type":"application/json","Accept":"audio/mpeg"})
    elif engine=="azure":
        region=os.environ["PULSECRATE_AZURE_REGION"]
        ssml='<speak version="1.0" xml:lang="en-US"><voice name="'+AZURE[voice]+'">'+escape(text)+'</voice></speak>'
        data=request("https://"+region+".tts.speech.microsoft.com/cognitiveservices/v1",ssml.encode(),{"Ocp-Apim-Subscription-Key":key,"Content-Type":"application/ssml+xml","X-Microsoft-OutputFormat":"audio-24khz-96kbitrate-mono-mp3","User-Agent":"PulseCrate"})
    else:
        data=request("https://texttospeech.googleapis.com/v1/text:synthesize",json.dumps({"input":{"text":text},"voice":{"languageCode":"en-US","name":GOOGLE[voice]},"audioConfig":{"audioEncoding":"MP3"}}).encode(),{"x-goog-api-key":key,"Content-Type":"application/json"})
        data=base64.b64decode(json.loads(data)["audioContent"],validate=True)
    Path(output).write_bytes(data)
