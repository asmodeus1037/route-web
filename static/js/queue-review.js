(() => {
  const center = document.querySelector('#review-center');
  const api = '/admin/pending/';
  async function load(url,opts={}) {
    const res = await fetch(api+url,{cache:'no-store',...opts});
    if (res.redirected) throw Error('Войди в админку заново.');
    const data = await res.json();
    if (!res.ok) throw Error(data.error || 'Проверь права доступа и обнови страницу.');
    return data;
  }
  function line(parent,text) {
    const p = document.createElement('p');
    p.textContent = text;
    parent.append(p);
  }
  center.querySelectorAll('[data-check-uid]').forEach(button => {
    const uid = button.dataset.checkUid;
    const target = button.nextElementSibling;
    button.onclick = async () => {
      button.disabled = true;
      target.textContent = 'Сверяю таблицы…';
      try {
        const query = '?' + new URLSearchParams({uid});
        const evidence = await load('evidence'+query);
        target.replaceChildren();
        evidence.lines.forEach(t=>line(target,t));
        const plan = await load('decision'+query);
        plan.lines.forEach(t=>line(target,t));
        if (!plan.action) return;
        const restore = plan.action==='restore';
        const label = restore?'Восстановить недостающие отчёты':'Закрыть операции заявки';
        const form = document.createElement('form');
        line(form,restore?'В «Отчет мастера» будут добавлены только указанные результаты. Исходная заявка не создаётся. Очередь останется до сверки.':'Все операции этого ID будут сняты с очереди. Назначения и статусы в Google останутся как есть. История решения сохранится.');
        const note = document.createElement('textarea');
        note.placeholder='Основание решения · минимум 5 символов';
        note.required=true; note.minLength=5; note.maxLength=500;
        const confirmLabel = document.createElement('label');
        const check = document.createElement('input');
        check.type='checkbox'; check.required=true;
        confirmLabel.append(check,' Сверил ID, операции и данные таблиц');
        const save = document.createElement('button');
        save.className='btn btn-view'; save.textContent=label;
        form.append(note,confirmLabel,save);
        target.append(form);
        form.onsubmit=async e=>{
          e.preventDefault();
          if (!confirm(label+' · '+uid+'?')) return;
          save.disabled=true; button.disabled=true;
          try {
            const body=new URLSearchParams({uid,csrf:center.dataset.csrf,action:plan.action,version:plan.version,note:note.value,checked:check.checked?'yes':''});
            const result=await load('decision',{method:'POST',body});
            target.textContent=result.message;
            if (!restore) {
              button.hidden=true;
              const link=document.createElement('a');
              link.href='/admin/pending?queue=1'; link.textContent=' Обновить список очереди';
              target.append(link);
            }
          } catch (err) { form.remove(); line(target,err.message+' Повтори сверку.'); }
          finally { button.disabled=false; }
        };
      } catch (err) { target.textContent=err.message; }
      finally { button.disabled=false; }
    };
  });
})();
