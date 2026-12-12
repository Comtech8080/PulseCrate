"""Supported voices and fixed sample scripts."""
VOICES = {"af_heart":"Heart (female)","af_bella":"Bella (female)","af_sarah":"Sarah (female)","am_adam":"Adam (male)","am_michael":"Michael (male)","am_onyx":"Onyx (male)"}
CHATTER = {"natural":"Natural (default voice)","expressive":"Expressive (default voice)","hype":"Hype (default voice)"}
CATALOG = {"kokoro":VOICES,"chatterbox":CHATTER}
SAMPLES = {"drop":"You're in the mix with DJ EMMVEE!","wedding":"Ladies and gentlemen, please welcome our newlyweds!","club":"Everybody, make some noise!","radio":"You're listening to the hottest music in town.","natural":"Hello, it's great to have you here tonight."}

CATALOG.update({
 "edge":{"jenny":"Jenny (US female)","guy":"Guy (US male)","aria":"Aria (US female)","davis":"Davis (US male)","sonia":"Sonia (UK female)","ryan":"Ryan (UK male)"},
 "piper":{"lessac":"Lessac (US English)","ryan":"Ryan (US English)"},
 "elevenlabs":{"rachel":"Rachel","adam":"Adam","bella":"Bella"},
 "azure":{"jenny":"Jenny (US female)","guy":"Guy (US male)","aria":"Aria (US female)","davis":"Davis (US male)"},
 "google":{"female":"US Neural2-F","male":"US Neural2-D"},
})
LABELS = {"kokoro":"Kokoro","chatterbox":"Chatterbox","edge":"Microsoft Edge (online)","piper":"Piper (local)","elevenlabs":"ElevenLabs (cloud)","azure":"Azure Speech (cloud)","google":"Google Cloud TTS"}
CLOUD = {"elevenlabs","azure","google"}

# Free access is not a commercial license.
NOTICES = {
 "kokoro":"Local, no per-character fee. Check model and voice licenses.",
 "piper":"Local, no per-character fee. Each voice has its own model license; verify commercial rights.",
 "chatterbox":"Local CPU synthesis; can be slow. Use only voice references you have permission to use.",
 "edge":"Unofficial online client, no API key. Free access, availability and commercial usage rights are not guaranteed.",
 "elevenlabs":"ElevenLabs' free plan is for noncommercial use only. Paid DJ events require a plan granting commercial rights. Usage may incur charges.",
 "azure":"Account required; free quota depends on the plan. Usage may incur charges.",
 "google":"Account required; free quota depends on the plan. Usage may incur charges.",
 "turbo":"Local Chatterbox Turbo, CPU synthesis may be slow; verify model and voice rights.",
}
CATALOG["turbo"]={"natural":"Natural default speaker"}
LABELS["turbo"]="Chatterbox Turbo (local CPU)"
