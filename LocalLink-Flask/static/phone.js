"use strict";
const $=id=>document.getElementById(id);
async function api(path,body){
  const options={headers:{"X-LocalLink":"1"},cache:"no-store"};
  if(body!==undefined){options.method="POST";options.headers["Content-Type"]="application/json";options.body=JSON.stringify(body);}
  const r=await fetch(path,options);const j=await r.json();if(!r.ok)throw new Error(j.error||"Connection failed");return j;
}
function display(s){
  const paired=s.status!=="unpaired",approved=s.status==="approved";
  $("pairPanel").hidden=paired;$("sessionPanel").hidden=!paired;$("ping").hidden=!approved;
  $("sessionBadge").textContent=approved?"Connected":"Pending";
  $("sessionTitle").textContent=approved?"Connected to your PC":"Waiting for approval";
  $("sessionHelp").textContent=approved?"Your connection is approved. Test a round trip below.":"Approve this phone on the PC dashboard.";
  if(!paired)$("pingResult").textContent="";
}
async function refresh(){try{display(await api("/api/status"));$("error").textContent="";}catch(e){$("error").textContent="PC unreachable. Check your network or USB tunnel.";}}
$("pairForm").onsubmit=async e=>{e.preventDefault();const b=e.submitter;b.disabled=true;try{display(await api("/api/pair",{name:$("name").value,pin:$("pin").value}));$("pin").value="";$("error").textContent="";}catch(e){$("error").textContent=e.message;}finally{b.disabled=false;}};
$("ping").onclick=async()=>{const start=performance.now();try{const r=await api("/api/ping",{});$("pingResult").textContent="PC responded in "+Math.round(performance.now()-start)+" ms · Test #"+r.pings;}catch(e){$("error").textContent=e.message;}};
$("disconnect").onclick=async()=>{try{await api("/api/disconnect",{});display({status:"unpaired"});}catch(e){$("error").textContent=e.message;}};
refresh();setInterval(refresh,3000);
