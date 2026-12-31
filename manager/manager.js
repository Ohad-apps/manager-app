"use strict";
/* Shared by live/projects/settings pages; every section guards on its
   own ids so a page without them runs clean. */
const AGENTS=[
 {id:"lead",name:"בונה"},
 {id:"critic",name:"מבקר"}];
const STATE={idle:"פנוי",working:"עובד",done:"סיים",failed:"נכשל"};
const $=id=>document.getElementById(id);

function drawAgents(status){
  const mark={working:"● עובד",done:"✓ סיים",failed:"✗ נכשל",idle:"פנוי"};
  $("statusline").innerHTML=(status.task?`<div class="note" style="margin-bottom:6px">${escapeHtml(status.task)}${status.issue?" · Issue #"+status.issue:""}</div>`:"")+
  AGENTS.map(a=>{
    const s=(status.agents&&status.agents[a.id])||{state:"idle",note:""};
    return `<div class="st"><span class="who"><b>${a.name}</b>${s.note?" · "+escapeHtml(s.note):""}</span><span class="pill ${s.state}">${mark[s.state]||s.state}</span></div>`;
  }).join("")+(status.updated?`<div class="note" style="margin-top:8px">עודכן ${escapeHtml(status.updated)}${status.requests?" · בקשות: "+status.requests:""}${status.rate?" · קצב "+(status.rate.observed_rpm||0)+"/"+status.rate.limit_rpm:""}${status.model&&status.model.fallback_active?" · fallback פעיל":""}</div>`:"");
}
function escapeHtml(s){return String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
async function loadStatus(){
  try{let r=await fetch("https://raw.githubusercontent.com/Ohad-apps/manager-app/main/status.json?t="+Date.now());
    if(!r.ok)r=await fetch("../status.json?t="+Date.now());
    drawAgents(await r.json());}
  catch(e){$("statusline").textContent="לא הצלחתי לקרוא סטטוס: "+e;}
}
if($("statusline")){loadStatus();setInterval(loadStatus,30000);}


function feed(who,text,err){
  const d=document.createElement("div");d.className="msg"+(err?" err":"");
  d.innerHTML="<b>"+escapeHtml(who)+":</b> "+escapeHtml(text);$("feed").prepend(d);
}
if($("dest-new")){
// --- Destination: new repo (name Ohad picks) OR existing repo to work on ---
let destMode="new", nameState="unknown"; // free | taken | invalid | unknown
const REPO_RE=/^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$/;
function validRepoName(n){return REPO_RE.test(n)&&!n.includes("..")&&!/\.git$/i.test(n);}
function setDest(mode){
  destMode=mode;
  $("dest-new").classList.toggle("on",mode==="new");
  $("dest-existing").classList.toggle("on",mode==="existing");
  $("new-repo-box").hidden=mode!=="new";
  $("existing-repo-box").hidden=mode!=="existing";
}
$("dest-new").addEventListener("click",()=>setDest("new"));
$("dest-existing").addEventListener("click",()=>setDest("existing"));

let checkTimer=null;
$("new-repo").addEventListener("input",()=>{
  const name=$("new-repo").value.trim(), hint=$("new-repo-hint");
  clearTimeout(checkTimer);
  if(!name){nameState="unknown";hint.className="hint";hint.textContent="הצוות ייצור את Ohad-apps/<השם שתבחר> עם Pages.";return;}
  if(!validRepoName(name)){nameState="invalid";hint.className="hint bad";
    hint.textContent="שם לא תקין: אותיות אנגליות, מספרים, נקודה, מקף וקו תחתון בלבד.";return;}
  nameState="unknown";hint.className="hint";hint.textContent="בודק אם השם פנוי…";
  checkTimer=setTimeout(async()=>{
    try{
      const r=await fetch("https://api.github.com/repos/Ohad-apps/"+encodeURIComponent(name));
      if($("new-repo").value.trim()!==name)return;
      if(r.status===404){nameState="free";hint.className="hint ok";
        hint.textContent="השם פנוי: Ohad-apps/"+name;}
      else if(r.ok){nameState="taken";hint.className="hint bad";
        hint.textContent="השם תפוס. בחר שם אחר, או עבור ל״ריפו קיים״ ועבוד עליו.";}
      else{nameState="unknown";hint.className="hint";
        hint.textContent="לא הצלחתי לבדוק זמינות (HTTP "+r.status+"). הבדיקה הסופית בפייפליין, לפני בזבוז מכסה.";}
    }catch(e){nameState="unknown";hint.className="hint";
      hint.textContent="בדיקת הזמינות נכשלה. הבדיקה הסופית בפייפליין, לפני בזבוז מכסה.";}
  },450);
});

// Existing-repo dropdown: projects.json first (always works), then merge
// the live org list from the public GitHub API. Rate limit = keep local list.
function fillRepoSelect(names){
  const cur=$("existing-repo").value;
  const uniq=[...new Set(names)].sort((a,b)=>a.localeCompare(b));
  $("existing-repo").innerHTML=uniq.map(n=>`<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`).join("");
  if(uniq.includes(cur))$("existing-repo").value=cur;
}
fetch("../projects.json").then(r=>r.json()).then(d=>{
  fillRepoSelect(d.projects.map(p=>p.repo));
  return fetch("https://api.github.com/orgs/Ohad-apps/repos?per_page=100&sort=updated");
}).then(r=>{if(!r.ok)throw new Error("HTTP "+r.status);return r.json();})
  .then(list=>fillRepoSelect([...$("existing-repo").options].map(o=>o.value)
    .concat(list.map(x=>x.name))))
  .catch(()=>{/* rate limit/offline: projects.json list stays, shown as-is */});

function chosenDestination(){
  if(destMode==="new"){
    const name=$("new-repo").value.trim();
    if(!name)return{error:"בחר שם לריפו החדש, או עבור ל״ריפו קיים״."};
    if(!validRepoName(name))return{error:"שם הריפו לא תקין: אותיות אנגליות, מספרים, נקודה, מקף וקו תחתון בלבד."};
    if(nameState==="taken")return{error:"השם "+name+" תפוס. בחר שם אחר, או עבור ל״ריפו קיים״."};
    return{mode:"new",repo:name};
  }
  const repo=$("existing-repo").value;
  if(!repo)return{error:"בחר ריפו קיים מהרשימה."};
  return{mode:"existing",repo};
}

$("submit").addEventListener("click",()=>{
  const prompt=$("prompt").value.trim();
  if(!prompt){feed("בונה ראשי","כתוב קודם מה לבנות.",true);return;}
  const dest=chosenDestination();
  if(dest.error){feed("בונה ראשי",dest.error,true);return;}
  const title="[manager] "+prompt.split("\n")[0].slice(0,80);
  const destHuman=dest.mode==="new"
    ?"Destination: NEW repo Ohad-apps/"+dest.repo+" (create exactly this name; if taken, stop visibly)"
    :"Destination: EXISTING repo Ohad-apps/"+dest.repo+" (focus on this repo, work at its root; update/repair if it already has an app)";
  const destBlock="<!-- manager-destination\n"+JSON.stringify({mode:dest.mode,repo:dest.repo})+"\n-->";
  const body=["Type: "+$("type").value,destHuman,destBlock,"","## Request",prompt,
    "\n## Attachments\nAttach PDF/images/text files HERE in this GitHub issue (drag or paste into the text box). The team downloads and reads them (vision intake)."].join("\n");
  const url="https://github.com/Ohad-apps/manager-app/issues/new?title="+encodeURIComponent(title)+"&body="+encodeURIComponent(body);
  feed("בונה ראשי","פותח Issue מוכן. שלח אותו מהחשבון שלך והצוות מתחיל.");
  window.open(url,"_blank");
});

$("key").value=localStorage.getItem("byok_key")||"";
$("model").value=localStorage.getItem("byok_model")||$("model").value;
$("key").addEventListener("change",()=>localStorage.setItem("byok_key",$("key").value.trim()));
$("model").addEventListener("change",()=>localStorage.setItem("byok_model",$("model").value.trim()));

$("ask").addEventListener("click",async()=>{
  const prompt=$("prompt").value.trim();
  if(!prompt){feed("בונה ראשי","כתוב שאלה או בקשה קודם.",true);return;}
  const key=$("key").value.trim();
  if(!key){feed("בונה ראשי","קיבלתי. כדי שאענה כאן צריך מפתח BYOK למטה. לבנייה אמיתית לחץ שלח לצוות.");return;}
  feed("בונה ראשי","חושב…");
  try{
    const r=await fetch("https://integrate.api.nvidia.com/v1/chat/completions",{
      method:"POST",
      headers:{"Content-Type":"application/json","Authorization":"Bearer "+key},
      body:JSON.stringify({model:$("model").value.trim(),max_tokens:600,temperature:0.4,
        chat_template_kwargs:{enable_thinking:false},
        messages:[{role:"system",content:"You are the lead builder in Ohad's software factory. Answer in Hebrew, short and concrete."},
                  {role:"user",content:prompt}]})});
    const d=await r.json();
    if(!r.ok)throw new Error("HTTP "+r.status+" "+JSON.stringify(d).slice(0,200));
    feed("בונה ראשי",d.choices[0].message.content);
  }catch(e){
    feed("בונה ראשי","הקריאה הישירה ל־NVIDIA נכשלה מהדפדפן ("+e.message+"). זה יכול להיות CORS. הבנייה דרך GitHub עדיין עובדת.",true);
  }
});

}

if($("repos"))fetch("../projects.json").then(r=>r.json()).then(d=>{
  $("repos").innerHTML=d.projects.map(p=>`<div class="repo"><span><b dir="ltr">${escapeHtml(p.name)}</b> <span class="he">${escapeHtml(p.he||"")}</span>${p.visual_judge==="skipped-503-unjudged"?' <span class="he">· לא נשפט ויזואלית</span>':""}</span>
    <span class="links">${p.site?`<a href="${p.site}">אתר</a>`:""}${p.release?`<a href="${p.release}">הורדה</a>`:""}<a href="https://github.com/Ohad-apps/${p.repo}">ריפו</a></span></div>`).join("");
}).catch(e=>{$("repos").textContent="שגיאה: "+e;});

if($("errors"))fetch("../registry/errors.json").then(r=>r.json()).then(d=>{
  const counts={};d.errors.forEach(e=>counts[e.category]=(counts[e.category]||0)+e.count);
  $("errors").innerHTML="<p class='note'>"+d.errors.length+" שגיאות רשומות · "+
    Object.entries(counts).map(([k,v])=>escapeHtml(k)+": "+v).join(" · ")+"</p>";
}).catch(e=>{$("errors").textContent="שגיאה: "+e;});

if($("lessons"))fetch("../registry/lessons.md").then(r=>r.text()).then(t=>{
  $("lessons").innerHTML=t.split("\n").filter(l=>l.startsWith("## ")).map(l=>"• "+escapeHtml(l.slice(3))).join("<br>");
}).catch(e=>{$("lessons").textContent="שגיאה: "+e;});
