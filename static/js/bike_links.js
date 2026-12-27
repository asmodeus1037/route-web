(() => {
  if (window.vbPassportLoaded) return;
  window.vbPassportLoaded = true;
  const pattern = /(?<![A-ZА-Я0-9])(?:[A-ZА-Я]{2}\d{3}[A-ZА-Я]|(?:25|35)-\d{4}|[A-Z]{0,7}\d{5}[A-Z0-9]{7,16})(?![A-ZА-Я0-9])/giu;
  const skip = 'script,style,svg,noscript,input,textarea,select,option,button,a,[contenteditable],.vb-number,[ondblclick],#vb-view';
  const style = document.createElement('style');
  style.textContent = `
  .vb-number{cursor:pointer;text-decoration:underline dotted #7691c3;text-underline-offset:3px;overflow-wrap:anywhere}
  .vb-number:hover,.vb-number:focus-visible{color:#2058dc;background:#eff4ff}
  #vb-view{position:fixed;inset:0 0 0 auto;margin:0;padding:0;border:0;width:min(455px,100%);height:100dvh;max-height:100%;max-width:100%;background:white;box-shadow:-10px 0 36px #15294322;overflow:hidden}
  #vb-view::backdrop{background:#10203652}
  #vb-view.full{width:100%;border-radius:0;height:100dvh}
  #vb-view iframe{display:block;width:100%;height:100%;border:0}
  html:has(#vb-view[open]){overflow:hidden}
  @media(max-width:600px){#vb-view:not(.full){top:auto;height:91dvh;border-radius:20px 20px 0 0}}
  `;
  document.head.append(style);
  let popup,frame;
  function open(q) {
    if (!popup) {
      popup=document.createElement('dialog'); popup.id='vb-view';
      frame=document.createElement('iframe');frame.title='Карточка велосипеда';
      popup.append(frame);document.body.append(popup);
      popup.addEventListener('click',e=>{if(e.target===popup)popup.close()});
      popup.addEventListener('close',()=>{if(!popup.open)frame.src='about:blank'});
      window.addEventListener('message',e=>{
        if(e.origin!==location.origin || e.source!==frame.contentWindow)return;
        if(e.data==='vb-close') popup.close();
        if(e.data==='vb-full') popup.classList.add('full');
        if(e.data==='vb-mini') popup.classList.remove('full');
      });
    }
    popup.classList.remove('full');
    frame.src='/admin/bike-passport?q='+encodeURIComponent(q);
    popup.showModal();
  }
  function mark(node){
    const p=node.parentElement;
    if(!p || p.closest(skip) || node.data.length<6)return;
    const matches=Array.from(node.data.matchAll(pattern)).filter(m=>!/^0+$/.test(m[0])&&!/^(?:25|35)-0000$/.test(m[0]));
    if(!matches.length)return;
    const frag=document.createDocumentFragment();
    let offset=0;
    for(const m of matches){
      const el=document.createElement('span');
      el.className='vb-number';el.tabIndex=0;el.role='button';el.title='Открыть карточку велосипеда';
      el.textContent=m[0];
      frag.append(node.data.slice(offset,m.index),el);offset=m.index+m[0].length;
    }
    frag.append(node.data.slice(offset));node.replaceWith(frag);
  }
  function scan(root){
    if(root.nodeType===3)return mark(root);
    if(root.nodeType!==1 || root.closest(skip))return;
    const it=document.createTreeWalker(root,NodeFilter.SHOW_TEXT), nodes=[];
    while(it.nextNode())nodes.push(it.currentNode);
    nodes.forEach(mark);
  }
  function activate(e){
    const target=e.target.closest('.vb-number,button.copy-chip[data-copy],td[ondblclick][data-field]');
    if(!target||e.ctrlKey||e.metaKey||e.shiftKey)return;
    if(e.type==='keydown' && !['Enter',' '].includes(e.key))return;
    if(target.querySelector('input,textarea'))return;
    const q=target.dataset.copy||target.textContent;
    if(!q.match(pattern))return;
    if(target.hasAttribute('ondblclick')){
      clearTimeout(target.vbTimer);
      if(e.detail===1)target.vbTimer=setTimeout(()=>{if(!target.querySelector('input'))open(q)},480);
      return;
    }
    e.preventDefault();e.stopImmediatePropagation();open(q);
  }
  document.addEventListener('click',activate,true);
  document.addEventListener('keydown',activate,true);
  scan(document.body);
  new MutationObserver(changes=>{
    for(const c of changes){
      if(c.type==='characterData')mark(c.target);
      else c.addedNodes.forEach(scan);
    }
  }).observe(document.body,{subtree:true,childList:true,characterData:true});
})();
