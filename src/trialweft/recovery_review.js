(() => {
 const $=id=>document.getElementById(id);
 const [report,initial,,,state]=JSON.parse($("data").textContent);
 const actions=$("recovery-actions"),status=$("saved"),review=window.trialweftReview;
 $("review-name").textContent=state.name;
 let saved=JSON.stringify(initial);
 function complete(key){
   state.project=key;
   $("draft").hidden=$("finish").hidden=true;
   for(const [text,url] of [["Plan a study","/projects/"+key+"/study"],["Summary","/recovery/"+state.id+"/summary"],["Explore graph","/recovery/"+state.id+"/knowledge"],["Open project","/projects/"+key]]){
     const link=document.createElement("a");link.href=url;link.textContent=text;actions.firstElementChild.append(link);
   }
   status.textContent="Project created. Further edits here are for download only.";
 }
 function summary(choices){
   const groups=new Map();
   let pending=0;
   choices.files.forEach((f,i)=>{
     const rows=f.role&&!["unknown","results"].includes(f.role)?[]:report.files[i].observations;
     for(const row of rows.length?rows:[null]){
       const name=row?(f.overrides[row.id]??f.trajectory):f.trajectory;
       if(!name||name==="-")pending++;else groups.set(name,(groups.get(name)||0)+1);
     }
   });
   if(!groups.size)return "";
   return [...groups].map(([name,n])=>name+" ("+n+")").join(", ")+"\n"+pending+" measurements or references will remain outside the project.";
 }
 async function record(action){
   let choices;
   try{choices=review.choices();}catch{status.textContent="Check trajectory names, annotations and code assessments before saving.";return;}
   if(action==="finish"){
     const named=choices.files.filter(f=>f.version);
     if(named.some(f=>!f.trajectory||f.trajectory==="-")){
       status.textContent="Assign a trajectory to each named input or clear its input name.";return;
     }
     const list=summary(choices);
     if(!list){status.textContent="Assign at least one measurement or file to a trajectory first.";return;}
     if(!confirm("Create “"+state.name+"” with these historical trajectories?\n\n"+list+"\n"+named.length+" files will be copied into reusable versions.\n\nThis closes the draft. Original folders stay unchanged."))return;
   }
   document.querySelector("main").inert=true;
   status.textContent=action==="finish"?"Building project and graph…":"Saving…";
   try{
     const res=await fetch("/recovery/"+action,{method:"POST",headers:{"Content-Type":"application/json","X-Trialweft":"workspace"},
       body:JSON.stringify({id:state.id,revision:state.revision,choices})});
     const data=await res.json();
     if(!res.ok){status.textContent=data.error;return;}
     saved=JSON.stringify(choices);
     if(data.project)complete(data.project);
     else{state.revision=data.revision;status.textContent="Draft saved. Resume it from Recovery.";}
   }catch{status.textContent="Could not confirm the save. Download your choices before reloading.";}
   finally{document.querySelector("main").inert=false;}
 }
 $("draft").onclick=()=>record("save");
 $("finish").onclick=()=>record("finish");
 if(state.project)complete(state.project);
 else if(state.revision)status.textContent="Saved draft loaded.";
 if(state.changes){
   review.loadChanges(state.changes);
   $("revisit").open=true;
   status.textContent+=" Compared with the prior review. "+state.changes.unchanged.length+" unchanged files · "+
     state.changes.needs_review.length+" to review · "+state.changes.removed.length+" removed. Check all assignments before creating a project.";
 }
 window.addEventListener("beforeunload",event=>{
   try{if(JSON.stringify(review.choices())===saved)return;}catch{}
   event.preventDefault();event.returnValue=true;
 });
})();
