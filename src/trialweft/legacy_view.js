"use strict";
(() => {
 const $=id=>document.getElementById(id);
 const [report,template,questions,mappingTemplate,workspace]=JSON.parse($("data").textContent);
 let choices=JSON.parse(JSON.stringify(template));
 const files=report.files;
 const el=(tag,parent,text="",cls="")=>{
   const item=document.createElement(tag);
   item.textContent=text;item.className=cls;parent.append(item);
   return item;
 };
 const issue=(where,list)=>{if(list.length)el("div",where,list.join(" · "),"warn");};
 const details=(parent,label)=>{const d=el("details",parent);el("summary",d,label);return d;};
 const assignable=t=>t!=="" && t!=="-";
 const valid=t=>typeof t==="string" && (t==="" || t==="-" || /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$/.test(t));
 const conflict=f=>f.observations.some(r=>r.issues.some(t=>t.startsWith("conflicting")));
 const gap=f=>f.issues.length || f.observations.some(r=>r.issues.length);
 const total=report.summary.observations;
 const readings=files.flatMap(f=>f.observations);
 for(const [n,label] of [[report.summary.sources,"Sources"],[total,"Measurements"],
   [readings.filter(r=>r.issues.some(t=>t.startsWith("conflicting"))).length,"Conflicting rows"],
   [report.summary.missing_bytes,"Unavailable files"]]){
    const box=el("div",$("stats"));el("b",box,n);el("span",box,label);
 }
 $("pin").textContent=template.review_sha256;
 $("command").textContent="trialweft legacy apply review-dir decisions.json converted --expected "+template.review_sha256;
 function drawHistory(where,h){
   if(!h.commits.length)return;
   // Reserve each lane until its next parent appears. A second child can
   // connect to an already reserved parent without duplicating that node.
   const tipNames=new Map(),pending=new Map(),rows=[],byId=new Map();
   for(const [name,id] of Object.entries(h.heads)){
     if(!tipNames.has(id))tipNames.set(id,[]);
     tipNames.get(id).push(name);
   }
   function reserve(id,prefer){
     if(pending.has(id))return pending.get(id);
     const used=new Set(pending.values());
     const lane=[prefer,0,1,2,3].find(n=>!used.has(n));
     if(lane!==undefined)pending.set(id,lane);
     return lane;
   }
   for(const c of h.commits.slice(0,24)){
     const lane=reserve(c.id,0);
     if(lane===undefined)break;
     pending.delete(c.id);
     const row={c,lane,x:12+lane*21,y:26+rows.length*52};
     rows.push(row);byId.set(c.id,row);
     if(c.parents.some(id=>reserve(id,lane)===undefined))break;
   }
   const figure=el("figure",where,"","lineage");
   const note=rows.length<h.commits.length?" · "+rows.length+" of "+h.commits.length+" shown":"";
   el("figcaption",figure,"Lines descend to parents in ancestry order, independent of dates"+note);
   const chart=el("div",figure,"","ancestry");
   function svg(tag,attrs,parent){
     const s=document.createElementNS("http://www.w3.org/2000/svg",tag);
     for(const [key,value] of Object.entries(attrs))s.setAttribute(key,value);
     parent.append(s);return s;
   }
   const width=Math.max(...rows.map(r=>r.x))+15;
   const canvas=svg("svg",{width,height:rows.length*52,"aria-hidden":"true"},chart);
   const labels=el("ol",chart);
   const colors=["#00695f","#944720","#46599a","#813b7c"];
   for(const {c,x,y} of rows){
     for(const id of c.parents){
       const p=byId.get(id);
       if(!p||p.y<=y)continue;
       const d="M"+x+" "+y+" C"+x+" "+(y+27)+" "+p.x+" "+(y+24)+" "+p.x+" "+(y+47)+" V"+p.y;
       svg("path",{d,stroke:colors[p.lane],"stroke-width":2.5,fill:"none"},canvas);
     }
   }
   for(const {c,x,y,lane} of rows){
     const tips=tipNames.get(c.id)||[],merge=c.parents.length>1;
     svg("circle",{cx:x,cy:y,r:6,fill:merge?"white":colors[lane],stroke:colors[lane],"stroke-width":3},canvas);
     const row=el("li",labels);
     const first=el("div",row);
     el("code",first,c.id.slice(0,10)).title=c.id;
     if(merge)el("b",first,"Merge");
     if(tips.length)el("strong",first,tips.join(", ")+" · tip");
     const reach=c.branches.length>1?"Shared by ":c.branches.length?"Reachable from ":"Outside local branches";
     const info=reach+c.branches.join(", ")+(c.parents.some(id=>!byId.has(id))?" · Parent outside view":"");
     el("div",row,info);
     row.title=c.id+" · "+info;
     row.setAttribute("aria-label",[c.id.slice(0,10),tips.length?"Tip of "+tips.join(", "):"",
       merge?"Merge":"",info,"Visible parent IDs "+(c.parents.map(p=>p.slice(0,10)).join(", ")||"none")].filter(Boolean).join(". "));
   }
 }
 for(const [alias,h] of Object.entries(report.history)){
   const digest=report.collections[alias],folderName=workspace?.folders?.[digest];
   const title=folderName?folderName+" · "+alias:alias;
   $("source").add(new Option(title,alias));
   const d=details($("history"),title+" · "+h.commits.length+" commits");
   el("p",d,"Original source · "+(report.origins?.[alias]?.source??alias)+" · Collection "+digest,"code");
   issue(d,h.issues);
   drawHistory(d,h);
   for(const [branch,commit] of Object.entries(h.heads))el("p",d,branch+" · "+commit,"code");
   for(const c of h.commits)el("p",d,c.id.slice(0,12)+" → "+(c.parents.map(p=>p.slice(0,12)).join(", ")||"no visible parents")+" · "+c.branches.join(", "),"code").title=c.id;
 }
 const mappingRows=new Map(mappingTemplate.files.map(f=>[f.source+"/"+f.path,f]));
 const enabledMappings=()=>mappingTemplate.files.filter(m=>m.format);
 function showMapCount(){
   const count=enabledMappings().length;
   $("mappings").hidden=!mappingRows.size;
   $("mapcount").textContent=count+" of "+mappingRows.size+" eligible files mapped";
   $("savemap").disabled=!count;
 }
 function mapFields(parent,spec){
   const d=details(parent,"Describe this file’s measurement format");
   d.ontoggle=()=>{
     if(!d.open || d.childElementCount>1)return;
     el("p",d,"Only supply labels supported by independent evidence. A new review reads the original bytes. No existing measurements are changed.");
     const db=/[.](?:db|sqlite3?)$/i.test(spec.path);
     const menu=el("select",el("label",d,"Layout "));
     menu.add(new Option("Do not interpret",""));
     const formats=db?[["sqlite","SQLite table"]]:[["numbers","One number per line"],["pairs","Log with key=value fields"],["csv","CSV with headers"],["tsv","TSV with headers"],["jsonl","JSON Lines"]];
     for(const [k,label] of formats)menu.add(new Option(label,k));
     menu.value=spec.format;
     const body=el("div",d);
     field(body,"Metric","Use a short identifier",spec.metric,v=>spec.metric=v,true);
     field(body,"Units","Use unknown if missing",spec.units,v=>spec.units=v,true);
     field(body,"Evidence for this meaning","Source, explanation and limits",spec.basis,v=>spec.basis=v,true);
     field(body,"Reviewer (optional)","Self-reported",spec.reviewer,v=>spec.reviewer=v,true);
     if(db)field(body,"Table name","Ordinary table",spec.table,v=>spec.table=v,true);
     const cols=el("div",body);
     el("p",cols,"Enter exact source column names or log keys. For key=value logs leave command blank. Only the value column is required. Blank fields stay unknown.");
     const grid=el("div",cols,"","mapgrid");
     for(const key of ["value","run","step","seed","commit","branch","command","timestamp","script_sha256"]){
       field(grid,key+" column",key==="value"?"Required":"Optional",spec.columns[key]||"",v=>{
         if(v)spec.columns[key]=v;else delete spec.columns[key];
       },true);
     }
     function layout(){
       spec.format=menu.value;
       body.hidden=!menu.value;
       cols.hidden=menu.value==="numbers";
       showMapCount();
     }
     menu.onchange=layout;
     layout();
   };
 }
 function download(name,data){
   const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
   const link=document.createElement("a");link.href=url;link.download=name;link.click();
   setTimeout(()=>URL.revokeObjectURL(url),3000);
 }
 $("savemap").onclick=()=>{
   const rows=enabledMappings().map(m=>({...m,columns:m.format==="numbers"?{}:m.columns}));
   for(const m of rows){
     if(!m.metric.trim()||!m.basis.trim()||m.basis.length>500||!m.units.trim()||m.units.length>80||
        m.reviewer.length>100||(m.format==="pairs"&&m.columns.command)||(m.format!=="numbers"&&!m.columns.value?.trim())||(m.format==="sqlite"&&!m.table.trim())){
       $("mapmessage").textContent="Check metric, units, basis (500 characters), reviewer (100 characters) and any required columns or table for "+m.source+" / "+m.path;
       return;
     }
   }
   download("mappings.json",{schema_version:mappingTemplate.schema_version,files:rows});
   $("mapmessage").textContent="Save mappings.json privately. Repeat the same review command with --mappings mappings.json and a fresh output directory. Review the newly interpreted values and use revisit to transfer earlier assignments.";
 };
 showMapCount();
 const copies=new Map();
 for(const f of files){
   if(!f.digest)continue;
   if(!copies.has(f.digest))copies.set(f.digest,[]);
   copies.get(f.digest).push(f);
 }
 const variants=report.versions||{};
 const originText=o=>o.source+" / "+o.path+" · "+(o.commit?(o.local_origin?o.local_origin+" · ":"")+"commit "+o.commit+(o.committed_at?" · "+o.committed_at:""):
   "working copy · "+({no_match:"no match at this path",unavailable:"history unavailable",head:"matches HEAD",elsewhere:"matches earlier or other branch"}[o.status]));
 function listOrigins(parent,origins){
   for(const o of origins)el("p",parent,originText(o),"code");
 }
 if(report.summary.code){
   const c=report.summary.code;
   const bar=el("div",$("investigation"),"","spectrum");
   el("b",bar,c.distinct_versions+" code and configuration versions · "+c.working_only+" only in captured files");
   el("p",bar,c.multiple_candidates+" rows with competing versions · "+c.no_candidate+" with no match. File times and commit dates cannot identify which code ran.");
   const inventory=details(bar,"Compare code across sources");
   inventory.ontoggle=()=>{
     if(!inventory.open||inventory.childElementCount>1)return;
     for(const [alias,code] of Object.entries(report.code)){
       el("p",inventory,alias+" · HEAD "+(code.head||"unknown"),"code");
       issue(inventory,code.issues);
       if(code.local_history){
         el("p",inventory,code.local_history.commits.length+" additional local revisions from HEAD or stash history");
         issue(inventory,code.local_history.issues);
       }
     }
     const sorted=Object.entries(variants).sort((a,b)=>b[1].length-a[1].length);
     for(const [digest,origins] of sorted.slice(0,250)){
       const names=[...new Set(origins.map(o=>o.path))];
       const d=details(inventory,names.slice(0,4).join(" · ")+" · "+digest.slice(0,12)+" · "+origins.length+" sources or revisions");
       d.ontoggle=()=>{
         if(d.open && d.childElementCount===1){
           el("p",d,"SHA-256 "+digest,"code");listOrigins(d,origins);
         }
       };
     }
     if(sorted.length>250)el("p",inventory,"Showing 250 versions. The full inventory is in review.json.");
   };
 }
 function compare(parent,row,a){
   const info=row.reconstruction;
   if(!info)return;
   issue(parent,info.issues);
   if(!info.total){
     el("div",parent,"No supported code link. Check for a job receipt or a saved script. Leave attribution unknown.","warn");
     return;
   }
   const panel=details(parent,"Compare code candidates ("+info.total+")");
   panel.ontoggle=()=>{
     if(!panel.open || panel.childElementCount>1)return;
     el("p",panel,"A candidate may come from a different job. Identical content can occur in several commits. Only assessments with an explanation enter the project, each with the selected origin.");
     const ordered=Object.entries(info.candidates).sort((a,b)=>{
       const score=entry=>Number(entry[0]===row.script_sha256)*4+Number(entry[1].includes("bytes present at reported commit"))*2+
         Number(entry[0]===row.notebook?.saved_source_sha256);
       return score(b)-score(a);
     });
     for(const [digest,reasons] of ordered){
       const origins=variants[digest];
       const prev=a.assessments?.[row.id]?.[digest]||{position:"",note:"",origin:origins.length===1?0:-1};
       const card=el("div",panel,"","variant");
       el("strong",card,[...new Set(origins.map(o=>o.path))].slice(0,3).join(" · ")+" · "+origins.length+" recorded origin"+(origins.length===1?"":"s"));
       el("div",card,reasons.join(" · "),"tag");
       el("div",card,digest,"code");
       const all=details(card,"Check working copies and commits");
       all.ontoggle=()=>{if(all.open&&all.childElementCount===1)listOrigins(all,origins);};
       const origin=el("select",el("label",card,"Cite this origin"));
       if(origins.length>1)origin.add(new Option("Choose an origin to cite","-1"));
       origins.forEach((o,i)=>{
         const label=o.commit&&o.commit===row.commit.toLowerCase()?"Reported commit · ":"";
         origin.add(new Option(label+originText(o),String(i)));
       });
       origin.value=String(prev.origin);
       const position=el("select",el("label",card,"Your assessment"));
       for(const [id,text] of [["","No assessment"],["possible","Possible"],["unlikely","Unlikely"],["undetermined","Still unresolved"]])
         position.add(new Option(text,id));
       position.value=prev.position;
       function save(){
         if(!a.assessments)a.assessments={};
         const all=a.assessments[row.id]??={};
         if(prev.position||prev.note)all[digest]=prev;
         else delete all[digest];
         if(!Object.keys(all).length)delete a.assessments[row.id];
       }
       origin.onchange=()=>{prev.origin=Number(origin.value);save();};
       position.onchange=()=>{prev.position=position.value;save();};
       field(card,"Why?","Evidence, contradictions or uncertainties",prev.note,text=>{prev.note=text;save();},true);
     }
   };
 }
 // Group on literal evidence only. Reject shell syntax, incomplete quotes,
 // expansions and repeated flags instead of guessing the resulting arguments.
 function commandLabels(command){
   const options=new Map(),tokens=/(?:^| +)((?:[^ "'\\$`;|&<>#*?]|"[^"\\$`]*"|'[^']*')+)(?= |$)/gy;
   const text=command.trim(),words=[];
   while(tokens.lastIndex<text.length){
     const part=tokens.exec(text);
     if(!part)return {};
     words.push(part[1].replace(/"([^"]*)"|'([^']*)'/g,(_,a,b)=>a??b));
   }
   for(let i=0;i<words.length;i++){
     if(words[i]==="--")break;
     const flag=/^--(dataset|data|config|pipeline)(?:=(.*))?$/.exec(words[i]);
     if(!flag)continue;
     const name=flag[1]==="data"?"dataset":flag[1];
     const value=flag[2]??words[i+1];
     if(options.has(name)||!value?.trim()||value.startsWith("-"))return {};
     options.set(name,value);
     if(flag[2]===undefined)i++;
   }
   const pipeline=["pipeline","config"].filter(k=>options.has(k)).map(k=>"--"+k+" "+options.get(k));
   return {dataset:options.get("dataset"),pipeline:pipeline.join(" · ")};
 }
 const roles={unknown:"Unclassified",parameters:"Parameters / sweep",labels:"Label map",data:"Data / checkpoint",code:"Code",commands:"Run instructions",results:"Results",reference:"Reference"};
 const reusable=role=>["parameters","data","labels","code"].includes(role);
 const reference=a=>a.role&&!["unknown","results"].includes(a.role);
 const candidates=new Map(files.map(f=>[f.id,f]));
 const infoCount=files.reduce((n,f)=>n+(f.trace?.commands.length||0),0);
 const missingCount=files.reduce((n,f)=>n+(f.trace?.links.filter(c=>!c.candidates.length).length||0),0);
 $("traceinfo").textContent=files.some(f=>f.trace)?
   infoCount+(infoCount===1?" documented command · ":" documented commands · ")+missingCount+(missingCount===1?" unresolved path. ":" unresolved paths. ")+"Suggestions need review.":
   "Choose roles below to keep inputs separate from measurements.";
 function reviewRole(article,f,a){
   const hints=f.trace;
   const pane=el("div",article,"","file-role");
   const fields=el("div",pane,"","inputs");
   const role=el("select",el("label",fields,"File role"));
   role.className="role";
   for(const [key,value] of Object.entries(roles))role.add(new Option(value,key));
   role.value=a.role||"unknown";
   const hint=el("div",fields);
   if(hints&&hints.role!=="unknown")el("b",hint,"Suggested · "+roles[hints.role]);
   if(hints)el("p",hint,hints.reasons.join(" · "));
   role.onchange=()=>{
     const block=![ "unknown","results" ].includes(role.value);
     if(block&&[a.overrides,a.annotations,a.assessments].some(v=>v&&Object.keys(v).length)){
       role.value=a.role||"unknown";issue(pane,["Clear row edits before choosing an input or reference role."]);return;
     }
     if(a.version&&!reusable(role.value)&&!confirm("Clear this reusable version name?")){
       role.value=a.role;return;
     }
     a.role=role.value;
     if(!reusable(a.role))delete a.version;
     refresh();
   };
   if(reference(a)&&f.observations.length)el("p",pane,"Excluded "+f.observations.length+" potential measurements. The trajectory will receive a file reference.");
   if(reusable(a.role)){
     field(pane,"Reusable input name (optional)","e.g. detector-config",a.version||"",v=>a.version=v);
     el("p",pane,"A name copies the exact bytes into a version for future studies. Use the same name to group files from one source, role and trajectory. Leave blank for a reference only.");
   }
   if(!hints)return;
   for(const cmd of hints.commands){
     el("b",pane,"Recorded command · "+cmd.locator);
     el("pre",pane,cmd.text,"code");
   }
   if(hints.commands.length)el("p",pane,"A recorded command does not prove execution. Choose Run instructions to keep these excerpts in the graph.");
   if(!hints.links.length)return;
   const box=details(pane,"Inspect file references · "+hints.links.length);
   box.open=hints.links.length<=4;
   el("p",box,"Choose a candidate only when supported. Assign both files to the same trajectory. Links remain unverified.");
   hints.links.forEach((link,i)=>{
     const title=link.path+" · "+roles[link.role];
     if(!link.candidates.length){issue(box,["No matching file in this review · "+title]);return;}
     const select=el("select",el("label",box,title));
     select.className="binding";
     select.add(new Option("Unresolved · "+link.candidates.length+(link.candidates.length===1?" candidate":" candidates"),""));
     for(const id of link.candidates){
       const target=candidates.get(id);
       select.add(new Option(target.source+" / "+target.path+" · "+target.digest.slice(0,10),id));
     }
     select.value=a.bindings?.[i]||"";
     select.onchange=()=>{
       if(!a.bindings)a.bindings={};
       if(select.value)a.bindings[i]=select.value;else delete a.bindings[i];
     };
   });
 }
 const facets=["dataset","pipeline","branch"];
 const labels=new Map(readings.map(r=>[r,{...commandLabels(r.command),branch:r.branch}]));
 for(const key of facets){
   const counts=new Map();
   for(const label of labels.values()){
     const name=label[key]||"";
     counts.set(name,(counts.get(name)||0)+1);
   }
   for(const name of [...counts.keys()].sort()){
     $(key).add(new Option((name||"Unknown")+" ("+counts.get(name)+")",name||" "));
   }
   $(key).onchange=refresh;
 }
 const folder=f=>f.source+" / "+(f.path.slice(0,f.path.lastIndexOf("/")+1)||".");
 for(const name of new Set(files.map(folder)))$("folder").add(new Option(name,name));
 $("folder").onchange=refresh;
 const versions=new Map();
 for(const f of files){
   if(!f.digest)continue;
   if(!versions.has(f.path))versions.set(f.path,new Set());
   versions.get(f.path).add(f.digest);
 }
 const shared=f=>f.digest&&copies.get(f.digest).length>1;
 const different=f=>f.digest&&versions.get(f.path).size>1;
 const positions=new Map(files.map((f,i)=>[f,i]));
 const heldBack=(file,row)=>!file.digest||shared(file)||
   (file.trace?.reasons.some(t=>t.includes("Check the file")||t.includes("Conflicting role"))&&
     choices.files[positions.get(file)].role!=="results")||
   row.issues.some(t=>t.startsWith("conflicting")||t.includes("possible duplicate"));
 $("triage").onchange=refresh;
 const visible=new Map();
 let pending=[],undo=[],trajectories=new Set();
 function preview(){
   const groups=new Map();
   let rows=0,kept=0,held=0;
   pending=[];
   for(const [i,hits] of visible){
     const f=files[i],a=choices.files[i],name=folder(f);
     if(!groups.has(name))groups.set(name,{files:0,shared:0,different:0,rows:0,fill:0,
       datasets:new Set(),pipelines:new Set()});
     const group=groups.get(name);
     group.files++;
     if(shared(f))group.shared++;
     if(different(f))group.different++;
     group.rows+=hits.length;rows+=hits.length;
     const ids=[];
     for(const row of hits){
       const label=labels.get(row);
       if(label.dataset)group.datasets.add(label.dataset);
       if(label.pipeline)group.pipelines.add(label.pipeline);
       if(a.trajectory||Object.hasOwn(a.overrides,row.id))kept++;
       else if(heldBack(f,row))held++;
       else ids.push(row.id);
     }
     group.fill+=ids.length;
     if(ids.length===f.observations.length&&ids.length)pending.push([a,"trajectory",ids.length]);
     else for(const id of ids)pending.push([a.overrides,id,1]);
   }
   $("folders").replaceChildren();
   for(const [name,group] of groups){
     const tr=el("tr",$("folders"));
     const cell=el("th",tr);cell.scope="row";
     const focus=el("button",cell,name);
     const folderName=workspace?.folders?.[report.collections[name.split(" / ")[0]]];
     if(folderName)el("div",cell,"Collection · "+folderName,"code");
     focus.setAttribute("aria-pressed",String($("folder").value===name));
     focus.onclick=()=>{
       $("folder").value=$("folder").value===name?"":name;
       refresh();$("folder").focus({preventScroll:true});
     };
     const describe=(values,label)=>values.size===1?[...values][0]:values.size+" "+label;
     if(group.datasets.size||group.pipelines.size)el("div",cell,[
       group.datasets.size?describe(group.datasets,"datasets"):"",
       group.pipelines.size?describe(group.pipelines,"pipelines"):""
     ].filter(Boolean).join(" · "),"code");
     for(const n of [group.files,group.shared,group.different,group.rows,group.fill])el("td",tr,n);
   }
   $("preview").textContent=rows+" matching rows · "+(rows-kept-held)+" to fill · "+kept+" prior choices · "+held+" need individual review";
   $("undo").disabled=!undo.length;
   checkTarget();
 }
 function checkTarget(){
   const name=$("target").value;
   const unavailable=name!=="-"&&name&&!trajectories.has(name)&&(trajectories.size>=64||
     [...trajectories].some(t=>t.toLowerCase()===name.toLowerCase()));
   const error=unavailable?"Use an existing spelling or up to 64 distinct trajectories.":
     valid(name)?"":"Start with a letter or digit. Only letters, digits, dots, underscores and dashes are allowed.";
   $("target").setCustomValidity(error);
   $("fill").disabled=!name||!!error||!pending.length;
   $("fill").textContent=name==="-"?"Defer unassigned":"Fill unassigned";
   $("batcherror").textContent=error;
 }
 $("target").oninput=checkTarget;
 $("fill").onclick=()=>{
   const name=$("target").value;
   if($("fill").disabled)return;
   let count=0;
   undo=pending.map(([obj,key,n])=>{
     const previous=obj[key];
     obj[key]=name;count+=n;
     return {obj,key,name,previous};
   });
   refresh();
   $("batchstatus").textContent=count+(name==="-"?" rows deferred.":" rows assigned to "+name+".")+" Save your decisions to keep this change.";
   $("target").value="";checkTarget();
 };
 $("undo").onclick=()=>{
   for(const {obj,key,name,previous} of undo){
     if(obj[key]!==name)continue; // Keep subsequent edits and all notes.
     if(previous===undefined)delete obj[key];else obj[key]=previous;
   }
   undo=[];refresh();
   $("batchstatus").textContent="Last fill undone. Other edits are preserved.";
 };
 function resetFilters(){
   for(const key of [...facets,"folder","question","source","search","filter","triage"])$(key).value="";
   $("unique").checked=false;
 }
 $("reset").onclick=()=>{resetFilters();refresh();};
 function progress(){
   let count=0,refs=0,eligible=0; const names=new Set();
   files.forEach((f,i)=>{
     const a=choices.files[i];
     if(f.digest && (reference(a)||!f.observations.length) && assignable(a.trajectory)){refs++;names.add(a.trajectory);}
     if(reference(a))return;
     eligible+=f.observations.length;
     for(const r of f.observations){
       const dest=a.overrides[r.id]??a.trajectory;
       if(assignable(dest)){count++;names.add(dest);}
     }
   });
   $("progress").textContent=count+" / "+eligible+" rows assigned · "+refs+" file references · "+names.size+" trajectories";
   trajectories=names;
   $("known").replaceChildren(...[...names].map(name=>new Option(name,name)));
   preview();
 }
 function field(parent,label,placeholder,value,update,note=false){
   const input=el("input",el("label",parent,label));
   input.placeholder=placeholder;input.value=value;input.maxLength=note?1000:64;
   input.oninput=()=>{
     input.setCustomValidity(note||valid(input.value)?"":"Use a short alias, blank or dash");
     update(input.value);progress();
   };
 }
 function measurements(d,rows,a){
   let start=0;
   const pager=el("div",d,"","row");
   if(rows.length<=40)pager.hidden=true;
   const previous=el("button",pager,"Previous"),count=el("span",pager,"","count"),next=el("button",pager,"Next");
   const list=el("div",d);
   function show(){
     list.replaceChildren();
     previous.disabled=start===0;next.disabled=start+40>=rows.length;
     count.textContent=(start+1)+"–"+Math.min(start+40,rows.length)+" of "+rows.length;
     for(const row of rows.slice(start,start+40))measurement(list,row,a);
   }
   previous.onclick=()=>{start-=40;show();};
   next.onclick=()=>{start+=40;show();};
   show();
 }
 function measurement(d,row,a){
     const box=el("div",d,"","observation"),left=el("div",box);
     el("strong",left,row.metric+" = "+row.value+" · "+(row.run||"unknown run"));
     el("div",left,[row.locator,"step "+(row.step??"unknown"),"seed "+(row.seed??"unknown"),row.branch].filter(Boolean).join(" · "),"code");
     if(row.notebook){
       el("div",left,"Saved cell · execution count "+(row.notebook.execution_count??"unknown"),"code");
       if(row.notebook.saved_source_sha256)el("div",left,"Saved source SHA-256 "+row.notebook.saved_source_sha256,"code");
     }
     if(row.script_sha256)el("div",left,"Reported script SHA-256 "+row.script_sha256,"code");
     if(row.reported_time)el("div",left,"Reported time "+row.reported_time,"code");
     if(row.commit)el("div",left,"Commit "+row.commit,"code");
     if(row.command)el("div",left,"Reported command · "+row.command,"code");
     for(const [alias,refs] of Object.entries(row.reachable_from))el("div",left,"Reachable from "+alias+" · "+refs.join(", "));
     issue(left,row.issues);
     compare(left,row,a);
     const context=details(left,row.leads.length?"Check related excerpts and add context":"Add context or cite another file");
     context.ontoggle=()=>{
       if(!context.open || context.childElementCount>1)return;
       const prior=a.annotations?.[row.id] || {note:"",support:""};
       if(row.leads.length){
         el("p",context,"Matching identifiers are leads only. A reused label can refer to another job. Check the excerpt before citing it.");
         for(const [i,label] of row.leads){
           const other=files[i];
           const d=details(context,other.source+" / "+other.path+" · mentions "+label);
           el("pre",d,other.preview,"code");
           const cite=el("button",d,"Choose as supporting file");
           cite.onclick=()=>{select.value=other.id;prior.support=other.id;save();};
         }
       }
       const label=el("label",context,"Optional supporting file ");
       const select=el("select",label);
       select.add(new Option("No supporting file",""));
       for(const source of files)if(source.digest)
         select.add(new Option(source.source+" / "+source.path,source.id));
       select.value=prior.support;
       function save(){
         if(!a.annotations)a.annotations={};
         if(prior.note || prior.support)a.annotations[row.id]=prior;
         else delete a.annotations[row.id];
       }
       select.onchange=()=>{prior.support=select.value;save();};
       field(context,"Unverified reviewer context","What is known or still uncertain?",prior.note,v=>{prior.note=v;save();},true);
       el("div",context,"Notes stay separate from recorded values. A citation includes its path and digest.","code");
     };
     field(box,"Override this row","Inherit or - to defer",a.overrides[row.id]||"",v=>{
       if(v)a.overrides[row.id]=v;else delete a.overrides[row.id];
     });
 }
 for(const q of questions)$("question").add(new Option(q.question+" ("+q.files.length+(q.files.length===1?" file)":" files)"),q.id));
 const fileName=f=>f.source+"/"+f.path;
 let changed=new Map(),retimed=new Set();
 const paths=new Set(files.map(fileName));
 function fileEntry(entry){
   if(typeof entry?.source!=="string"||typeof entry.path!=="string"||entry.source.includes("/")||
      entry.source.length>64||entry.path.length>4096)throw Error();
   return fileName(entry);
 }
 function list(items,limit=512){
   if(!Array.isArray(items)||items.length>limit)throw Error();
   return items;
 }
 function loadChanges(result){
     if(result.review_sha256!==template.review_sha256)throw Error();
     const pending=new Map(),times=new Set(list(result.mtime_changes).map(fileEntry));
     for(const change of list(result.changes)){
       const key=fileEntry(change);
       const why=list(change.reasons,16);
       if(!why.length||why.some(r=>typeof r!=="string"||r.length>256))throw Error();
       const leads=list(change.prior_examples??[],8).map(fileEntry);
       pending.set(key,{why,leads});
     }
     const affected=list(result.needs_review).map(fileEntry);
     const absent=list(result.removed).map(fileEntry);
     if(affected.length!==pending.size||affected.some(k=>!pending.has(k))||
        [...pending.keys(),...times].some(k=>!paths.has(k)))throw Error();
     changed=pending;retimed=times;
     $("changed").disabled=false;$("retimed").disabled=false;
     $("removed").replaceChildren();
     if(absent.length){
       const block=details($("removed"),"Paths no longer in this review · "+absent.length);
       for(const path of absent)el("div",block,path,"code");
     }
     $("changenotice").textContent=changed.size+" need review · "+times.size+" file time changes · "+absent.length+
       " removed paths. Use the filters below to switch views.";
     resetFilters();
     $("filter").value=changed.size?"changed":"";
     refresh();
 }
 $("changes").onchange=async()=>{
   try{
     const file=$("changes").files[0];
     if(!file||file.size>16777216)throw Error();
     loadChanges(JSON.parse(await file.text()));
   }catch{
     $("changenotice").textContent="Could not load this report. Use changes.json from a revisit of this exact review. The current view is unchanged.";
   }
 };
 const searchable=values=>values.filter(v=>v!=null).join(" ").toLowerCase();
 const searchIndex=files.map(f=>({
   file:searchable([f.path,f.source,f.digest,...(f.trace?.commands.map(c=>c.text)||[]),...(f.trace?.links.map(l=>l.path)||[]),f.observations.length?null:f.preview,...f.issues]),
   rows:f.observations.map(r=>searchable([r.run,r.metric,r.value,r.branch,r.command,r.locator,r.commit,r.reported_time,r.script_sha256,r.notebook?.saved_source_sha256,
     "step "+r.step,"seed "+r.seed,...r.issues,...Object.keys(r.reconstruction?.candidates||{})]))
 }));
 function refresh(){
   const container=$("records");container.replaceChildren();
   visible.clear();
   const selected=facets.filter(key=>$(key).value).map(key=>[key,$(key).value]);
   const directory=$("folder").value,triage=$("triage").value;
   const q=$("search").value.toLowerCase().trim(),source=$("source").value,filter=$("filter").value;
   const displayed=new Set();
   const prompt=questions.find(v=>v.id===$("question").value);
   $("next").textContent=prompt?prompt.question+" "+prompt.next_step:"Choose a question to see the affected files and a suggested next step.";
   files.forEach((f,i)=>{
     const whole=searchIndex[i].file.includes(q);
     const hits=reference(choices.files[i])?[]:f.observations.filter((row,j)=>(whole||searchIndex[i].rows[j].includes(q))&&
       (!triage||heldBack(f,row)===(triage==="held"))&&
       selected.every(([key,value])=>(labels.get(row)[key]||" ")===value));
     if((prompt && !prompt.files.includes(f.id))||(source && f.source!==source)||
       (directory&&folder(f)!==directory)||(!hits.length&&(!whole||selected.length||triage))||
       (filter==="instructions"&&!f.trace?.commands.length)||
       (filter==="links"&&!f.trace?.links.length)||
       (filter==="unresolved"&&!f.trace?.links.some(l=>!l.candidates.length))||
       (filter==="inputs"&&!reusable(choices.files[i].role)&&!reusable(f.trace?.role))||
       (filter==="changed"&&!changed.has(fileName(f)))||
       (filter==="retimed"&&!retimed.has(fileName(f)))||
       (filter==="code"&&!f.observations.some(r=>r.reconstruction?.total>1))||
       (filter==="orphan"&&!f.observations.some(r=>r.reconstruction?.total===0))||
       (filter==="unparsed"&&(!f.digest||f.observations.length))||
       (filter==="revised"&&!f.issues.some(s=>s.includes("changed numbers")))||
       (filter==="conflict"&&!conflict(f))||(filter==="gaps"&&!gap(f))||(filter==="missing"&&f.digest))return;
     if($("unique").checked&&f.digest&&displayed.has(f.digest))return;
     displayed.add(f.digest);
     visible.set(i,hits);
     const a=choices.files[i],article=el("article",container),header=el("div",article,"","row");
     el("span",header,f.source,"source");
     el("span",header,f.digest?reference(a)?"Reference · "+f.size+" bytes":f.observations.length+(f.observations.length===1?" observation · ":" observations · ")+f.size+" bytes":"Unavailable","count");
     el("strong",article,f.path);
     const update=changed.get(fileName(f));
     if(update){
       issue(article,["Review again",...update.why]);
       if(update.leads.length){
         el("p",article,"Same bytes in the prior review. Check whether these paths refer to the same job.");
         for(const lead of update.leads)el("div",article,lead,"code");
       }
     }
     if(retimed.has(fileName(f)))el("div",article,"File time changed. Recheck any assumptions based on dates.","count");
     if(f.digest)el("div",article,f.digest,"code");
     if(f.mtime_ns){
       const t=new Date(Number(f.mtime_ns)/1e6);
       if(Number.isFinite(t.getTime()))el("div",article,"File modified "+t.toISOString()+" · copying can change this time","code");
     }
     if(different(f)){
       const group=details(article,versions.get(f.path).size+" versions at this path across sources");
       group.ontoggle=()=>{
         if(group.open&&group.childElementCount===1)for(const other of files)
           if(other.path===f.path&&other.digest)el("p",group,other.source+" · "+other.digest,"code");
       };
     }
     if(shared(f)){
       const group=details(article,copies.get(f.digest).length+" files share these bytes");
       group.ontoggle=()=>{
         if(group.open&&group.childElementCount===1)for(const match of copies.get(f.digest))el("p",group,match.source+" / "+match.path,"code");
       };
     }
     issue(article,f.issues);
     if(f.interpretation){
       const m=f.interpretation;
       el("p",article,"Reviewer interpretation · "+m.metric+" · "+m.units+" · "+m.basis);
     }
     if(f.preview)el("pre",details(article,"Read untrusted excerpt"),f.preview,"code");
     if(!f.digest)return;
     reviewRole(article,f,a);
     const mapping=mappingRows.get(f.source+"/"+f.path);
     if(mapping&&!reference(a))mapFields(article,mapping);
     const filtered=!reference(a)&&hits.length!==f.observations.length;
     if(filtered)el("div",article,"Showing "+hits.length+" matching rows. The file trajectory and file note apply to all "+f.observations.length+" rows, including hidden rows.","warn");
     const inputs=el("div",article,"","inputs");
     field(inputs,"File trajectory","Leave unassigned",a.trajectory,v=>a.trajectory=v);
     field(inputs,"Reviewer note for this file","What supports this grouping?",a.note,v=>a.note=v,true);
     if(!reference(a)&&f.observations.length){
       const d=details(article,conflict(f)?"Review conflicting measurements":"Inspect measurements and split rows");
       d.ontoggle=()=>{if(d.open && d.childElementCount===1)measurements(d,hits,a);};
       if((files.length<=64&&conflict(f)&&hits.length<=40)||(filtered&&hits.length<=10))d.open=true;
     }
   });
   $("result").textContent=container.childElementCount+" of "+files.length+" files";
   progress();
 }
 const record=value=>!!value&&typeof value==="object"&&!Array.isArray(value);
 function validate(data){
   if(data.schema_version!==template.schema_version||data.review_sha256!==template.review_sha256||
      Object.keys(data).length!==3||!Array.isArray(data.files)||data.files.length!==files.length)throw Error();
   const names=new Set();
   files.forEach((f,i)=>{
     const a=data.files[i],ids=new Set(f.observations.map(r=>r.id));
     if(Object.keys(a).some(key=>!Object.hasOwn(template.files[i],key)&&!["assessments","annotations","role","version","bindings"].includes(key))||
        ["assessments","annotations"].some(key=>Object.hasOwn(a,key)&&!record(a[key])))throw Error();
     if(a.role!==undefined&&!Object.hasOwn(roles,a.role))throw Error();
     if(a.version!==undefined&&(typeof a.version!=="string"||!valid(a.version)||a.version==="-"||!reusable(a.role)))throw Error();
     if(a.bindings!==undefined&&(!record(a.bindings)||Object.entries(a.bindings).some(([k,id])=>
       !/^\d+$/.test(k)||!f.trace?.links[k]?.candidates.includes(id))))throw Error();
     if(a.assessments){
       for(const [id,items] of Object.entries(a.assessments)){
         const info=f.observations.find(r=>r.id===id)?.reconstruction;
         if(!info||!record(items))throw Error();
         for(const [digest,v] of Object.entries(items)){
           if(!Object.hasOwn(info.candidates,digest)||Object.keys(v).length!==3||!["possible","unlikely","undetermined"].includes(v.position)||
             typeof v.note!=="string"||!v.note.trim()||v.note.length>1000||!Number.isInteger(v.origin)||
             v.origin<0||v.origin>=variants[digest].length)throw Error();
         }
       }
     }
     if(a.annotations && Object.entries(a.annotations).some(([id,v])=>!ids.has(id)||Object.keys(v).length!==2||
        typeof v.note!=="string"||!v.note.trim()||v.note.length>1000||
        (v.support!==""&&!files.some(file=>file.digest && file.id===v.support))))throw Error();
     if(a.id!==f.id||a.path!==f.path||a.source!==f.source||!valid(a.trajectory)||
        typeof a.note!=="string"||a.note.length>1000||(!f.digest&&assignable(a.trajectory))||!record(a.overrides)||
        Object.entries(a.overrides).some(([key,v])=>!ids.has(key)||!valid(v)))throw Error();
     if(reference(a)&&(Object.keys(a.overrides).length||Object.keys(a.annotations||{}).length||Object.keys(a.assessments||{}).length))throw Error();
     if(!ids.size&&assignable(a.trajectory))names.add(a.trajectory);
     for(const id of ids){
       const dest=a.overrides[id]??a.trajectory;
       if(assignable(dest))names.add(dest);
     }
   });
   if(names.size>64||new Set([...names].map(name=>name.toLowerCase())).size!==names.size)throw Error();
 }
 $("download").onclick=()=>{
   try{validate(choices);}catch{$("message").textContent="Check trajectory names and add a note for each supporting reference. Each code assessment needs an origin, position and explanation.";return;}
   download("decisions.json",choices);
   $("message").textContent="Requested decisions.json. Save it privately, then follow the instructions above to apply it.";
 };
 function load(data){
   const copy=JSON.parse(JSON.stringify(data));
   validate(copy);
   choices=copy;undo=[];$("batchstatus").textContent="";$("target").value="";refresh();
 }
 if($("recovery-actions"))window.trialweftReview={
   choices(){validate(choices);return JSON.parse(JSON.stringify(choices));},load,loadChanges
 };
 $("load").onchange=async()=>{
   try{
     const file=$("load").files[0];if(!file||file.size>33554432)throw Error();
     load(JSON.parse(await file.text()));$("message").textContent="Choices loaded.";
   }catch{$("message").textContent="Could not load choices. Use a valid file from this exact review.";}
 };
 $("question").onchange=refresh;$("unique").onchange=refresh;
 $("search").oninput=refresh;$("source").onchange=refresh;$("filter").onchange=refresh;
 refresh();
})();
