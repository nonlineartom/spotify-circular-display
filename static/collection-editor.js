/* Catalogue search and explicit additions to the Pi's shared physical collection. */
(function(root) {
  "use strict";
  root.createCollectionEditor = function(bridge) {
    const $=id=>document.getElementById(id), modal=$("vinyl-editor"), shell=document.querySelector(".explore-shell");
    const input=$("vinyl-search"), results=$("vinyl-search-results"), status=$("vinyl-editor-status");
    let open=false, epoch=0, controller=null, returnFocus=null, changed=false, pending=false;
    const keyboard=root.createTouchKeyboard({element:$("vinyl-keyboard"),onDone:search});
    function showKeyboard() {
      if(!open||pending)return;
      keyboard.open(input,{doneLabel:"Search"});
      input.setAttribute("aria-expanded","true");
      status.textContent="Search Spotify for a record you own.";
    }
    function hideKeyboard() {keyboard.close();input.setAttribute("aria-expanded","false");}
    // Disabling the focused control drops focus to the page, out of reach of
    // this dialog's Escape and Tab handling. Park it, then give it back.
    let parked=null;
    function busy(value) {
      if(value&&!pending&&modal.contains(document.activeElement)) {parked=document.activeElement;$("vinyl-editor-close").focus({preventScroll:true});}
      pending=value;$("vinyl-search-submit").disabled=value;input.disabled=value;
      for(const button of results.querySelectorAll("button"))button.disabled=value||button.dataset.added==="true";
      if(!value&&parked) {
        if(open&&document.activeElement===$("vinyl-editor-close")&&parked.isConnected&&!parked.disabled)parked.focus({preventScroll:true});
        parked=null;
      }
    }
    function close(restore=true) {
      if(!open)return;open=false;epoch++;if(controller)controller.abort();controller=null;hideKeyboard();
      modal.hidden=true;shell.inert=false;input.value="";results.replaceChildren();status.textContent="";busy(false);
      if(restore&&returnFocus&&returnFocus.isConnected&&!returnFocus.closest("[hidden]"))returnFocus.focus({preventScroll:true});
      if(changed)bridge.onChanged();changed=false;returnFocus=null;
    }
    async function request(url,options={}) {
      const serial=++epoch;if(controller)controller.abort();controller=new AbortController();
      const current=controller, profile=bridge.getProfile(), timeout=setTimeout(()=>current.abort(),12000);
      busy(true);
      try {
        const response=await fetch(url,{...options,cache:"no-store",signal:current.signal});
        const data=await response.json();
        if(!open||serial!==epoch||current.signal.aborted)return null;
        if(response.status===409&&data.code==="profile_changed") {bridge.onProfileChanged(data,profile.revision);close(false);return null;}
        if(!response.ok)throw new Error(data.error||"The collection could not be updated. Try again.");
        if(bridge.getProfile().epoch!==profile.epoch) {close(false);return null;}
        if(!bridge.acceptProfile(data,profile.revision)) {close(false);return null;}
        return data;
      } catch(error) {
        if(open&&serial===epoch)status.textContent=error.name==="AbortError"?"Spotify took too long to respond. Please try again.":error instanceof TypeError||error instanceof SyntaxError?"The display isn't responding. Please try again shortly.":error.message;
        return null;
      } finally {clearTimeout(timeout);if(serial===epoch){controller=null;busy(false);}}
    }
    async function add(item,button) {
      if(pending)return;
      hideKeyboard();
      const direct=modal.classList.contains("direct");
      if(direct) {
        button.textContent="Adding…";
        button.removeAttribute("aria-label");
      }
      status.textContent="Adding to Vinyl…";
      // Refresh even if the screen closes after the server has saved the entry.
      changed=true;
      const data=await request("/api/vinyls",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({uri:item.uri,profile_epoch:bridge.getProfile().epoch})});
      if(!data) {
        if(direct)button.textContent="Try again";
        return;
      }
      status.textContent=data.added?"Added to Vinyl.":"Already in Vinyl.";
      if(direct) {
        button.textContent="Back to details";
        button.dataset.action="back";
        button.setAttribute("aria-label","Back to details");
        button.focus({preventScroll:true});
      } else {
        if(document.activeElement===button)$("vinyl-editor-done").focus({preventScroll:true});
        button.textContent="In Vinyl ✓";button.dataset.added="true";button.disabled=true;
        button.setAttribute("aria-label",`${data.item.title} is in Vinyl`);
      }
      changed=false;
      bridge.onChanged();
    }
    function render(items) {
      results.replaceChildren(...items.map(item=>{
        const row=document.createElement("article");row.className="vinyl-result";
        const art=document.createElement("div");art.className="vinyl-result-art";art.textContent="◎";
        if(/^https:\/\/i\.scdn\.co\/image\/|^\/static\//.test(item.image||"")) {
          const img=document.createElement("img");img.src=item.image;img.alt="";img.loading="lazy";img.addEventListener("error",()=>{art.textContent="◎";},{once:true});art.replaceChildren(img);
        }
        const copy=document.createElement("div");copy.className="vinyl-result-copy";
        const title=document.createElement("strong"),meta=document.createElement("p");title.textContent=item.title;
        meta.textContent=[item.subtitle,item.release_date].filter(Boolean).join(" · ");copy.append(title,meta);
        const button=document.createElement("button");button.type="button";button.className="utility-button";
        button.textContent=item.in_collection?"In Vinyl ✓":"+ Add";
        button.dataset.added=String(!!item.in_collection);button.disabled=!!item.in_collection;
        button.setAttribute("aria-label",item.in_collection?`${item.title} is in Vinyl`:`Add ${item.title} to Vinyl`);
        button.addEventListener("click",()=>button.dataset.action==="back"?close():add(item,button));
        row.append(art,copy,button);return row;
      }));results.scrollTop=0;
    }
    async function search() {
      if(!open||pending)return;
      const query=input.value.trim();if(query.length<2){showKeyboard();status.textContent="Enter at least two letters to find a record.";return;}
      hideKeyboard();results.replaceChildren();status.textContent="Finding Spotify editions…";
      const params=new URLSearchParams({q:query,profile_epoch:bridge.getProfile().epoch||""});
      const data=await request(`/api/vinyls/search?${params}`);
      if(!data)return;
      render(data.items||[]);status.textContent=data.items?.length?"Choose the edition that matches your record.":"No albums found. Try the artist and album name together.";
    }
    $("vinyl-search-form").addEventListener("submit",event=>{event.preventDefault();search();});
    input.addEventListener("click",showKeyboard);
    $("vinyl-editor-close").addEventListener("click",()=>{close(false);bridge.onExit();});
    $("vinyl-editor-done").addEventListener("click",()=>close());
    modal.addEventListener("keydown",event=>{
      event.stopPropagation();bridge.activity();
      if(event.key==="Escape"){event.preventDefault();if(keyboard.isOpen())hideKeyboard();else close();}
      if(event.key!=="Tab")return;
      const nodes=[...modal.querySelectorAll("button:not(:disabled),input:not(:disabled)")].filter(el=>!el.closest("[hidden]")&&el.offsetParent!==null);
      if(event.shiftKey&&document.activeElement===nodes[0]){event.preventDefault();nodes.at(-1)?.focus();}
      else if(!event.shiftKey&&document.activeElement===nodes.at(-1)){event.preventDefault();nodes[0]?.focus();}
    });
    return {close,isOpen:()=>open,isPending:()=>pending,open({item=null,source="library",query=""}={}){
      close(false);returnFocus=document.activeElement;open=true;modal.hidden=false;shell.inert=true;status.textContent="";
      modal.classList.toggle("direct",!!item);
      $("vinyl-search-form").hidden=!!item;
      $("vinyl-editor-done").setAttribute("aria-label",item?"Back to details":source==="search"?"Back to search":"Back to Vinyl");
      if(item) {
        render([item]);
        const button=results.querySelector("button");
        button.classList.add("primary");
        $("vinyl-editor-done").focus({preventScroll:true});
        add(item,button);
      } else if(query.trim().length>=2) {
        input.value=query.trim().slice(0,input.maxLength);
        $("vinyl-editor-done").focus({preventScroll:true});
        search();
      } else showKeyboard();
    }};
  };
})(window);
