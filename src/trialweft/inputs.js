"use strict";
(() => {
  const $=id=>document.getElementById(id);
  let stamp;
  function reset(){$("details").hidden=$("links").hidden=true;stamp="";$("status").textContent="";}
  async function send(action){
    document.querySelector("article").inert=true;
    $("status").textContent=action==="save"?"Copying and verifying all files…":"Reading folder metadata…";
    try{
      const body={action,source:$("source").value,stamp,name:$("name").value.trim(),role:$("role").value,parent:$("parent").value};
      const res=await fetch(location.pathname,{method:"POST",headers:{"Content-Type":"application/json","X-Trialweft":"workspace"},body:JSON.stringify(body)});
      const data=await res.json();
      if(!res.ok){$("status").textContent=data.error;return;}
      reset();
      if(action==="list"){
        for(const [alias,label] of Object.entries(data.sources))$("source").add(new Option(label,alias));
        for(const item of data.versions)$("parent").add(new Option(item.name+" · "+item.id.slice(0,12),item.id));
        $("scan").disabled=!$("source").options.length;
        if($("scan").disabled)$("status").textContent="Add a dedicated data folder under TRIALWEFT_RECOVERY and reload.";
      }else if(action==="scan"){
        stamp=data.stamp;$("details").hidden=false;
        $("summary").textContent=data.count.toLocaleString()+" files · "+data.bytes.toLocaleString()+" bytes";
        $("examples").textContent=data.examples.join("\n")+(data.count>data.examples.length?"\n… and "+(data.count-data.examples.length)+" more":"");
        if(!$("name").value)$("name").value=body.source;
      }else{
        $("status").textContent="Verified "+data.files+" files · "+data.id;
        $("links").hidden=false;
        $("zip").href=location.pathname.replace(/inputs$/,"datasets/"+data.id+"/dvc.zip");
        if(!Array.from($("parent").options).some(o=>o.value===data.id))
          $("parent").add(new Option(body.name+" · "+data.id.slice(0,12),data.id));
        $("parent").value="";
      }
    }catch{$("status").textContent="Could not confirm the action. Check your project before retrying.";}
    finally{document.querySelector("article").inert=false;}
  }
  $("source").onchange=()=>{reset();$("name").value="";};
  $("scan").onclick=()=>{reset();send("scan");};
  $("save").onclick=()=>send("save");
  send("list");
})();
