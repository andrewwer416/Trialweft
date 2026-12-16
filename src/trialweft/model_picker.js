"use strict";
(() => {
 const $=id=>document.getElementById(id);
 const [catalog,pin,localFlags]=JSON.parse($("data").textContent);
 const models=catalog.models;
 const schema="trialweft.model-choices.v1";
 const tasks=[
  ["legacy","Reconstruction","Prioritize questions about missing research evidence. Local only.",true],
  ["graph","Graph answers","Draft an answer from selected records and citations.",false],
  ["narrative","Experiment notes","Draft a research note from checkpoint records.",false],
  ["historical","Historical advice","Suggest follow-up work on earlier experiments. Local only.",true]
 ];
 const local=m=>localFlags[models.indexOf(m)];
 const title=m=>m.name===m.id?m.id:m.name+" · "+m.id;
 const labels=models.map(title);
 const display=(m,i)=>labels.indexOf(labels[i])===labels.lastIndexOf(labels[i])?
   labels[i]:"#"+(i+1)+" · "+labels[i]+" · "+m.base_url;
 const el=(parent,tag,text="")=>{
   const item=document.createElement(tag);item.textContent=text;parent.append(item);return item;
 };
 $("count").textContent=models.length+" catalog model"+(models.length===1?"":"s");
 $("pin").textContent=pin;
 $("configure").textContent="trialweft models configure model-setup selections.json profile.json --expected "+pin;
 const controls={};
 function update(){
   const count=tasks.filter(([task])=>controls[task].model.value!=="").length;
   $("summary").textContent=count+" of 4 enabled";
   $("message").textContent="";
 }
 for(const [task,title,about,loopback] of tasks){
   const box=el($("tasks"),"article"),intro=el(box,"div");
   el(intro,"h2",title);el(intro,"p",about);
   const model=el(el(box,"label","Model"),"select"),variant=el(el(box,"label","Variant"),"select");
   model.id=task;variant.id=task+"-variant";
   model.add(new Option("Off",""));
   models.forEach((m,i)=>{
     if(!loopback||local(m))model.add(new Option(display(m,i),String(i)));
   });
   const detail=el(box,"div");detail.className="details";
   function details(){
     if(model.value===""){
       detail.textContent=model.options.length===1?"No loopback endpoint in this catalog.":"";
     }else{
       const m=models[Number(model.value)],options=m.variants[variant.value];
       const fields=[m.id, m.base_url,local(m)?"Local":"Remote HTTPS",m.key_env?"Key from "+m.key_env:"No API key"];
       if(options.reasoning_effort)fields.push("Reasoning "+options.reasoning_effort);
       if(options.chat_template_kwargs)fields.push(options.chat_template_kwargs.enable_thinking?"Thinking on":"Thinking off");
       detail.textContent=fields.join(" · ");
     }
     update();
   }
   function select(choice){
     model.value=choice?String(choice.index):"";
     variant.replaceChildren();
     variant.disabled=!choice;
     if(choice){
       for(const label of Object.keys(models[choice.index].variants))variant.add(new Option(label,label));
       variant.value=choice.variant;
     }else variant.add(new Option("Off",""));
     details();
   }
   controls[task]={model,variant,select};
   variant.onchange=details;
   model.onchange=()=>select(model.value===""?null:{index:Number(model.value),variant:"default"});
 }
 const reset=()=>tasks.forEach(([task])=>controls[task].select(null));
 $("reset").onclick=reset;reset();
 $("resume").onchange=async()=>{
   try{
     const file=$("resume").files[0];
     if(!file||file.size>65536)throw Error();
     const d=JSON.parse(await file.text());
     if(d.schema_version!==schema||d.catalog_sha256!==pin)throw Error();
     for(const [task,,,locked] of tasks){
       const c=d.selections[task];
       if(c===null)continue;
       const m=models[c.index];
       if(!Number.isInteger(c.index)||!m||(locked&&!local(m))||typeof c.variant!=="string"||
          !Object.hasOwn(m.variants,c.variant))throw Error();
     }
     for(const [task] of tasks)controls[task].select(d.selections[task]);
     $("message").textContent="Selections restored. Check each endpoint before saving.";
   }catch{$("message").textContent="Use a valid selections file from this catalog.";}
 };
 $("save").onclick=()=>{
   const selections={};
   for(const [task] of tasks){
     const {model,variant}=controls[task];
     selections[task]=model.value===""?null:{index:Number(model.value),variant:variant.value};
   }
   const data={schema_version:schema,catalog_sha256:pin,selections};
   const link=document.createElement("a");
   link.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
   link.download="selections.json";link.click();setTimeout(()=>URL.revokeObjectURL(link.href),3000);
   $("message").textContent="Save selections.json privately, then create the profile below.";
 };
})();
