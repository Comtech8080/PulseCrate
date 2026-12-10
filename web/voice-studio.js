(() => {
  const el = id => document.getElementById(id);
  const modal = el("voice-studio"), form = el("voice-form"), status = el("voice-status");
  const generate = el("voice-generate"), voices = el("voice-select");
  let ready = false, drive = false, busy = false;
  const templates = {
    drop: ["DJ drop", "You're in the mix with DJ EMMVEE!"],
    wedding: ["Wedding introduction", "Ladies and gentlemen, please welcome our newlyweds!"],
    birthday: ["Birthday shoutout", "Make some noise for our birthday guest!"],
    corporate: ["Corporate announcement", "Welcome everyone! Thank you for joining us tonight."],
    closing: ["Last call", "Ladies and gentlemen, this is your last call at the bar."]
  };
  async function api(path, values) {
    const response = await fetch("/api/voice/" + path, values === undefined ? {} : {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(values)
    });
    const data = await response.json();
    if (!response.ok) throw Error(data.error || "Request failed");
    return data;
  }
  function node(tag, text) {
    const n = document.createElement(tag); if (text) n.textContent = text; return n;
  }
  async function refresh() {
    const info = await api("status");
    ready = info.ready; drive = info.drive;
    generate.disabled = !ready || busy;
    const current = voices.value;
    voices.replaceChildren();
    for (const [id, label] of Object.entries(info.voices)) {
      const option = node("option", label); option.value = id; voices.append(option);
    }
    if (current) voices.value = current;
    status.textContent = ready ? (drive ? "Local voice engine ready · DJ drive connected" : "Local voice engine ready · No DJ drive selected") :
      "Local AI runtime not installed. Ask your server administrator to follow Voice Studio setup.";
    await library();
  }
  async function library() {
    const rows = await api("library"), list = el("voice-library");
    list.replaceChildren();
    if (!rows.length) list.append(node("p","No generated clips yet."));
    for (const row of rows) {
      const item = node("article"), heading = node("strong",row.title);
      const audio = node("audio"); audio.controls = true; audio.preload = "none";
      audio.src = "/api/voice/" + row.id + "/mp3";
      item.append(heading, node("p",row.text), audio);
      const actions = node("div"); actions.className = "voice-actions";
      for (const format of ["wav","mp3"]) {
        const link = node("a","Download " + format.toUpperCase());
        link.href = "/api/voice/" + row.id + "/" + format;
        link.download = row.title.replace(/[^a-z0-9 _-]/gi,"_") + "." + format;
        const save = node("button","Save " + format.toUpperCase() + " to DJ drive");
        save.type = "button"; save.disabled = !drive;
        save.addEventListener("click", async () => {
          save.disabled = true;
          try { const result = await api("save",{id:row.id,format,category:el("voice-category").value});
            status.textContent = "Saved: " + result.path;
          } catch(e) { status.textContent = e.message; }
          finally {save.disabled = !drive;}
        });
        actions.append(link,save);
      }
      const reuse = node("button","Reuse settings"); reuse.type = "button";
      reuse.addEventListener("click", () => {
        for (const key of ["title","text","voice","speed","pitch","reverb","echo","volume"])
          if (row[key] !== undefined) form.elements.namedItem(key).value = row[key];
      });
      actions.append(reuse); item.append(actions); list.append(item);
    }
  }
  el("nav-voice-studio").addEventListener("click", async () => {
    if (!modal.open) modal.showModal();
    try { await refresh(); } catch(e) {status.textContent=e.message;}
  });
  el("voice-close").addEventListener("click", () => modal.close());
  modal.addEventListener("close", () => modal.querySelectorAll("audio").forEach(a => a.pause()));
  el("voice-template").addEventListener("change", e => {
    const t = templates[e.target.value]; if(t) {form.elements.title.value=t[0]; form.elements.text.value=t[1];}
  });
  form.addEventListener("submit", async e => {
    e.preventDefault(); if (busy || !ready) return;
    busy = true; generate.disabled = true; status.textContent = "Generating local audio…";
    try {
      await api("generate",Object.fromEntries(new FormData(form)));
      await library(); status.textContent = "Audio generated and saved in your Voice Studio library.";
    } catch(e) {status.textContent=e.message;}
    finally {busy=false; generate.disabled=!ready;}
  });
})();
