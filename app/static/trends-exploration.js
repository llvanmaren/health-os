/* Read-only, complete bounded canonical observations; no inferred health metrics. */
(() => {
  'use strict';
  window.createTrendsExploration = ({root, read, today, generation, active, nutrientView, onData = () => {}}) => {
    const friendly = date => new Date(`${date}T12:00:00`).toLocaleDateString('en-GB', {day:'numeric',month:'short',year:'numeric'});
    // Legacy coaching renderers retain their data contracts. Format only their
    // displayed text, never date inputs, attributes, IDs or stored records.
    const coaching = root.closest('.coaching-details');
    if (coaching) {
      const dates = new MutationObserver(records => {
        const format = node => {
          if (node.nodeType === Node.TEXT_NODE) {
            if (node.parentElement?.closest('input,textarea,script,style')) return;
            const text = node.textContent.replace(/\b\d{4}-\d{2}-\d{2}\b/g, date => friendly(date));
            if (text !== node.textContent) node.textContent = text;
          } else if (node.nodeType === Node.ELEMENT_NODE) {
            node.childNodes.forEach(format);
          }
        };
        records.forEach(record => record.type === 'characterData' ? format(record.target) : record.addedNodes.forEach(format));
      });
      dates.observe(coaching, {subtree:true,childList:true,characterData:true});
    }
    let epoch=0, controller=null, history=null, observers=[], days=90;
    const q=id=>root.querySelector(`#${id}`), status=q('trends-exploration-status'), windowText=q('trends-exploration-window'), retry=q('trends-exploration-retry');
    const definitions={
      body:{weight_kg:['Weight','kg'],waist_cm:['Waist','cm'],body_fat_pct:['Body fat','%']},
      nutrition:{protein_g:['Protein','g'],calories:['Calories','kcal'],carbs_g:['Carbs','g'],fat_g:['Fat','g'],fiber_g:['Fiber','g'],sugar_g:['Sugar','g'],saturated_fat_g:['Saturated fat','g'],sodium_mg:['Sodium','mg']},
      training:{sessions:['Logged sessions','sessions'],set_count:['Recorded sets per session','sets']},
      readiness:{sleep_quality:['Sleep quality','score / 5'],energy:['Energy','score / 5'],soreness:['Soreness','score / 5'],hunger:['Hunger','score / 5'],stress:['Stress','score / 5'],available_time_minutes:['Available time','minutes'],pain_status:['Pain status','recorded text'],intent:['Intent','recorded text']},
      strength:{weight_kg:['Recorded load','kg'],reps:['Recorded repetitions','reps'],rpe:['Recorded exertion','RPE / 10']},
    };
    const finite=v=>typeof v==='number'&&Number.isFinite(v)&&v>=0;
    function emptyPlots(){observers.forEach(o=>o.disconnect());observers=[];for(const kind of Object.keys(definitions))for(const suffix of ['plot','list','selection','summary'])q(`explore-${kind}-${suffix}`).replaceChildren();}
    function clear(){epoch++;controller?.abort();controller=null;history=null;onData(null);emptyPlots();q('explore-strength-exercise').replaceChildren();status.textContent='';windowText.textContent='';retry.hidden=true;root.dataset.state='idle';}
    function render(){
      emptyPlots();if(!history)return;
      const {start_date:start,end_date:end}=history;
      windowText.textContent=`${days} calendar days · ${friendly(start)} to ${friendly(end)} · complete returned window`;
      const workouts=history.workouts;
      const sessions=[];
      for(let d=new Date(`${start}T12:00:00Z`);d.toISOString().slice(0,10)<=end;d.setUTCDate(d.getUTCDate()+1)){
        const date=d.toISOString().slice(0,10), records=workouts.filter(w=>w.date===date);
        sessions.push({date,sessions:records.length,context:records.map(w=>`session #${w.id}: ${w.title}`).join('; ')});
      }
      for(const kind of Object.keys(definitions)){
        const key=q(`explore-${kind}-metric`).value,[label,unit]=definitions[kind][key];
        let source=kind==='body'?history.body_metrics:kind==='nutrition'?history.nutrition_days:kind==='readiness'?history.readiness_checkins:kind==='training'?(key==='sessions'?sessions:workouts):workouts.flatMap(w=>(w.sets||[]).filter(s=>s.exercise===q('explore-strength-exercise').value).map(s=>({...s,date:w.date,context:`${s.exercise} · session #${w.id}: ${w.title} · set ${s.set_index} · load ${s.weight_kg ?? 'not recorded'} kg · ${s.reps ?? 'not recorded'} reps · RPE ${s.rpe ?? 'not recorded'}`})));
        const rows=source.filter(r=>r.date>=start&&r.date<=end).map(r=>{
          const fact=kind==='nutrition'?nutrientView(r,key):null,value=fact?fact.value:r[key];
          const text=fact?fact.text:finite(value)?`${value} ${unit}`:kind==='readiness'&&typeof value==='string'?`${value}${key==='pain_status'&&r.pain_note?`: ${r.pain_note}`:''}`:'Not recorded';
          return {date:r.date,id:r.id??r.revision_id,value:finite(value)?value:null,text,context:r.context||(r.title?`session: ${r.title}`:r.source?`source: ${r.source}`:'')};
        }).sort((a,b)=>a.date.localeCompare(b.date)||(a.id||0)-(b.id||0));
        const points=rows.filter(r=>r.value!==null),textual=kind==='readiness'&&['pain_status','intent'].includes(key);
        q(`explore-${kind}-summary`).textContent=textual?`${rows.length} recorded check-ins · text only; no numeric interpretation.`:`${points.length} plotted · ${rows.length-points.length} unknown or incomplete. ${kind==='training'&&key==='sessions'?'Zero means no logged sessions, not no activity or a rest day.':kind==='strength'?'Raw sets only; no estimated strength or causal interpretation.':'Missing observations are not zero.'}`;
        const selection=q(`explore-${kind}-selection`);
        selection.textContent=points.length?'Hover, tap, or focus a point; use the exact-value list for overlapping records.':textual?'Recorded text appears below; no numeric chart.':'No known values in this window. Missing observations are not zero.';
        const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('role','group');svg.setAttribute('aria-label',`${label}; recorded observations`);
        function node(tag,attrs,text){const n=document.createElementNS(svg.namespaceURI,tag);Object.entries(attrs).forEach(([k,v])=>n.setAttribute(k,v));if(text!==undefined)n.textContent=text;svg.append(n);return n;}
        let minimum=0,maximum=Math.max(1,...points.map(p=>p.value));
        const score=kind==='readiness'&&key!=='available_time_minutes'&&!textual;
        const integer=score||['sessions','set_count','reps','available_time_minutes'].includes(key);
        if(score){minimum=1;maximum=5;}else if(kind==='body'&&points.length){const low=Math.min(...points.map(p=>p.value)),pad=Math.max(1,(maximum-low)*0.15);minimum=Math.max(0,Math.floor((low-pad)*10)/10);maximum=Math.ceil((maximum+pad)*10)/10;}else{maximum=integer?Math.max(2,Math.ceil(maximum/2)*2):maximum*1.08;}
        /* S40 (design spec 1.8): hairlines at nice steps (1, 2 or 5 x 10^n), 3-6 of them, the domain snapped outward to the step; a score keeps its 1-3-5. */let tickValues=[1,3,5];if(!score){const fit=kind==='body',snap=v=>Math.round(v*1000)/1000;for(let power=-1;power<7;power++){const step=[1,2,5].map(n=>snap(n*10**power)).find(c=>(!integer||c>=1)&&Math.round(((Math.ceil(maximum/c-1e-9)*c)-(fit?Math.floor(minimum/c+1e-9)*c:0))/c)+1<=6);if(step){minimum=fit?snap(Math.floor(minimum/step+1e-9)*step):0;maximum=Math.max(snap(Math.ceil(maximum/step-1e-9)*step),snap(minimum+step*2));tickValues=Array.from({length:Math.round((maximum-minimum)/step)+1},(_,i)=>snap(minimum+step*i));break;}}}
        const ticks=tickValues.map(v=>({v,line:node('line',{class:'explore-grid'}),text:node('text',{'text-anchor':'start'},`${integer?Math.round(v):Number(v.toFixed(1))}`)}));node('text',{x:4,y:18},unit);
        const dots=[];
        function inspect(row,circle){selection.textContent=`${friendly(row.date)}: ${row.text}${row.id!=null?` · record #${row.id}`:''}${row.context?` · ${row.context}`:''}`;dots.forEach(d=>{d.circle.classList.toggle('selected',d.circle===circle);d.circle.setAttribute('aria-pressed',String(d.circle===circle));});}
        for(const row of rows){const li=document.createElement('li');li.textContent=`${friendly(row.date)}: ${row.text}${row.id!=null?` · #${row.id}`:''}${row.context?` · ${row.context}`:''}`;q(`explore-${kind}-list`).append(li);if(row.value===null)continue;
          const circle=node('circle',{r:22,class:'explore-hit',tabindex:0,role:'button','aria-pressed':'false','aria-label':li.textContent}),marker=node('circle',{r:2.5,class:'explore-marker','aria-hidden':'true'});
          circle.addEventListener('focus',()=>inspect(row,circle));circle.addEventListener('click',e=>{if(e.detail===0)inspect(row,circle);});circle.addEventListener('keydown',e=>{if(['Enter',' '].includes(e.key)){e.preventDefault();inspect(row,circle);}});
          const b=document.createElement('button');b.type='button';b.className='secondary';b.textContent=li.textContent;b.addEventListener('click',()=>inspect(row,circle));li.replaceChildren(b);dots.push({row,circle,marker});}
        if(textual){q(`explore-${kind}-list`).closest('details').open=true;continue;}
        function nearest(e){const bounds=svg.getBoundingClientRect();let chosen=null,distance=Infinity;for(const d of dots){const dx=Number(d.circle.getAttribute('cx'))+bounds.left-e.clientX,dy=Number(d.circle.getAttribute('cy'))+bounds.top-e.clientY,squared=dx*dx+dy*dy;if(squared<distance){distance=squared;chosen=d;}}if(chosen&&distance<=22*22)inspect(chosen.row,chosen.circle);}
        svg.addEventListener('pointermove',nearest);svg.addEventListener('click',e=>{if(e.detail!==0)nearest(e);});q(`explore-${kind}-plot`).append(svg);
        const dates=document.createElement('div');dates.className='weight-date-labels';for(const date of [start,end]){const n=document.createElement('span');n.textContent=friendly(date);dates.append(n);}q(`explore-${kind}-plot`).append(dates);
        function layout(){const box=svg.getBoundingClientRect(),width=box.width,height=box.height||230;if(!width)return;/* S40 (design spec 1.8): labels on the right, outside the plot; hairlines run to the label column. */const gutter=Math.max(...ticks.map(t=>t.text.getBBox().width))+14,left=8,right=width-gutter,bottom=height-12,y=v=>bottom-(v-minimum)/(maximum-minimum)*(bottom-32);for(const t of ticks){Object.entries({x1:0,x2:right,y1:y(t.v),y2:y(t.v)}).forEach(([k,v])=>t.line.setAttribute(k,v));t.text.setAttribute('x',right+8);t.text.setAttribute('y',y(t.v)+5);}const begin=Date.parse(start),span=Math.max(86400000,Date.parse(end)-begin);dots.forEach(({row,circle,marker})=>{for(const n of [circle,marker]){n.setAttribute('cx',left+(Date.parse(row.date)-begin)/span*(right-left));n.setAttribute('cy',y(row.value));}});}
        layout();const observer=new ResizeObserver(layout);observer.observe(svg);observers.push(observer);
      }
    }
    async function load(){
      const previousExercise=q('explore-strength-exercise').value;clear();if(!active())return;
      const request=epoch,auth=generation();controller=new AbortController();const owns=()=>request===epoch&&auth===generation()&&active();
      root.dataset.state='loading';status.textContent='Loading recorded observations…';
      try{
        const end=today(),result=await read(`/api/trends?end_date=${encodeURIComponent(end)}&days=${days}`,{signal:controller.signal});if(!owns())return;
        if(!['body_metrics','nutrition_days','workouts','readiness_checkins'].every(k=>Array.isArray(result[k]))||!/^\d{4}-\d{2}-\d{2}$/.test(result.start_date)||result.end_date!==end||result.days!==days)throw new Error('Incomplete trends contract');
        history=result;onData(result);
        const names=[...new Set(history.workouts.flatMap(w=>(w.sets||[]).map(s=>s.exercise)))].sort();
        for(const name of names){const option=document.createElement('option');option.value=name;option.textContent=name;q('explore-strength-exercise').append(option);}if(names.includes(previousExercise))q('explore-strength-exercise').value=previousExercise;
        root.dataset.state='ready';status.textContent='Recorded observations only. Nutrition totals describe logged food, not necessarily a full day. No sleep duration, heart rate, steps, estimated strength, or causal claims.';render();
      }catch(error){if(!owns())return;history=null;onData(null);emptyPlots();root.dataset.state='error';onData(null,true);const disclosure=root.closest('details');if(disclosure)disclosure.open=true;retry.hidden=false;status.textContent='Observations unavailable. Retry to load the complete window; no missing values have been replaced with zero.';}
    }
    root.querySelectorAll('select').forEach(s=>s.addEventListener('change',()=>{if(history)render();}));
    document.querySelectorAll('[data-weight-days]').forEach(b=>b.addEventListener('click',()=>{days=Number(b.dataset.weightDays);load();}));
    retry.addEventListener('click',load);return {load,clear};
  };
})();
