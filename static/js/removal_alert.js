(() => {
 const box=document.getElementById('removal-alert');
 async function check(){
    try {
      const res=await fetch('/admin/removal-reasons',{cache:'no-store'});
      const {warnings}=await res.json();
      box.hidden=!warnings.length;
      box.replaceChildren();
      if(!warnings.length)return;
      const details=document.createElement('details'), title=document.createElement('summary');
      title.textContent='Причины вывоза · требуют внимания ('+warnings.length+')';
      details.append(title);
      for(const msg of warnings){
        const row=document.createElement('div');
        row.textContent=msg;
        details.append(row);
      }
      box.append(details);
    } catch {
      box.hidden=false;
      box.textContent='Не удалось проверить доставку причин вывоза';
    }
 }
 check();
 setInterval(()=>{if(!document.hidden)check()},120000);
})();
