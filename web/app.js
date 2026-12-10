"use strict";
const $ = (s, root=document) => root.querySelector(s);
const esc = value => String(value ?? "").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const links = [["overview","Overview"],["agents","Agents"],["skills","Skills"],["missions","Missions"],["models","Model library"]];
const pageNames = Object.fromEntries([...links,["architecture","Architecture"]]);
let state, detail, architecture="", refreshing=false, renderKey="", toastTimer;
const main=$("#main"), dialog=$("#dialog");
function route() {
 const [page,id]=(location.hash.slice(1) || "overview").split("/");
 return {page:pageNames[page] ? page : "overview", id};
}
function toast(msg) { $("#toast").textContent=msg;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$("#toast").textContent="",4400); }
async function api(path, method, data) {
 const res=await fetch(path,method ? {method,headers:{"Content-Type":"application/json"},body:JSON.stringify(data || {})} : {});
 const result=await res.json(); if(!res.ok) throw Error(result.error || "Request failed."); return result;
}
function action(key,label,symbol,style="",id="") {
 return `<button class="btn ${style}" data-action="${key}" data-id="${esc(id)}">${icon(symbol)}${esc(label)}</button>`;
}
function badge(status, label=status) {
 const mood = ["running","queued","Missing model","Offline","interrupted","waiting","untested","skipped","review"].includes(status) ? "warn" :
              ["failed","invalid"].includes(status) ? "failed" : ["cancelled"].includes(status) ? "neutral" : "";
 return `<span class="pill ${mood}">${esc(label.charAt(0).toUpperCase()+label.slice(1))}</span>`;
}
function available(model) {return state.runtime.models.some(m=>m.name===model);}
function modelChip(name) {return `<span class="model-chip">${icon("chip")}${esc(name)}</span>`;}
function date(text) {return text ? new Date(text).toLocaleString(undefined,{month:"short",day:"numeric",hour:"numeric",minute:"2-digit"}) : "";}
function size(bytes) {return bytes<1e9 ? `${(bytes/1e6).toFixed(0)} MB` : `${(bytes/1e9).toFixed(1)} GB`;}
const reportCache=new Map();
let reportMission="";
function formattedResponse(text,key) {
 const previous=reportCache.get(key);
 if(previous?.text===text)return previous.html;
 const html=ApolloReport.format(text,key);
 reportCache.set(key,{text,html});
 return html;
}
function head(title,description,button="") {
 return `<div class="kicker">WORKSPACE</div><div class="page-head"><div><h1>${esc(title)}</h1><p>${esc(description)}</p></div>${button}</div>`;
}
function section(title,count,button="") {
 return `<div class="section-head"><h2>${esc(title)}${count===null?"":`<span class="count">${count}</span>`}</h2>${button}</div>`;
}
function teamIndex(agents) {
 const root=agents.find(agent=>agent.kind==="manager"), children=new Map(), people=new Map();
 for(const agent of agents){
  people.set(agent.id,agent);
  const parent=agent.reports_to ?? (agent.id===root.id?null:root.id);
  if(!children.has(parent))children.set(parent,[]);
  children.get(parent).push(agent);
 }
 return {root,children,people};
}
function topology() {
 const {root,children}=teamIndex(state.agents);
 function branch(agent,parent) {
  const reports=children.get(agent.id)||[];
  const label=parent?`${agent.name}, reports to ${parent.name}`:`${agent.name}, workforce manager`;
  return `<li><div class="org-node ${esc(agent.kind)}"><button class="org-edit" data-action="edit" data-id="${esc(agent.id)}" aria-label="Edit ${esc(label)}" title="${esc(label)}">${bot(agent.kind)}<span>${esc(agent.name)}</span></button><button class="org-add" data-action="add-report" data-id="${esc(agent.id)}" aria-label="Add direct report to ${esc(agent.name)}" title="Add direct report to ${esc(agent.name)}">${icon("plus")}</button></div>${reports.length?`<ul>${reports.map(report=>branch(report,agent)).join("")}</ul>`:""}</li>`;
 }
 return `<section class="hero-map"><div class="hero-label"><div class="panel-title">${icon("network")}<h2>Workforce topology</h2></div><span class="map-count">${state.agents.length} agents</span></div>
 <div class="org-scroll" tabindex="0" role="region" aria-label="Workforce reporting hierarchy"><ul class="org-chart">${branch(root,null)}</ul></div>
 <div class="hero-foot"><span><i class="wire-key"></i>Reports to</span><a href="#agents" class="map-extra">Manage agents</a></div></section>`;
}
function runtime() {
 const rt=state.runtime;
 return `<section class="panel runtime"><div class="panel-title">${icon("pulse")}<h2>Runtime status</h2></div><div class="runtime-engine"><span class="engine-icon">${icon("cpu")}</span><div><strong>Ollama</strong><small>Inference engine</small></div>${badge(rt.online?"Online":"Offline")}</div>
 <div class="stat-line"><span>Connection</span><b>Loopback</b></div><div class="stat-line"><span>Local models</span><b>${rt.online?rt.models.length:"—"}</b></div><div class="stat-line"><span>Mission queue</span><b>${state.runs.filter(r=>["running","queued","waiting"].includes(r.status)).length} active</b></div></section>`;
}
function agentCards(agents) {
 const {people}=teamIndex(state.agents);
 return `<div class="agent-grid">${agents.map(a=>`<article class="agent-card"><div class="card-head"><span class="avatar ${a.kind}">${bot(a.kind)}</span><button aria-label="Edit ${esc(a.name)}" title="Edit agent" class="icon-btn" data-action="edit" data-id="${a.id}">${icon("dots")}</button></div><h3>${esc(a.name)}</h3><p class="agent-role">${esc(a.role)}</p>${modelChip(a.model)}<div class="reports-label">${esc(a.reports_to?"Reports to "+people.get(a.reports_to)?.name:"Workforce lead")} · ${(a.skill_ids || []).length} skills</div><div class="card-foot">${badge(!state.runtime.online?"Offline":available(a.model)?"Ready":"Missing model")}</div></article>`).join("")}</div>`;
}
function missionBadge(r) {
 if(r.status!=="completed")return badge(r.status,r.status==="waiting"?"Waiting for Ollama":r.status);
 if(r.verification==="failed")return badge("failed","Verification failed");
 if(r.needs_review)return badge("review","Files need review");
 const labels={untested:"Files untested",passed:"Tests passed",skipped:"Tests incomplete",historical:"Prior checks recorded"};
 return badge(r.verification,labels[r.verification] || "Completed");
}
function missionList(runs) {
 if(!runs.length)return `<div class="panel empty"><strong>No missions yet</strong>Start a mission to see the crew’s assignments and results here.</div>`;
 return `<div class="panel mission-list">${runs.map(r=>`<a class="mission-row" href="#missions/${r.id}"><span class="mission-symbol">${icon("missions")}</span><span class="mission-main"><b>${esc(r.brief)}</b><small>${date(r.created)} · ${r.steps} ${r.steps===1?"step":"steps"}</small></span>${missionBadge(r)}</a>`).join("")}</div>`;
}
function runtimeNotice() {return state.runtime.online?"":`<div class="notice">${esc(state.runtime.error)} Your saved workforce and history are available.</div>`;}
function overview() {
 return head("Mission control","Manage your local AI workforce and launch team missions.",action("new-mission","New mission","plus","primary"))+runtimeNotice()+
 `<div class="hero-grid">${topology()}${runtime()}</div>`+
 section("Agent roster",state.agents.length,action("new-agent","Add agent","plus"))+agentCards(state.agents.slice(0,4))+
 (state.agents.length>4?`<a class="text-btn" href="#agents">View all ${state.agents.length} agents</a>`:"")+
 section("Recent missions",null,'<a class="text-btn" href="#missions">View all missions</a>')+missionList(state.runs.slice(0,4));
}
function agentsPage() {return head("Agents","Configure the people, roles, and models in your workforce.",action("new-agent","Add agent","plus","primary"))+runtimeNotice()+agentCards(state.agents);}
function skillsPage() {
 const docs=state.skills || [];
 return head("Skills","Write reusable instructions and assign them to the agents that should follow them.",action("new-skill","New skill","plus","primary"))+
 section("Skill library",docs.length)+`<div class="skill-grid">${docs.map(s=>{
  const members=state.agents.filter(a=>a.skill_ids?.includes(s.id)).map(a=>a.name);
  return `<article class="list-card skill-card"><div class="skill-card-top"><span class="list-icon">${icon("book")}</span><code>SKILL.md</code></div><h3>${esc(s.name)}</h3><p>${esc(s.description)}</p><div class="skill-card-foot"><span>${members.length?"Assigned to "+esc(members.join(", ")):"Unassigned"}</span>${action("edit-skill","Edit","edit","",s.id)}</div></article>`;
 }).join("")}</div>`;
}
function skillChoices(agent) {
 const selected=agent?.skill_ids ?? ["task-delivery"];
 const docs=state.skills || [];
 return `<fieldset class="agent-skills"><legend>Assigned skills</legend><p>Choose the instructions this agent should use on missions.</p>${docs.map(s=>`<label class="skill-choice"><input type="checkbox" name="skill_ids" value="${esc(s.id)}" ${selected.includes(s.id)?"checked":""} ${s.unavailable?"disabled":""}><span><strong>${esc(s.name)}</strong><small>${esc(s.description)}</small></span></label>`).join("")}</fieldset>`;
}
async function skillDialog(id="") {
 const doc=id?await api("/api/skills/"+encodeURIComponent(id)):null;
 showDialog(id?"Edit skill":"New skill",`<form id="skill-form" data-id="${esc(id)}" data-revision="${esc(doc?.revision)}"><label class="field">Skill ID<input name="skillId" value="${esc(id)}" ${id?"readonly":"autofocus"} required maxlength="80" pattern="[a-z0-9]+(\\x2d[a-z0-9]+)*" placeholder="course-design"></label><label class="field">Import a Markdown file<input type="file" name="skillFile" accept=".md,.markdown,text/markdown"></label><label class="field">SKILL.md<textarea class="skill-source" name="markdown" required rows="12" ${id?"autofocus":""} placeholder="# Course design&#10;&#10;When designing a course, begin with the learner’s grade and prior knowledge.">${esc(doc?.markdown)}</textarea></label><p class="dialog-copy">Assign this skill in the agent editor. Changes apply to future missions.</p>${actions(id?"Save skill":"Create skill")}</form>`);
}
async function importSkill(input) {
 const file=input.files[0], form=input.form;
 if(!file)return;
 const error=form.querySelector("#form-error");
 try{
  if(file.size>65536)throw Error("Choose a Markdown file up to 64 KiB.");
  const source=new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer());
  if(!source.trim() || source.includes("\0"))throw Error("Choose a nonempty UTF-8 Markdown file.");
  form.elements.markdown.value=source;
  if(!form.elements.skillId.value){
   const name=source.match(/^name:\s*([^\r\n]+)/m)?.[1] || source.match(/^#\s+([^\r\n]+)/m)?.[1] || file.name.replace(/\.(?:md|markdown)$/i,"");
   form.elements.skillId.value=name.toLowerCase().replace(/[^a-z0-9]+/g,"-").slice(0,80).replace(/^-+|-+$/g,"");
  }
  error.hidden=true;
 }catch(err){error.textContent=err.message;error.hidden=false;}
 input.value="";
}
function launchSkills(crew) {
 if(!crew.some(agent=>Array.isArray(agent.skills)))return "";
 return `<details class="list-card" data-disclosure="launch-skills"><summary>Skills at mission launch</summary>${crew.map(a=>`<div class="skill-record"><strong>${esc(a.name)}</strong><span>${a.skills?.length?a.skills.map(s=>esc(s.name)).join(", "):"No skills assigned"}</span></div>`).join("")}</details>`;
}
function modelsPage() {
 const models=state.runtime.models;
 return head("Model library","Install local weights and assign them to your agents.",action("pull","Pull model","download","primary"))+runtimeNotice()+
 section("Installed models",state.runtime.online?models.length:null)+
 (models.length?models.map(m=>`<article class="list-card item-row"><span class="list-icon">${icon("models")}</span><div class="fill"><h3>${esc(m.name)}</h3><p>${[m.parameters,m.quantization,size(m.size)].filter(Boolean).map(esc).join(" · ")}</p></div><span class="tiny-label">${state.agents.filter(a=>a.model===m.name).length} assigned</span></article>`).join(""):`<div class="panel empty">${state.runtime.online?"Pull a model to get started.":"Start Ollama to load its inventory."}</div>`)+
 (state.pulls.length ? section("Downloads",null)+state.pulls.map(p=>`<article class="list-card"><div class="title-line"><h3>${esc(p.model)}</h3>${badge(p.status)}</div><p class="muted">${esc(p.detail)}</p>${p.status==="running"&&p.total>0?`<progress max="${Number(p.total)}" value="${Number(p.completed)}"></progress><small>${size(p.completed)} / ${size(p.total)} for this layer</small>`:""}${["failed","interrupted"].includes(p.status)?action("retry-pull","Retry download","refresh","",p.model):""}</article>`).join(""):"");
}
function missionsPage() {return head("Missions","Follow the work from the first assignment to the final review.",action("new-mission","New mission","plus","primary"))+missionList(state.runs);}
function missionPage(r) {
 if(reportMission!==r.id){reportCache.clear();reportMission=r.id;}
 const active=["queued","running","waiting"].includes(r.status);
 const {people}=teamIndex(r.crew);
 const supervisors=new Map(r.crew.map(a=>[a.name,people.get(a.reports_to)?.name]));
 const resumable=r.status==="failed" && /deadline|timed out|Browser verification incomplete/i.test(r.error || "");
 const controls=active?action("cancel-mission","Cancel mission","close","",r.id):(resumable?action("resume-mission","Resume from checkpoint","refresh","",r.id):"")+action("repeat","Run again","refresh","",r.id);
 return `<a href="#missions" class="text-btn">All missions</a>`+head("Mission report",date(r.created)+" · "+r.id.slice(0,8),controls)+
 `<div class="list-card"><div class="title-line"><h2>Mission brief</h2>${missionBadge(r)}</div><p class="detail-brief">${esc(r.brief)}</p><div class="tiny-label">${icon("agents")}Eligible crew · ${r.crew.map(a=>esc(a.name)).join(", ")}</div></div>`+
 launchSkills(r.crew)+
 (r.qa_config?.repeat_of && (Object.keys(r.qa_config.suites || {}).length || r.qa_config.cases?.length)
  ? `<div class="list-card"><h3>Browser acceptance checks</h3><p>The reviewer is using the fixed checks from the <a class="text-btn" href="#missions/${esc(r.qa_config.repeat_of)}">previous mission</a>.</p></div>` : "")+
 ((r.sources||[]).length?`<details class="list-card" data-disclosure="sources"><summary>Mission sources (${r.sources.length})</summary>${r.sources.map(s=>`<h3>${esc(s.name)}</h3><pre class="pre">${esc(s.text)}</pre>`).join("")}</details>`:"")+
 ((r.expected||[]).length?`<div class="list-card"><h3>Required files</h3>${r.expected.map(esc).join(", ")}</div>`:"")+
 [...(r.inspection||[]).map(detail=>({detail,kind:"warning"})),...(r.notices||[])].map(n=>`<div class="${n.kind==="warning"?"notice":"list-card"}">${esc(n.detail)}</div>`).join("")+
 (r.error?`<div class="error">${esc(r.error)}</div>`:"")+
 (r.result?`<div class="list-card"><h2>Final answer</h2><div class="report-markdown">${formattedResponse(r.result,"final")}</div>${/\b(agent|specialist)\b/i.test(r.brief)?action("agent-from-mission","Create agent from mission","plus"):""}</div>`:"")+
 section("Execution timeline",r.steps.length)+
 (r.steps.length?r.steps.map(s=>`<article class="list-card"><div class="title-line"><h3>${esc(s.agent)} · ${esc(s.stage)}</h3>${badge(s.status)}</div><p>${esc(s.assignment)}</p><div class="tiny-label">${icon("cpu")}${esc(s.model)} · ${s.tokens} output tokens${supervisors.get(s.agent)?` · Reports to ${esc(supervisors.get(s.agent))}`:""}</div>${s.output?`<details data-disclosure="${s.id}"><summary>View step output</summary><div class="report-markdown">${formattedResponse(s.output,"step-"+s.id)}</div></details>`:""}</article>`).join(""):`<div class="panel empty">${active?"Waiting for the mission worker.":"No assignments were started."}</div>`)+
 (r.artifacts.length?section("Generated files",r.artifacts.length,`<a class="btn" href="/api/missions/${r.id}/files.zip" download>${icon("download")}Download ZIP</a>`)+r.artifacts.map(f=>`<div class="list-card item-row">${icon("folder")}<div class="fill"><strong>${esc(f.name)}</strong><p>${f.author_id&&people.has(f.author_id)?`Built by ${esc(people.get(f.author_id).name)} · `:""}${esc(f.check_result)}</p></div></div>`).join("")+`<div class="list-card"><h3>Local verification</h3>${badge(r.verification,({untested:"Tests pending",passed:"Tests passed",skipped:"Tests incomplete",failed:"Verification failed",historical:"Prior checks recorded"})[r.verification] || "Tests pending")}${(r.checks||[]).some(c=>c.label.includes("Browser QA"))?`<p>The reviewer tested the generated files in a local browser. Each round below includes its build fingerprint and observed results.</p>`:r.artifacts.some(f=>f.name.endsWith(".py"))?`<p>Run the reviewed Python tests from the project directory.</p><pre class="pre">python verify_mission.py ${r.id}</pre>`:""}</div>`:"")+
 (r.checks||[]).map((c,i)=>`<div class="list-card"><div class="title-line"><h3>${esc(c.label)}</h3>${badge(c.status)}</div><details data-disclosure="check${i}"><summary>Execution log</summary><pre class="pre">${esc(c.output)}</pre></details></div>`).join("");
}
function render(force=false) {
 const {page,id}=route(); let content;
 if(!state)return;
 if(page==="architecture")content=head("Architecture","How the local service, agents, model runtime, and storage fit together.")+`<article class="panel list-card doc">${architecture || "Loading architecture…"}</article>`;
 else if(page==="missions" && id)content=detail?.id===id ? missionPage(detail) : head("Mission report","Loading the saved mission…");
 else content=({overview,agents:agentsPage,skills:skillsPage,models:modelsPage,missions:missionsPage})[page]();
 $("#crumb").textContent=page==="missions"&&id?"Mission report":pageNames[page];
 for(const el of document.querySelectorAll("[data-nav]")){
  const active=el.dataset.nav===page;el.classList.toggle("active",active);
  if(active)el.setAttribute("aria-current","page");else el.removeAttribute("aria-current");
 }
 if(!force && content===renderKey)return;
 const expanded=[...main.querySelectorAll("details[open][data-disclosure]")].map(d=>d.dataset.disclosure);
 const wrapped=new Set([...main.querySelectorAll(".code-panel.is-wrapped")].map(p=>p.dataset.block));
 const focused=main.contains(document.activeElement) ? document.activeElement.dataset : {};
 main.innerHTML=content;renderKey=content;
 for(const d of main.querySelectorAll("details"))if(expanded.includes(d.dataset.disclosure))d.open=true;
 for(const panel of main.querySelectorAll(".code-panel"))if(wrapped.has(panel.dataset.block)){panel.classList.add("is-wrapped");panel.querySelector('[data-code="wrap"]').setAttribute("aria-pressed","true");}
 if(focused.action) [...main.querySelectorAll("[data-action]")].find(el=>el.dataset.action===focused.action && el.dataset.id===focused.id)?.focus({preventScroll:true});
}
async function refresh() {
 if(refreshing)return;refreshing=true;
 const address=location.hash;
 try{
  const {page,id}=route();
  const [workspace,mission,doc]=await Promise.all([api("/api/workspace"),
   page==="missions"&&id?api("/api/missions/"+encodeURIComponent(id)):null,
   page==="architecture"&&!architecture?fetch("/architecture.html").then(r=>{if(!r.ok)throw Error("Architecture could not be loaded.");return r.text();}):null]);
  state=workspace;
  if(doc)architecture=new DOMParser().parseFromString(doc,"text/html").querySelector("article").innerHTML;
  if(address===location.hash){detail=mission;render();}
 }catch(e){if(address===location.hash){renderKey="";main.innerHTML=`<section class="list-card"><h2>Workspace unavailable</h2><p>${esc(e.message)}</p>${action("refresh","Try again","refresh")} <a class="text-btn" href="#overview">Overview</a></section>`;}}
 finally{refreshing=false;if(address!==location.hash)refresh();}
}
function showDialog(title,inside) {
 $("#dialog-body").innerHTML=`<div class="dialog-head"><h2 id="modal-title">${esc(title)}</h2><button class="icon-btn" data-action="close" aria-label="Close dialog">${icon("close")}</button></div>${inside}`;
 dialog.setAttribute("aria-labelledby","modal-title");if(!dialog.open)dialog.showModal();
 (dialog.querySelector("[autofocus]")||dialog.querySelector("input,textarea,select"))?.focus();
}
function actions(label,other="") {return `<div class="error" id="form-error" role="alert" hidden></div><div class="dialog-actions">${other}<button type="button" class="btn" data-action="close">Cancel</button><button class="btn primary" type="submit">${esc(label)}</button></div>`;}
function reportingField(agent, initialParent) {
 const {root,children}=teamIndex(state.agents);
 if(agent?.id===root.id)return '<p class="dialog-copy">This agent leads the workforce.</p>';
 const excluded=new Set(), pending=agent?[agent]:[];
 while(pending.length){
  const item=pending.pop();
  excluded.add(item.id);
  pending.push(...(children.get(item.id)||[]));
 }
 const selected=agent?.reports_to || initialParent || root.id;
 const options=state.agents.filter(a=>!excluded.has(a.id)).map(a=>
  `<option value="${esc(a.id)}" ${a.id===selected?"selected":""}>${esc(a.name)} · ${esc(a.role)}</option>`).join("");
 return `<label class="field">Reports to<select name="reports_to" required>${options}</select></label>`;
}
function agentDialog(id, initialParent="") {
 const a=state.agents.find(agent=>agent.id===id), models=state.runtime.models;
 if(!state.runtime.online && !a){showDialog("Start Ollama",'<p class="dialog-copy">Open Ollama to select a model for the new agent.</p>'+action("close","Close","close"));return;}
 const names=models.map(m=>m.name);
 if(a && !names.includes(a.model))names.unshift(a.model);
 const choices=names.map(name=>`<option ${name===a?.model?"selected":""} value="${esc(name)}">${esc(name)}</option>`).join("");
 const download=state.runtime.online?'<option value="@pull">Pull a new model…</option>':"";
 showDialog(a?"Edit agent":initialParent?"Add direct report":"Add agent",`<form id="agent-form" data-id="${esc(id)}">
 <label class="field">Name<input name="name" required maxlength="40" autofocus value="${esc(a?.name)}" placeholder="e.g. Nova"></label>
 <label class="field">Role<input name="role" required maxlength="80" value="${esc(a?.role)}" placeholder="e.g. Technical writer"></label>
 ${reportingField(a,initialParent)}
 <label class="field">Instructions<textarea name="instructions" maxlength="2500" required placeholder="What should this agent deliver?">${esc(a?.instructions)}</textarea></label>
 ${skillChoices(a)}
 <label class="field">Ollama model<select name="model" required>${choices}${download}</select></label>
 <div id="pull-fields" ${names.length?"hidden":""}><label class="field">Model to download<input name="downloadTag" maxlength="160" ${names.length?"disabled":"required"} placeholder="qwen3:1.7b"></label><p class="dialog-copy">The agent will be saved when Ollama finishes the download.</p></div><div id="agent-progress" role="status"></div>
 ${actions(a?"Save changes":"Create agent",a&&a.kind!=="manager"?`<button type="button" class="btn danger" data-action="remove" data-id="${a.id}">Remove</button>`:"")}</form>`);
}
dialog.addEventListener("change",e=>{
 if(e.target.name==="skillFile"){importSkill(e.target);return;}
 if(e.target.name!=="model" || !$("#pull-fields"))return;
 const pulling=e.target.value==="@pull", input=$("#pull-fields input");
 $("#pull-fields").hidden=!pulling;input.disabled=!pulling;input.required=pulling;
});
async function installForAgent(form, tag) {
 const job=await api("/api/pulls","POST",{model:tag});
 while(dialog.open && form.isConnected){
  const workspace=await api("/api/workspace"), pull=workspace.pulls.find(p=>p.id===job.id);
  if(!pull)throw Error("Check the download in Model library, then select the installed model.");
  if(pull.status==="completed")return pull.model;
  if(pull.status==="failed" || pull.status==="interrupted")throw Error(pull.detail);
  form.querySelector("#agent-progress").textContent=pull.detail+(pull.total?" · "+Math.round(pull.completed*100/pull.total)+"% of layer":"");
  await new Promise(resolve=>setTimeout(resolve,1000));
 }
 return null;
}
function missionDialog(brief="",target="auto",previous={}) {
 const crew=state.agents.filter(a=>a.kind!=="manager");
 if(!crew.length){showDialog("Add a specialist",action("go-agents","Open agents","agents"));return;}
 showDialog("New mission",`<form id="mission-form"><label class="field">Mission brief<textarea name="brief" autofocus required maxlength="64000" rows="5" placeholder="Describe what you want the crew to deliver?">${esc(brief)}</textarea></label>
 <label class="field">Delegate to<select name="agent"><option value="auto">Automatic ? manager selects the crew</option>${crew.map(a=>`<option value="${esc(a.id)}" ${a.id===target?"selected":""}>${esc(a.name)} ? ${esc(a.role)}</option>`).join("")}</select></label>
 <label class="field">Deliverable<select name="output_mode">${[["auto","Automatic"],["text","Text only"],["files","Downloadable files"]].map(([v,l])=>`<option value="${v}" ${v===previous.output_mode?"selected":""}>${l}</option>`).join("")}</select></label>
 <label class="field">Required filenames (optional, one per line)<textarea name="requiredPaths" rows="2" placeholder="main.py">${esc((previous.expected||[]).join("\n"))}</textarea></label>
 <label class="field">Attach text or source files<input type="file" name="attachments" multiple></label>
 <label class="field">Browser repair model<select name="repair_model"><option value="">Use the builder’s model</option>${state.runtime.models.map(m=>`<option value="${esc(m.name)}" ${m.name===previous.qa_config?.repair_model?"selected":""}>${esc(m.name)}</option>`).join("")}</select></label>
 <label class="field">Import a public HTTPS page (optional)<input type="url" name="sourceUrl" placeholder="https://?"></label>
 ${(previous.sources||[]).map((s,i)=>`<label><input type="checkbox" name="savedSource" value="${i}" checked> Include ${esc(s.name)}</label>`).join("")}
 ${!state.runtime.online||!state.runtime.models.length?'<p class="dialog-copy">This mission will wait for a local model.</p>':""}${actions("Launch mission")}</form>`);
 $("#mission-form").savedSources=previous.sources || [];
 $("#mission-form").repeatOf=previous.id;
}
function pullDialog(tag="") {
 showDialog("Pull a model",`<p class="dialog-copy">Ollama downloads the weights once. Installed models run locally when you disconnect.</p><form id="pull-form"><label class="field">Model tag<input name="model" required autofocus maxlength="160" value="${esc(tag)}" placeholder="qwen3:1.7b"></label>${actions("Start download")}</form>`);
}
async function handleAction(actionName,id) {
 if(actionName==="close"){dialog.close();return;}
 if(actionName==="new-skill" || actionName==="edit-skill"){await skillDialog(id);return;}
 if(actionName==="add-report"){agentDialog("",id);return;}
 if(actionName==="new-agent" || actionName==="edit"){agentDialog(id||"");return;}
 if(actionName==="new-mission"){missionDialog();return;}
 if(actionName==="agent-from-mission"){
  agentDialog("");
  const form=$("#agent-form");
  if(form){
   const role=detail.brief.match(/\b(?:create|build|add)\s+(?:an?\s+)?([\w -]{1,55}?\s+(?:agent|specialist))\b/i)?.[1] || "";
   form.elements.name.value=role.trim().slice(0,40);
   form.elements.role.value=role.trim();
   form.elements.instructions.value=detail.brief.slice(0,2500);
   const model=state.runtime.models.find(m=>detail.brief.includes(m.name));
   if(model)form.elements.model.value=model.name;
   form.elements.name.focus();
  }
  return;
 }
 if(actionName==="repeat"){missionDialog(detail.brief,detail.target || "auto",detail);return;}
 if(actionName==="resume-mission"){await api("/api/missions/"+encodeURIComponent(id)+"/resume","POST",{});toast("Mission resumed.");await refresh();return;}
 if(actionName==="pull"||actionName==="retry-pull"){pullDialog(id);return;}
 if(actionName==="go-agents"){dialog.close();location.hash="agents";return;}
 if(actionName==="refresh"){await refresh();return;}
if(actionName==="remove"){
  const {people,children}=teamIndex(state.agents), agent=people.get(id);
  const reports=children.get(id)||[], parent=people.get(agent.reports_to);
  const move=reports.length?` Their ${reports.length} direct ${reports.length===1?"report will":"reports will"} move to ${esc(parent.name)}.`:"";
  showDialog("Remove agent",`<form id="remove-form" data-id="${id}"><p>Remove ${esc(agent.name)} from the workforce?${move} Saved missions keep their original crew records.</p>${actions("Remove agent")}</form>`);return;
 }
 if(actionName==="cancel-mission"){showDialog("Cancel this mission?",`<form id="cancel-form" data-id="${id}"><p>The service will disconnect the active model request. Completed steps stay in this report.</p>${actions("Cancel mission")}</form>`);}
}
document.addEventListener("click",e=>{
const control=e.target.closest("[data-code]");
 if(control){
  const panel=control.closest(".code-panel");
  if(control.dataset.code==="wrap")control.setAttribute("aria-pressed",String(panel.classList.toggle("is-wrapped")));
  else ApolloReport.copy(panel).then(()=>{control.textContent="Copied";toast("Code copied.");setTimeout(()=>control.textContent="Copy",1600);}).catch(err=>toast(err.message));
  return;
 }
 const btn=e.target.closest("[data-action]");if(btn){handleAction(btn.dataset.action,btn.dataset.id||"").catch(err=>toast(err.message));return;}
 if(e.target===dialog)dialog.close();
 if(document.body.classList.contains("nav-open") && !e.target.closest("#menu,#sidebar"))setMenu(false);
});
dialog.addEventListener("submit",async e=>{
 e.preventDefault();const form=e.target, data=Object.fromEntries(new FormData(form)), id=form.dataset.id;
 const submit=form.querySelector("[type=submit]"),error=$("#form-error");submit.disabled=true;error.hidden=true;
 try{
  let destination="";
if(form.id==="skill-form"){
   const key=data.skillId;
   await api(id?"/api/skills/"+encodeURIComponent(id):"/api/skills",id?"PUT":"POST",id?{markdown:data.markdown,revision:form.dataset.revision}:{id:key,markdown:data.markdown});
   toast(id?"Skill updated.":"Skill created.");destination="skills";
  }
  if(form.id==="agent-form"){
   data.skill_ids=new FormData(form).getAll("skill_ids");
   if(data.model==="@pull"){
    data.model=await installForAgent(form,data.downloadTag);
    if(!data.model || !dialog.open || !form.isConnected)return;
   }
   delete data.downloadTag;
   await api(id?"/api/agents/"+id:"/api/agents",id?"PUT":"POST",data);
   toast(id?"Agent updated.":"Agent added to the workforce.");destination=route().page==="overview"?"overview":"agents";
  }
  if(form.id==="mission-form"){
   data.expected=data.requiredPaths.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
   data.sources=[...form.querySelectorAll("[name=savedSource]:checked")].map(c=>form.savedSources[Number(c.value)]);
   for(const file of form.elements.attachments.files){
    if(file.size>512000)throw Error("Choose a smaller text file. Sources allow 128,000 characters combined.");
    const text=new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer());
    if(text.includes("\0"))throw Error("Choose a UTF-8 text or source file.");
    data.sources.push({name:file.name,text});
   }
   if(data.sourceUrl.trim())data.sources.push(await api("/api/sources","POST",{url:data.sourceUrl.trim()}));
   if(form.repeatOf)data.repeat_of=form.repeatOf;
   delete data.requiredPaths;delete data.attachments;delete data.sourceUrl;delete data.savedSource;
   const result=await api("/api/missions","POST",data);destination="missions/"+result.id;toast("Mission queued.");}
  if(form.id==="pull-form"){await api("/api/pulls","POST",data);destination="models";toast("Model download requested.");}
  if(form.id==="remove-form"){await api("/api/agents/"+id,"DELETE",{});toast("Agent removed.");destination="agents";}
  if(form.id==="cancel-form"){await api("/api/missions/"+id+"/cancel","POST",{});toast("Mission cancelled.");}
  dialog.close();if(destination)location.hash=destination;await refresh();
 }catch(err){error.textContent=err.message;error.hidden=false;}finally{submit.disabled=false;}
});
function setMenu(show){document.body.classList.toggle("nav-open",show);$("#menu").setAttribute("aria-expanded",String(show));}
$("#menu").addEventListener("click",()=>setMenu(!document.body.classList.contains("nav-open")));
$("#sidebar").addEventListener("click",()=>setMenu(false));
document.addEventListener("keydown",e=>{if(e.key==="Escape")setMenu(false);});
$("#nav").innerHTML=links.map(([key,title])=>`<a class="nav-item" data-nav="${key}" href="#${key}">${icon(key==="skills"?"book":key)}${title}</a>`).join("");
for(const el of document.querySelectorAll("[data-icon]"))el.outerHTML=icon(el.dataset.icon);
window.addEventListener("hashchange",()=>{setMenu(false);window.scrollTo(0,0);render(true);refresh();});
refresh();setInterval(()=>{if(!document.hidden)refresh();},4000);
