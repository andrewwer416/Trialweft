"use strict";
(() => {
 const $=id=>document.getElementById(id);
 const add=(parent,tag,text="")=>{
   const node=document.createElement(tag);node.textContent=text;parent.append(node);return node;
 };
 const sizes=n=>n>=1048576?(n/1048576).toFixed(1)+" MiB":n>=1024?Math.ceil(n/1024)+" KiB":n+" B";
 const selection=new Set();
 let inventory=[],matches=[],start=0,only=false;
 const sources=()=>[...$("folders").querySelectorAll("input:checked")].map(box=>box.value);
 async function request(action,body,fn){
   $("message").textContent=action==="prepare"?"Checking collections and preparing review…":"Loading…";
   document.querySelectorAll("article").forEach(node=>node.inert=true);
   try{
     const res=await fetch("/recovery/"+action,{method:"POST",headers:{"Content-Type":"application/json","X-Trialweft":"workspace"},body:JSON.stringify(body)});
     const data=await res.json();
     if(!res.ok){$("message").textContent=data.error;return;}
     $("message").textContent="";fn(data);
   }catch{$("message").textContent="Could not reach the workspace. Reload to check saved reviews.";}
   finally{document.querySelectorAll("article").forEach(node=>node.inert=false);}
 }
 function checkbox(parent,name,caption,value,onchange){
   const label=add(parent,"label");label.className="pick";
   const box=add(label,"input");box.type="checkbox";box.value=value;box.onchange=()=>onchange(box.checked);
   const copy=add(label,"div",name);if(caption)add(copy,"small",caption);
   return box;
 }
 const matchingFolders=()=>[...$("folders").querySelectorAll("label:not([hidden]) input")];
 function reset(){
   const n=sources().length,shown=matchingFolders();
   $("pick").hidden=true;$("scan").disabled=!n||n>64;
   $("chosen").textContent=n+" selected · 64 max";
   $("all").disabled=!shown.length;
   $("all").textContent=shown.every(box=>box.checked)?"Clear matching folders":
     $("folder-query").value?"Select matching folders":"Select all folders";
 }
 $("folder-query").oninput=()=>{
   const value=$("folder-query").value.trim().toLowerCase();
   for(const label of $("folders").children)label.hidden=!label.textContent.toLowerCase().includes(value);
   reset();
 };
 $("all").onclick=()=>{
   const shown=matchingFolders(),select=shown.some(box=>!box.checked);
   shown.forEach(box=>box.checked=select);reset();
 };
 function load(data){
   $("previous").hidden=!data.sessions.length;
   for(const item of data.sessions){
     const entry=add($("sessions"),"div");entry.className="entry";
     const title=add(entry,"b",item.name);add(title,"small"," · "+item.files+" files · "+item.observations+" measurements · "+new Date(item.time*1000).toLocaleString());
     const url="/recovery/"+item.id;
     add(entry,"a",item.project?"Review":"Resume review").href=url;
     if(item.saved){
       $("prior-settings").hidden=false;
       $("prior").add(new Option(item.name+" · "+new Date(item.time*1000).toLocaleString()+" · "+item.id.slice(0,8),item.id));
     }
     if(item.project){
       add(entry,"a","Summary").href=url+"/summary";
       add(entry,"a","Explore graph").href=url+"/knowledge";
       add(entry,"a","Open project").href="/projects/"+item.project;
     }
   }
   for(const [alias,name] of Object.entries(data.sources))checkbox($("folders"),name,alias===name?"":"Source · "+alias,alias,reset);
   $("folder-query").hidden=$("folders").childElementCount<=8;
   if(!$("folders").childElementCount){
     $("intro").textContent=data.warning||"No source folders yet. Add related folders on your server to begin.";
     $("help").open=true;$("scan-actions").remove();
   }
 }
 function update(){
   let n=0,bytes=0;
   for(const row of selection){n+=row.count;bytes+=row.bytes;}
   $("selection").textContent=n+" files selected · "+sizes(bytes)+(n>512?" · Narrow your selection":"");
   $("prepare").disabled=!n||n>512||!$("name").value.trim();
 }
 function show(){
   const q=$("path").value.trim().toLowerCase(),kind=$("kind").value,source=$("origin").value;
   matches=inventory.filter(r=>(!only||selection.has(r))&&(!kind||kind===r.kind)&&(!source||source===r.source)
       &&(!q||(r.source+"/"+r.path).toLowerCase().includes(q)));
   if(start>=matches.length)start=0;
   const list=$("inventory");list.replaceChildren();
   for(const r of matches.slice(start,start+100)){
     const desc=r.kind==="collection"?r.count+" files · SHA-256 "+r.key:r.kind;
     const box=checkbox(list,r.source+" / "+r.path,desc,r.key,checked=>{
       if(checked)selection.add(r);else selection.delete(r);
       if(only)show();else update();
     });
     box.checked=selection.has(r);add(box.parentElement,"small",sizes(r.bytes));
   }
   list.scrollTop=0;
   $("page").textContent=matches.length?(start+1)+"–"+Math.min(start+100,matches.length)+" of "+matches.length:"No matches";
   $("back").disabled=!start;$("next").disabled=start+100>=matches.length;
   $("select").textContent="Select all "+matches.length+" matches";$("select").disabled=!matches.length||matches.length>512;
   $("only").textContent=only?"Show all":"Show selected";update();
 }
 function menu(id,label,key){
   $(id).replaceChildren(new Option(label,""));
   for(const val of [...new Set(inventory.map(r=>r[key]))].sort())$(id).add(new Option(val,val));
 }
 $("scan").onclick=()=>request("scan",{sources:sources()},data=>{
   inventory=data.rows;selection.clear();only=false;start=0;$("path").value="";
   menu("kind","All types","kind");menu("origin","All sources","source");
   const skips=Object.entries(data.skipped).flatMap(([source,counts])=>Object.entries(counts).map(([k,n])=>source+" · "+n+" "+k));
   $("skips").textContent=skips.length?"Skipped — "+skips.join(", "):"";
   $("pick").hidden=false;show();$("pick").scrollIntoView();
 });
 for(const id of ["path","kind","origin"])$(id).oninput=()=>{start=0;show();};
 $("back").onclick=()=>{start-=100;show();};$("next").onclick=()=>{start+=100;show();};
 $("name").oninput=update;
 $("only").onclick=()=>{only=!only;start=0;show();};
 $("select").onclick=()=>{matches.forEach(r=>selection.add(r));show();};
 $("clear").onclick=()=>{matches.forEach(r=>selection.delete(r));show();};
 $("prepare").onclick=()=>request("prepare",{trace:$("trace").checked,prior:$("prior").value,name:$("name").value.trim(),sources:sources(),selected:[...selection].map(r=>r.key)},data=>location.assign(data.url));
 request("state",{},load);
})();
