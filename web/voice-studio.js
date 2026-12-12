(() => {
  const el = id => document.getElementById(id);
  const modal = el("voice-studio"), form = el("voice-form"), status = el("voice-status");
  const generate = el("voice-generate"), voices = el("voice-select");
  let ready = false, drive = false, busy = false, poll = null, engineData = {};
  const engineSelect=el("voice-engine-select"), manager=el("voice-manage-engine");
  const filter=el("voice-engine-filter");
  let favorites={};try{favorites=JSON.parse(localStorage.getItem("pulsecrate-voice-favorites")||"{}")||{};}catch(e){}
  function fillEngines(){const previous=engineSelect.value||localStorage.getItem("pulsecrate-voice-engine");engineSelect.replaceChildren();for(const [id,e] of Object.entries(engineData)){if(!e.installed)continue;if(filter.value==="freeonline"&&(!e.online||e.cloud))continue;if(filter.value==="local"&&e.online)continue;if(filter.value==="all"&&e.cloud)continue;if(filter.value==="paid"&&!e.cloud)continue;const option=node("option","✅ "+e.label+" · "+e.cost+" · "+e.version);option.value=id;engineSelect.append(option);}if(Array.from(engineSelect.options).some(o=>o.value===previous))engineSelect.value=previous;populateVoices();}
  filter.value=localStorage.getItem("pulsecrate-engine-filter")||"all";filter.onchange=()=>{localStorage.setItem("pulsecrate-engine-filter",filter.value);clearPreview();fillEngines();};
  el("voice-gender").onchange=renderSamples;el("voice-favorites-only").onchange=renderSamples;
  function selected(){return engineData[engineSelect.value];}
  function populateVoices(){el("voice-selected-notice").textContent=selected()?.notice||"No installed or configured engine matches this filter.";const old=voices.value;voices.replaceChildren();for(const [id,label] of Object.entries(selected()?.voices||{})){const o=node("option",label);o.value=id;voices.append(o);}if(Array.from(voices.options).some(o=>o.value===old))voices.value=old;ready=!!selected()?.installed&&!Object.values(engineData).some(e=>e.installation.stage==="installing");generate.disabled=!ready||busy;syncPreview();renderSamples();}
  function renderSamples(){const list=el("voice-sample-list"), style=el("voice-sample-style").value, query=el("voice-sample-search").value.toLowerCase();list.replaceChildren();for(const [id,label] of Object.entries(selected()?.voices||{})){if(!label.toLowerCase().includes(query))continue;const gender=el("voice-gender").value;if(gender&&!new RegExp("\\b"+gender+"\\b","i").test(label))continue;const key=engineSelect.value+":"+id;if(el("voice-favorites-only").checked&&!favorites[key])continue;const row=node("div");row.className="voice-actions";const play=node("button","▶ "+label);play.type="button";play.disabled=!selected()?.samples?.[id]?.includes(style);play.onclick=()=>{voices.value=id;const player=el("voice-sample-player");player.hidden=false;player.src="/api/voice/sample/"+engineSelect.value+"/"+id+"/"+style;player.play().catch(()=>{});};row.append(play);const star=node("button",favorites[key]?"★":"☆");star.type="button";star.setAttribute("aria-label","Toggle favourite "+label);star.onclick=()=>{favorites[key]=!favorites[key];localStorage.setItem("pulsecrate-voice-favorites",JSON.stringify(favorites));renderSamples();};row.append(star);if(play.disabled)row.append(node("small","Not cached"));list.append(row);}}
  engineSelect.onchange=()=>{localStorage.setItem("pulsecrate-voice-engine",engineSelect.value);clearPreview();populateVoices();};manager.onchange=()=>renderInstall({engines:engineData});el("voice-sample-style").onchange=renderSamples;el("voice-sample-search").oninput=renderSamples;
  const previewPlayer = el("voice-preview-player");
  const previewButtons = [el("voice-preview-sample"),el("voice-preview-announcement")];
  let previewUrl = null, previewToken = 0;
  function syncPreview(){previewButtons.forEach(b=>b.disabled=!ready||busy);}
  function clearPreview(){previewToken++;el("voice-preview-progress-wrap").hidden=true;previewPlayer.pause();previewPlayer.removeAttribute("src");previewPlayer.load();previewPlayer.hidden=true;if(previewUrl){URL.revokeObjectURL(previewUrl);previewUrl=null;}}
  async function preview(kind){
    if(!ready||busy)return;
    if(kind==="announcement"&&!form.elements.text.reportValidity())return;
    if(selected()?.cloud&&!confirm("Generate preview using your cloud account? This may incur charges."))return;
    clearPreview();const token=previewToken;busy=true;generate.disabled=true;syncPreview();controls.forEach(k=>el(k).disabled=true);
    const message=el("voice-preview-status");message.textContent="Preparing preview…";
    const job=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,"0")).join("");
    const bar=el("voice-preview-progress"), wrap=el("voice-preview-progress-wrap"), percent=el("voice-preview-percent");
    function progress(n,label){bar.value=n;percent.textContent=n+"%";if(label)message.textContent=label;}
    wrap.hidden=false;progress(0,"Preparing preview…");
    let finished=false, polling=false;
    const timer=setInterval(async()=>{if(finished||polling||token!==previewToken)return;polling=true;try{const info=await api("status");const p=info.preview_progress?.[job];if(!finished&&token===previewToken&&p)progress(p.percent,p.message+"…");}catch(e){}finally{polling=false;}},750);
    try{
      const values={...Object.fromEntries(new FormData(form)),kind,preview_job:job,allow_paid:!!selected()?.cloud};
      const response=await fetch("/api/voice/preview",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(values)});
      if(!response.ok){const data=await response.json();throw Error(data.error||"Preview failed");}
      const blob=await response.blob();if(token!==previewToken||!modal.open)return;
      finished=true;progress(100);
      previewUrl=URL.createObjectURL(blob);previewPlayer.src=previewUrl;previewPlayer.hidden=false;
      message.textContent="Preview ready. Nothing has been saved.";
      try{await previewPlayer.play();}catch(e){message.textContent="Preview ready. Press Play to listen.";}
    }catch(e){if(token===previewToken){message.textContent=e.message;wrap.hidden=true;}}
    finally{finished=true;clearInterval(timer);busy=false;generate.disabled=!ready;syncPreview();try{renderInstall(await api("status"));}catch(e){}}
  }
  previewButtons[0].addEventListener("click",()=>{const style=el("voice-sample-style").value;if(selected()?.samples?.[voices.value]?.includes(style)){const player=el("voice-sample-player");player.hidden=false;player.src="/api/voice/sample/"+engineSelect.value+"/"+voices.value+"/"+style;player.play().catch(()=>{});}else{el("voice-preview-status").textContent="Sample not cached. Use Build / refresh samples in Voice Engine Manager.";}});
  previewButtons[1].addEventListener("click",()=>preview("announcement"));
  const controls = ['voice-install','voice-repair','voice-reinstall','voice-cache'];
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
    renderInstall(info);
    drive = info.drive; fillEngines();
    status.textContent = ready ? (drive ? "Local voice engine ready · DJ drive connected" : "Local voice engine ready · No DJ drive selected") :
      "Local AI runtime not installed or installing. Use the AI Voice Engine controls above.";
    await library();
  }
  function renderInstall(info) {
    engineData=info.engines||engineData;
    for(const option of manager.options){
      const engine=engineData[option.value];
      if(!option.dataset.label)option.dataset.label=option.textContent;
      const installed=!!engine?.installed;
      option.textContent=(installed?"✅ ":"")+option.dataset.label+(installed?(engine.cloud?" (Configured)":" (Installed)"):"");
    }
    const managed=engineData[manager.value];const active=Object.values(engineData).find(e=>e.installation.stage==="installing");const job=(active||managed)?.installation||{stage:"idle",percent:0,message:""};
    const running=!!active;
    ready=!!selected()?.installed&&!running;generate.disabled=!ready||busy;syncPreview();
    el("voice-install").disabled = running || busy || !!managed?.installed || !!managed?.cloud;
    el("voice-provider-notice").textContent=managed?.notice||"";
    el("voice-repair").disabled = running || busy || !!managed?.cloud;
    el("voice-reinstall").disabled = running || busy || !managed?.installed || !!managed?.cloud;
    el("voice-cache").disabled=running||busy||!managed?.installed;
    el("voice-install-progress").value = job.percent;
    el("voice-install-percent").textContent = job.percent + "%";
    el("voice-install-detail").textContent = job.message;
    if (running && !poll) poll = setInterval(async () => {
      try {
        const next = await api("status"); renderInstall(next);
        if(!Object.values(next.engines).some(e=>e.installation.stage==="installing")) {clearInterval(poll); poll=null; await refresh();}
      } catch(e) {el("voice-install-detail").textContent=e.message;}
    },3000);
  }
  controls.forEach((id,i) => el(id).addEventListener("click", async () => {
    if (i===3 && engineData[manager.value]?.cloud && !confirm("Generate cached samples using your cloud account? This may consume paid quota.")) return;
    if (i===2 && !confirm("Reinstall the AI engine? Your saved audio is preserved.")) return;
    controls.forEach(k=>el(k).disabled=true);
    try {await api("install",{mode:["install","repair","reinstall","samples"][i],engine:manager.value}); await refresh();}
    catch(e){el("voice-install-detail").textContent=e.message; controls.forEach(k=>el(k).disabled=false);}
  }));
  function updateRanges() {
    form.querySelectorAll('input[type="range"]').forEach(input => {
      let output=input.parentElement.querySelector("output");
      if(!output){output=node("output");input.parentElement.append(output);}
      output.textContent=input.value;
    });
  }
  form.addEventListener("input",()=>{updateRanges();if(previewUrl){clearPreview();el("voice-preview-status").textContent="Settings changed. Generate a new preview.";}}); updateRanges();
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
        if(row.engine&&Array.from(engineSelect.options).some(o=>o.value===row.engine)){engineSelect.value=row.engine;populateVoices();}
        for (const key of ["title","text","voice","speed","pitch","reverb","echo","volume"])
          if (row[key] !== undefined) form.elements.namedItem(key).value = row[key];
        updateRanges();
      });
      actions.append(reuse); item.append(actions); list.append(item);
    }
  }
  el("nav-voice-studio").addEventListener("click", async () => {
    if (!modal.open) modal.showModal();
    try { await refresh(); } catch(e) {status.textContent=e.message;}
  });
  el("voice-close").addEventListener("click", () => modal.close());
  modal.addEventListener("close", () => {clearPreview(); modal.querySelectorAll("audio").forEach(a => a.pause()); if(poll){clearInterval(poll);poll=null;}});
  el("voice-template").addEventListener("change", e => {
    const t = templates[e.target.value]; if(t) {form.elements.title.value=t[0]; form.elements.text.value=t[1];}
  });
  form.addEventListener("submit", async e => {
    e.preventDefault(); if (busy || !ready) return;
    if(selected()?.cloud&&!confirm("Generate audio using your cloud account? This may incur charges."))return;
    busy = true; generate.disabled = true; syncPreview(); status.textContent = "Generating audio…";
    try {
      await api("generate",{...Object.fromEntries(new FormData(form)),allow_paid:!!selected()?.cloud});
      await library(); status.textContent = "Audio generated and saved in your Voice Studio library.";
    } catch(e) {status.textContent=e.message;}
    finally {busy=false; generate.disabled=!ready; syncPreview();}
  });
})();
