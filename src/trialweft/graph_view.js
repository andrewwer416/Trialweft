"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const {nodes, edges, sha256} = JSON.parse($("payload").textContent);
  const lookup = new Map(nodes.map(n => [n.id, n]));
  const projects = nodes.filter(n => n.kind === "project");
  const localStudies=new Set(nodes.filter(n=>n.kind==="plan").map(n=>n.project));
  projects.sort((a,b)=>Number(localStudies.has(b.project))-Number(localStudies.has(a.project)));
  const palette = ["#007e72","#bc6327","#5273b8","#885597","#688124","#b24964","#267e9b","#875935"];
  const color = new Map(projects.map((n,i) => [n.project,palette[i % palette.length]]));
  const adj = new Map(nodes.map(n => [n.id, []]));
  const sortedKinds = [...new Set(nodes.map(n => n.kind))].sort();
  const priority = n => ["decision","plan","document","passage","dataset","project","artifact","run","metric","concept"].indexOf(n.kind);
  const rank = n => priority(n) < 0 ? 4 : priority(n);
  for (const edge of edges) {
    const {source,target} = edge;
    adj.get(source).push({node:lookup.get(target),edge,dir:"→"});
    adj.get(target).push({node:lookup.get(source),edge,dir:"←"});
  }
  for (const links of adj.values()) links.sort((a,b) => rank(a.node)-rank(b.node));
  let active, origin, hits, mapOffset=0;
  const cut = (s,n=35) => s.length<=n ? s : s.slice(0,n-1)+"…";
  function el(tag,content,cls) {
    const item = document.createElement(tag);
    if (content) item.textContent=content;
    if (cls) item.className=cls;
    return item;
  }
  function button(label,click,cls) {
    const b=el("button",label,cls);
    b.addEventListener("click",click);
    return b;
  }
  function svg(tag,attrs,parent=$("drawing"),text) {
    const item=document.createElementNS("http://www.w3.org/2000/svg",tag);
    Object.entries(attrs).forEach(([k,v])=>item.setAttribute(k,v));
    if (text) item.textContent=text;
    parent.append(item);
    return item;
  }
  function card(x,y,w,title,n,accent,sub,action=()=>choose(n)) {
    const g=svg("g",{tabindex:0,role:"button","aria-label":title,transform:"translate("+x+","+y+")"});
    svg("title",{},g,title);
    svg("rect",{x:0,y:-21,width:w,height:42,rx:10,fill:"white",stroke:"#c6d6d1"},g);
    svg("circle",{cx:16,cy:0,r:5,fill:accent},g);
    const t=svg("text",{x:29,y:sub?-2:5,fill:"#15313a","font-size":14,"font-weight":600},g,cut(title,90));
    if (sub) svg("text",{x:29,y:13,fill:"#52656a","font-size":11},g,cut(sub,30));
    while (t.getComputedTextLength()>w-40 && t.textContent.length>2)
      t.textContent=t.textContent.slice(0,-2)+"…";
    g.addEventListener("click",action);
    g.addEventListener("keydown",e=>{
      if (e.key==="Enter" || e.key===" ") {e.preventDefault(); action();}
    });
    return g;
  }
  function curve(x,y,X,Y,stroke,weight=1.8) {
    const mid=(x+X)/2;
    return svg("path",{d:"M"+x+","+y+" C"+mid+","+y+" "+mid+","+Y+" "+X+","+Y,
      fill:"none",stroke,"stroke-opacity":0.48,"stroke-width":weight});
  }
  const pos=(i,count)=>270+(i-(count-1)/2)*Math.min(78,432/Math.max(1,count-1));
  function chart(title,scale,caption) {
    $("chartTitle").textContent=title;
    $("scale").textContent=scale;
    $("caption").textContent=caption;
    $("drawing").replaceChildren();
  }
  function row(n,label) {
    const b=button("",()=>choose(n),"related");
    const meta=el("small",label || n.project+" · "+n.kind);
    const dot=el("span","","tag");
    dot.style.setProperty("--dot",color.get(n.project));
    meta.prepend(dot);
    b.append(meta,el("strong",cut(n.title,125)));
    b.dataset.node=n.id;
    b.setAttribute("aria-pressed",String(active===n));
    return b;
  }
  function paginate(container,items,make,count=30) {
    let cursor=0;
    function next() {
      for(const item of items.slice(cursor,cursor+count)) container.append(make(item));
      cursor+=count;
      if(cursor<items.length) {
        const b=button("Show more ("+(items.length-cursor)+")",()=>{b.remove();next();},"related");
        container.append(b);
      }
    }
    next();
  }
  function filter() {
    const q=$("query").value.trim().toLowerCase();
    const terms=[...new Set(q.match(/[\p{L}\p{N}]+/gu)||[])].slice(0,40);
    const alias=$("projects").value, kind=$("kinds").value;
    const results=[];
    for (const n of nodes) {
      if ((alias && n.project!==alias) || (kind && n.kind!==kind)) continue;
      let score=0;
      if(q) {
        const title=n.title.toLowerCase(), body=[n.project,n.kind,n.status,n.text,n.source,n.id,n.digest].join(" ").toLowerCase();
        if(n.id.toLowerCase()===q || n.digest===q) score=10000;
        else {
          for(const term of terms) score+=title.includes(term)?12:body.includes(term)?10:0;
          if(title.includes(q)) score+=15;
          if(!score) continue;
        }
      }
      results.push([n,score-rank(n)*0.5]);
    }
    hits=results.sort((a,b)=>b[1]-a[1]).map(([n])=>n);
    $("matches").textContent=hits.length.toLocaleString()+" results";
    $("clear").disabled=!(q||alias||kind);
    $("results").replaceChildren();
    $("results").parentElement.scrollTop=0;
    if(!hits.length) $("results").append(el("p","No matches. Try a shorter term or clear the filters.","pad"));
    paginate($("results"),hits,n=>row(n));
  }
  function overview() {
    active=origin=null;
    $("trace").hidden=true;
    mark();
    const concepts=new Map();
    for(const n of nodes.filter(n=>n.kind==="concept")) {
      if(!concepts.has(n.title)) concepts.set(n.title,[]);
      concepts.get(n.title).push(n);
    }
    const left=projects.slice(mapOffset,mapOffset+10);
    const topics=[...concepts.values()].map(group=>group.filter(n=>left.some(p=>p.project===n.project)))
      .filter(g=>g.length).sort((a,b)=>b.length-a.length || a[0].title.localeCompare(b[0].title));
    const groups=topics.length?topics.slice(0,10):left.map(p=>nodes.filter(n=>n.project===p.project && n!==p).sort((a,b)=>rank(a)-rank(b)).slice(0,1)).filter(g=>g.length);
    chart("Project map",(mapOffset+1)+"–"+(mapOffset+left.length)+" of "+projects.length+" projects",
      topics.length?"Lines mark catalog terms found in each project. Select a topic to find its sources. Shared terminology alone does not establish agreement.":"Select a project or a representative record to inspect its evidence.");
    if(projects.length>10) {
      $("caption").append(document.createElement("br"));
      if(mapOffset) $("caption").append(button("Previous projects",()=>{mapOffset-=10;overview();}));
      if(mapOffset+10<projects.length) $("caption").append(button("Next projects",()=>{mapOffset+=10;overview();}));
    }
    const heading=(x,text)=>svg("text",{x,y:22,"font-size":12,"font-weight":700,fill:"#52656a","letter-spacing":1.5},$("drawing"),text);
    heading(20,"PROJECTS");
    heading(368,topics.length?"TOPICS · "+groups.length+" OF "+concepts.size:"RECORDS");
    const paths=[];
    groups.forEach((group,j)=>group.forEach(n=>{
      const i=left.findIndex(p=>p.project===n.project);
      paths.push({line:curve(212,pos(i,left.length),368,pos(j,groups.length),color.get(n.project),2.3),i,j});
    }));
    function highlight(g,predicate) {
      for(const event of ["pointerenter","focus"]) g.addEventListener(event,()=>{
        paths.forEach(p=>p.line.setAttribute("stroke-opacity",predicate(p)?1:0.07));
      });
      for(const event of ["pointerleave","blur"]) g.addEventListener(event,()=>{
        paths.forEach(p=>p.line.setAttribute("stroke-opacity",0.48));
      });
    }
    left.forEach((n,i)=>highlight(card(20,pos(i,left.length),192,n.project,n,color.get(n.project),
      (nodes.filter(m=>m.project===n.project).length-1)+" records"),p=>p.i===i));
    groups.forEach((group,j)=>{
      const n=group[0];
      const g=card(368,pos(j,groups.length),222,n.title,n,"#234850",
        topics.length?group.length+" visible project"+(group.length===1?"":"s"):n.kind,
        ()=>topics.length?topic(concepts.get(n.title)):choose(n));
      highlight(g,p=>p.j===j);
    });
    const info=$("info");
    info.replaceChildren(el("div","Library guide","kicker"),el("h2","Follow a finding"),
      el("p","Start with a decision, a project or a topic. Open a record to see its sources, then trace a path to another result."),
      el("div","Browse by type","kicker"));
    const counts=new Map();
    for(const n of nodes) counts.set(n.kind,1+(counts.get(n.kind)||0));
    for(const k of sortedKinds) {
      const b=button("",()=>{reset();$("kinds").value=k; filter();},"item");
      b.append(el("b",k),document.createTextNode(" · "+counts.get(k).toLocaleString()));
      info.append(b);
    }
    $("edges").replaceChildren();
    info.parentElement.scrollTop=0;
  }
  function topic(group) {
    const n=group[0];
    const sources=group.flatMap(c=>adj.get(c.id).filter(l=>l.edge.relation==="mentions").map(l=>l.node));
    sources.sort((a,b)=>rank(a)-rank(b));
    active=null;mark();
    const info=$("info");
    info.replaceChildren(el("div","Catalog topic","kicker"),el("h2",n.title),el("p",n.text),
      el("b",sources.length+" matching records across "+group.length+" projects"));
    info.parentElement.scrollTop=0;
    $("edges").replaceChildren();
    paginate($("edges"),sources,m=>row(m));
  }
  function mark() {
    for(const b of $("results").children) if(b.dataset.node)
      b.setAttribute("aria-pressed",String(active?.id===b.dataset.node));
  }
  function neighborhood(n,links) {
    const list=links.slice(0,10);
    chart("Connections",list.length+" of "+links.length,
      "Select a record to follow its links. Arrows in the inspector show the original direction of each relationship.");
    list.forEach(({node},i)=>curve(248,260,367,pos(i,list.length),color.get(node.project)));
    card(18,260,230,n.title,n,color.get(n.project),n.project+" · "+n.kind);
    list.forEach(({node,dir,edge},i)=>card(367,pos(i,list.length),226,node.title,node,
      color.get(node.project),dir+" "+edge.relation+" · "+node.project));
  }
  function route(from,to) {
    const queue=[from], prev=new Map([[from.id,null]]);
    for(let i=0;i<queue.length && !prev.has(to.id);i++) {
      const n=queue[i];
      for(const {edge,node,dir} of adj.get(n.id)) {
        if(prev.has(node.id) || (edge.relation==="contains" && [n.kind,node.kind].includes("project"))) continue;
        prev.set(node.id,{parent:n,relation:dir+" "+edge.relation});
        queue.push(node);
      }
    }
    if(!prev.has(to.id)) return [];
    const path=[];
    for(let n=to;n;n=prev.get(n.id)?.parent) path.unshift({node:n,relation:prev.get(n.id)?.relation || "Start"});
    return path;
  }
  function trace(n) {
    origin=n;
    const panel=$("trace");
    panel.hidden=!n;
    if(n) panel.replaceChildren(document.createTextNode("Tracing from "+n.project+" · "+cut(n.title,70)+". Choose another record."),
      button("Cancel",()=>trace(null)));
  }
  function pathView(path,offset=0) {
    const group=path.slice(offset,offset+9);
    chart("Shortest path",path.length-1+" links","Project membership excluded. A path shows a connection, not a causal relationship. ");
    if(offset) $("caption").append(button("Previous steps ",()=>pathView(path,offset-8)));
    if(offset+9<path.length) $("caption").append(button("Next steps",()=>pathView(path,offset+8)));
    group.forEach((_,i)=>{if(i) curve(305,pos(i-1,group.length),305,pos(i,group.length),"#00695d",3);});
    group.forEach(({node,relation},i)=>card(86,pos(i,group.length),438,node.title,node,color.get(node.project),
      (i+offset+1)+" · "+relation+" · "+node.project));
  }
  function choose(n) {
    active=n;
    mark();
    const links=adj.get(n.id).filter(l=>l.node.kind!=="project" || l.edge.relation!=="contains");
    links.sort((a,b)=>Number(a.edge.relation==="mentions")-Number(b.edge.relation==="mentions"));
    const info=$("info");
    info.replaceChildren(el("div",n.project+" · "+n.kind,"kicker"),el("h2",n.title));
    if(n.status) info.append(el("span",n.status,"pill"));
    info.append(el("p",n.text),el("small",n.source),el("code",n.id));
    if(n.digest) info.append(el("small","SHA-256"),el("code",n.digest));
    if(n.kind==="project") info.append(button("Browse this project",()=>{reset();$("projects").value=n.project;filter();},"action"));
    else info.append(button("Trace path from here",()=>trace(n),"action"));
    info.parentElement.scrollTop=0;
    $("edges").replaceChildren(el("b",links.length+" connections","section"));
    paginate($("edges"),links,({node,edge,dir})=>row(node,dir+" "+edge.relation+" · "+node.project+" · "+node.kind));
    neighborhood(n,links);
    if(origin && n!==origin && n.kind!=="project") {
      const path=route(origin,n);
      if(path.length) {pathView(path);trace(null);}
      else $("caption").textContent="No path from "+cut(origin.title)+" without project membership. Choose another record or cancel.";
    }
  }
  function reset() {
    for(const id of ["query","projects","kinds"]) $(id).value="";
  }
  for(const n of projects) $("projects").add(new Option(n.project,n.project));
  for(const k of sortedKinds) $("kinds").add(new Option(k,k));
  $("counts").textContent=projects.length+" projects  ·  "+nodes.length.toLocaleString()+" nodes  ·  "+edges.length.toLocaleString()+" links";
  $("hash").textContent="SHA-256  "+sha256;
  $("overview").onclick=()=>{mapOffset=0;overview();};
  $("clear").onclick=()=>{reset();filter();};
  $("query").oninput=filter;
  $("query").onkeydown=e=>{if(e.key==="Enter" && hits.length) choose(hits[0]);};
  $("projects").onchange=$("kinds").onchange=filter;
  filter();
  overview();
  if(location.hash.startsWith("#node=")) {
    try {
      const target=lookup.get(decodeURIComponent(location.hash.slice(6)));
      if(target) choose(target);
    } catch {
      // The fragment can come from an edited or truncated external link.
    }
  }
})();
