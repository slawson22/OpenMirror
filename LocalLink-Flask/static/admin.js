"use strict";
const $ = id => document.getElementById(id);
const key = document.querySelector('meta[name="admin-key"]').content;
let toastTimer, active = false, generation = 0, objectUrl = "";
async function api(path, body) {
  const options = {headers: {"X-Admin-Key": key}, cache:"no-store"};
  if(body !== undefined) {options.method="POST";options.headers["Content-Type"]="application/json";options.body=JSON.stringify(body);}
  const res = await fetch(path,options);
  const data = await res.json();
  if(!res.ok) throw new Error(data.error || "Request failed");
  return data;
}
function toast(message) {
  $("toast").textContent=message;$("toast").classList.add("visible");
  clearTimeout(toastTimer);toastTimer=setTimeout(()=>$("toast").classList.remove("visible"),4000);
}
function action(label, callback, primary=false) {
  const b=document.createElement("button");b.textContent=label;
  if(!primary)b.className="secondary";
  b.addEventListener("click",async()=>{b.disabled=true;try{await callback();await refresh();}catch(e){toast(e.message);}finally{b.disabled=false;}});
  return b;
}
async function refresh() {
  try {
    const s=await api("/api/state");$("pin").textContent=s.pin;$("count").textContent=s.devices.length;
    const container=$("devices");container.replaceChildren();
    if(!s.devices.length){const n=document.createElement("div");n.className="empty";n.textContent="Waiting for a phone to pair.";container.append(n);}
    for(const d of s.devices){
      const row=document.createElement("div");row.className="device";
      const info=document.createElement("div"),name=document.createElement("strong"), meta=document.createElement("small");
      name.textContent=d.name;meta.textContent=d.ip+" · "+(d.status==="approved" ? "Approved" : "Awaiting approval")+" · "+d.pings+" pings · "+d.age+"s ago";
      info.append(name,meta);row.append(info);
      const actions=document.createElement("div");actions.className="actions";
      if(d.status==="pending")actions.append(action("Approve",()=>api("/api/device",{id:d.id,action:"approve"}),true));
      actions.append(action(d.status==="pending"?"Reject":"Disconnect",()=>api("/api/device",{id:d.id,action:"disconnect"})));
      row.append(actions);container.append(row);
    }
  } catch(e){toast("Dashboard connection lost.");}
}
$("rotate").onclick=async()=>{try{await api("/api/rotate",{});await refresh();toast("New pairing code created.");}catch(e){toast(e.message);}};
document.querySelectorAll(".copy").forEach(b=>b.onclick=async()=>{try{await navigator.clipboard.writeText(b.dataset.copy);toast("Address copied.");}catch(e){toast("Copy manually: "+b.dataset.copy);}});
$("scan").onclick=async()=>{
  $("scan").disabled=true;$("adbNote").textContent="Checking ADB…";
  try {
    const result=await api("/api/adb");
    const select=$("adbDevices");select.replaceChildren(new Option("Select an Android device",""));
    for(const d of result.devices){const option=new Option((d.model||d.serial)+" — "+d.state,d.serial);option.disabled=d.state!=="device";select.append(option);}
    if(result.devices.filter(d=>d.state==="device").length===1) select.value=result.devices.find(d=>d.state==="device").serial;
    $("adbNote").textContent=result.devices.length?"Select an authorized device.":"No Android device found. Check USB debugging and the permission prompt.";
    $("start").disabled=active||!select.value;$("mirror").disabled=!select.value;
  }catch(e){$("adbNote").textContent=e.message;}finally{$("scan").disabled=false;}
};
async function wireless(button, path, body, done) {
  button.disabled=true;$("adbNote").textContent="Working…";
  try {
    const result=await api(path,body);
    $("adbNote").textContent=result.message;toast(result.message);
    if(done)done();
    if(!active)$("scan").click();
  }catch(e){$("adbNote").textContent=e.message;toast(e.message);}finally{button.disabled=false;}
}
$("pairBtn").onclick=()=>wireless($("pairBtn"),"/api/adb/pair",{endpoint:$("pairEndpoint").value,code:$("pairCode").value},()=>{$("pairCode").value="";});
$("connectBtn").onclick=()=>wireless($("connectBtn"),"/api/adb/connect",{endpoint:$("connectEndpoint").value});
$("adbDevices").onchange=()=>{$("start").disabled=active||!$("adbDevices").value;$("mirror").disabled=!$("adbDevices").value;};
$("mirror").onclick=async()=>{
  const button=$("mirror");button.disabled=true;$("adbNote").textContent="Opening live mirror…";
  try{const r=await api("/api/mirror",{serial:$("adbDevices").value,view_only:$("viewOnly").checked});$("adbNote").textContent=r.message;toast(r.message);}
  catch(e){$("adbNote").textContent=e.message;toast(e.message);}
  finally{button.disabled=!$("adbDevices").value;}
};
function clearFrame(){if(objectUrl)URL.revokeObjectURL(objectUrl);objectUrl="";$("frame").removeAttribute("src");$("frame").hidden=true;$("placeholder").hidden=false;}
function setPreview(running){active=running;$("start").disabled=running||!$("adbDevices").value;$("stop").disabled=!running;$("adbDevices").disabled=running;$("scan").disabled=running;$("previewStatus").textContent=running?"Previewing":"Stopped";if(!running)clearFrame();}
async function frames(run){
  if(!active||run!==generation)return;
  try{
    const res=await fetch("/api/frame",{headers:{"X-Admin-Key":key},cache:"no-store"});
    if(!res.ok){const j=await res.json();throw new Error(j.error||"Capture failed");}
    const blob=await res.blob();
    if(!active||run!==generation)return;
    if(objectUrl)URL.revokeObjectURL(objectUrl);
    objectUrl=URL.createObjectURL(blob);$("frame").src=objectUrl;$("frame").hidden=false;$("placeholder").hidden=true;
    $("adbNote").textContent="Preview refreshed "+new Date().toLocaleTimeString()+" · low-rate snapshots";
    setTimeout(()=>frames(run),800);
  }catch(e){
    if(run!==generation)return;
    $("adbNote").textContent=e.message;generation++;setPreview(false);try{await api("/api/screen",{serial:null});}catch{}
  }
}
$("start").onclick=async()=>{ $("start").disabled=true;try{await api("/api/screen",{serial:$("adbDevices").value});setPreview(true);frames(++generation);}catch(e){$("adbNote").textContent=e.message;$("start").disabled=false;}};
$("stop").onclick=async()=>{++generation;setPreview(false);try{await api("/api/screen",{serial:null});$("adbNote").textContent="Preview stopped.";}catch(e){toast(e.message);}};
async function findInstances() {
  $("instSearch").disabled=true;
  try {
    const r=await api("/api/instances"), list=$("instList");
    list.replaceChildren();$("instCount").textContent=r.instances.length+" other";$("instKillAll").disabled=!r.instances.length;
    if(!r.instances.length){const n=document.createElement("div");n.className="empty";n.textContent="No other LocalLink copies found. This copy is PID "+r.self_pid+".";list.append(n);}
    for(const i of r.instances){
      const row=document.createElement("div");row.className="device";
      const info=document.createElement("div"),title=document.createElement("strong"),meta=document.createElement("small"),cmd=document.createElement("code");
      title.textContent="PID "+i.pid;
      meta.textContent=(i.started?"Started "+i.started+" · ":"")+(i.ports.length?"Ports "+i.ports.join(", "):"No open ports")+" · parent "+i.parent;
      cmd.textContent=i.command;info.append(title,meta,cmd);row.append(info);
      const kill=document.createElement("button");kill.className="secondary";kill.textContent="Kill";
      kill.onclick=()=>stopInstances([i.pid],"Stop LocalLink PID "+i.pid+"?");
      const actions=document.createElement("div");actions.className="actions";actions.append(kill);row.append(actions);list.append(row);
    }
  }catch(e){toast(e.message);}finally{$("instSearch").disabled=false;}
}
async function stopInstances(pids, question) {
  if(!confirm(question))return;
  try {
    const r=await api("/api/instances/kill",pids?{pids:pids}:{all:true});
    toast(r.killed.length?"Stopped: "+r.killed.join(", ")+(r.refused.length?" · Refused: "+r.refused.join(", "):""):"Nothing was stopped.");
  }catch(e){toast(e.message);}
  await findInstances();
}
$("instSearch").onclick=findInstances;
$("instKillAll").onclick=()=>stopInstances(null,"Stop all other LocalLink copies?");
refresh();setInterval(refresh,2500);

// QR images are generated locally by Flask; only the selected address is encoded.
$("qrAddress").onchange=()=>{
  const select=$("qrAddress"), option=select.options[select.selectedIndex];
  $("qrImage").src="/qr/"+encodeURIComponent(select.value);
  $("qrImage").alt="QR code for "+option.dataset.url;
  $("qrUrl").textContent=option.dataset.url;
  $("qrHint").textContent=option.dataset.mode==="USB loopback"
    ?"Enable ADB reverse before scanning this USB link."
    :"Your phone and PC must be on the same Wi-Fi or local network.";
};
