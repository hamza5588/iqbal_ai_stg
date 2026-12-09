/* IqbalAI teacher Full Analysis page. Adapted from new_ref_ui/Teacher_Dashboard_Demo_v3.html:
   real data from /api/teacher-insights (only the signed-in teacher's classes), no sample data.
   Calculations: teacher-analytics-engine.js (unchanged reference engine). */
'use strict';
const TA=window.TeacherAnalytics;
const S={data:null,teacher:null,cls:null,tab:'quizzes',quiz:null,trendQuiz:null,learnK:'both'};
const charts={};
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const pc=v=>v===null||v===undefined?'—':`${v}%`;
const fmtD=d=>d?new Date(d+'T00:00:00').toLocaleDateString('en-GB',{day:'numeric',month:'short',year:'numeric'}):'—';
const sd=d=>d?new Date(d+'T00:00:00').toLocaleDateString('en-GB',{day:'numeric',month:'short'}):'';
const mins=v=>v===null||v===undefined?'—':(v>=60?`${Math.floor(v/60)} h ${Math.round(v%60)} min`:`${Math.round(v*10)/10} min`);
const STATUS={strong:'Strong',developing:'Developing',weak:'Weak'};
const CPAL=['#2563eb','#f59e0b','#16a34a','#db2777','#7c3aed','#0891b2','#ea580c','#64748b'];
function ccol(cid){const ids=(S.data.classes||[]).map(c=>c.class_id).sort();return CPAL[Math.max(0,ids.indexOf(cid))%CPAL.length]}
function mk(id,cfg){const el=$(id);if(!el||!window.Chart)return;if(charts[id])charts[id].destroy();cfg.options=Object.assign({responsive:true,maintainAspectRatio:false},cfg.options||{});(cfg.data.datasets||[]).forEach(d=>{if(d.clip===undefined)d.clip=false});charts[id]=new Chart(el,cfg)}
const says=t=>t?`<div class="says">📌 <b>What this shows:</b> ${t}</div>`:'';

/* ---------------- data loading ---------------- */
async function loadClassData(classId){
  const r=await fetch(`${window.ANALYTICS_API}/classes/${encodeURIComponent(classId)}/dataset`,{credentials:'include'});
  if(!r.ok){let m='';try{m=(await r.json()).error||''}catch(e){}throw new Error(m||('Could not load the analysis ('+r.status+')'))}
  return r.json();
}
async function boot(){
  let classes=[];
  try{const r=await fetch(`${window.ANALYTICS_API}/classes`,{credentials:'include'});if(!r.ok)throw new Error('API '+r.status);classes=await r.json()}
  catch(e){$('view').innerHTML=`<div class="card warn">Could not load your classes: ${esc(e.message)}</div>`;return}
  S.allClasses=classes;S.allTeachers=[];
  if(!classes.length){$('view').innerHTML='<div class="card">You have no classes yet. Create a class and assign quizzes to see the full analysis.</div>';$('classSel').innerHTML='';return}
  $('classSel').innerHTML=classes.map(c=>`<option value="${esc(c.class_id)}">${esc(c.class_name)}</option>`).join('');
  $('classSel').onchange=()=>pickClass($('classSel').value);
  const want=String(window.INSIGHTS_CLASS_ID||'');const first=classes.some(c=>c.class_id===want)?want:classes[0].class_id;
  $('classSel').value=first;await pickClass(first);
}
async function pickClass(cid){S.cls=cid;S.quiz=null;$('view').className='loading';$('view').innerHTML='Loading…';
  try{S.data=await loadClassData(cid)}catch(e){$('view').className='';$('view').innerHTML=`<div class="card warn">${esc(e.message)}</div>`;return}
  if(S.cls!==cid)return;
  S.teacher=(S.data.teachers[0]||{}).teacher_id;S.allTeachers=S.data.teachers||[];
  applyActionStatus();S.trends=TA.classTrends(S.data,{classIds:[cid]});S.trendQuiz=null;render()}
function setTab(t){S.tab=t;S.quiz=null;render();scrollTo({top:0})}
function render(){
  const T=[['quizzes','📝 Quizzes'],['trends','📈 Class trends'],['students','👥 Students']];
  $('tabs').innerHTML=T.map(([k,n])=>`<button class="${S.tab===k?'on':''}" onclick="setTab('${k}')">${n}</button>`).join('');
  const v=S.quiz?viewQuiz(S.quiz):S.tab==='trends'?viewTrends():S.tab==='students'?viewStudents():viewQuizList();
  $('view').className='';$('view').innerHTML=v.html;v.after&&v.after();
}

/* ---------------- 1. quiz list ---------------- */
function viewQuizList(){
  const h=TA.teacherHome(S.data,S.teacher);const c=h.classes.find(x=>x.class_id===S.cls);if(!c)return {html:'<div class="card">No class.</div>'};
  const tr=S.trends;
  return {html:`<h2>${esc(c.class_name)} · ${c.students} students</h2>
   <div class="answer"><ul style="margin:0;padding-left:18px">${tr.summary.map(s=>`<li>${esc(s)}</li>`).join('')}</ul></div>
   <div class="card"><h3>Quizzes — click a quiz for its full analysis</h3><p class="desc">Latest first · average score and how many students took it</p>
   ${c.quizzes.length?'':'<p class="small">No quiz has been assigned to this class yet.</p>'}<div class="quizcards">${c.quizzes.map(q=>`<button class="qcard" onclick="openQuiz('${q.quiz_id}')"><span class="small">${fmtD(q.quiz_date)}${q.is_diagnostic?' · Diagnostic':''}</span><b>${esc(q.title)}</b>
     <div class="big" style="color:${q.average_score_pct>=70?'var(--good)':q.average_score_pct<50?'var(--bad)':'var(--mid)'}">${pc(q.average_score_pct)}</div>
     <span class="small">class average · ${q.students_attempted} of ${q.students_expected} took it · ${pc(q.pass_rate_pct)} passed</span></button>`).join('')}</div></div>`};
}
function openQuiz(id){S.quiz=id;render();scrollTo({top:0})}

/* ---------------- 2. quiz detail (client feedback items 1–4) ---------------- */
function viewQuiz(qid){
  const A=TA.quizAnalytics(S.data,qid,{classIds:[S.cls]});const o=A.overview,cp=A.class_picture;
  if(!o.students_attempted||!A.questions.length)return {html:`<button class="back" onclick="S.quiz=null;render()">← All quizzes</button><h2>${esc(A.meta.title)} <span class="small">· ${fmtD(A.meta.quiz_date)}</span></h2>
   <div class="card">No student has submitted this quiz yet, so there is nothing to analyse.${A.not_attempted.length?`<p class="small">Not taken yet (${A.not_attempted.length}): ${A.not_attempted.map(s=>esc(s.student_name)).join(', ')}</p>`:''}</div>`};
  const warn=A.meta.warnings.map(w=>`<div class="warn">⚠ ${esc(w.message)}${w.students&&w.students.length?` <span class="small">(${w.students.slice(0,8).map(esc).join(', ')}${w.students.length>8?'…':''})</span>`:''}</div>`).join('');
  const kpi=(l,v,s,col)=>`<div class="kpi"><div class="l">${l}</div><div class="v" style="${col?`color:${col}`:''}">${v}</div><div class="s">${s}</div></div>`;
  const scol=v=>v>=70?'var(--good)':v<50?'var(--bad)':'var(--mid)';
  const html=`<button class="back" onclick="S.quiz=null;render()">← All quizzes</button>
  <h2>${esc(A.meta.title)} <span class="small">· ${fmtD(A.meta.quiz_date)}</span></h2>
  <div class="answer"><b>In short</b><ul style="margin:6px 0 0;padding-left:18px">${cp.summary.map(s=>`<li>${esc(s)}</li>`).join('')}</ul><div style="margin-top:8px;display:flex;gap:8px;flex-wrap:wrap"><button class="btn pri" onclick="document.getElementById('plan').scrollIntoView({behavior:'smooth'})">🧭 See the action plan</button><button class="btn" onclick="printPlan('${qid}')">🖨 Print action plan</button></div></div>${warn}

  <div class="card"><h3>1 · Overall quiz performance</h3><p class="desc">${o.students_attempted} students · ${o.questions} questions</p>
   <div class="grid g4">${kpi('Class average',pc(o.average_score_pct),`${o.average_correct} of ${o.out_of} correct on average`,scol(o.average_score_pct))}${kpi('Passed (50%+)',`${o.passed} <span style="font-size:15px;color:var(--muted)">of ${o.students_attempted}</span>`,`${pc(o.pass_rate_pct)} of students`)}${kpi('Took the quiz',`${o.students_attempted} <span style="font-size:15px;color:var(--muted)">of ${o.students_expected}</span>`,`${pc(o.participation_pct)} participation`)}${kpi('Time taken',mins(o.median_time_min),'middle student (median)')}</div>
   <div class="grid g2" style="margin-top:12px"><div><div class="chartbox sm"><canvas id="cBands"></canvas></div></div>
    <div><table><tr><th>Measure</th><th>Value</th></tr><tr><td>Middle score (median)</td><td>${pc(o.median_score_pct)}</td></tr><tr><td>Highest / lowest</td><td>${pc(o.highest_score_pct)} / ${pc(o.lowest_score_pct)}</td></tr><tr><td>Spread (standard deviation)</td><td>${o.std_dev_pct===null?'—':o.std_dev_pct+' points'}</td></tr><tr><td>Blank answers</td><td>${o.unanswered_responses}</td></tr><tr><td>Very fast finishers ⚡</td><td>${o.fast_finishers.length?o.fast_finishers.map(f=>`${esc(f.student_name)} (${mins(f.time_taken_min)}, ${pc(f.score_pct)})`).join(', '):'none'}</td></tr>${A.not_attempted.length?`<tr><td>Did not take it</td><td>${A.not_attempted.map(s=>esc(s.student_name)).join(', ')}</td></tr>`:''}</table></div></div>
   ${says(`how many students fall in each score range. ${o.score_bands.map(b=>`${b.students} scored ${b.label}`).join(', ')}.`)}</div>

  <div class="card"><h3>2 · Subtopic-wise breakdown</h3><p class="desc">Every answer given on each topic, grouped by domain · click a topic for the students who struggled</p>
   <div class="legend"><span><i class="bc"></i>Correct</span><span><i class="bi"></i>Incorrect</span><span><i class="bu"></i>Blank</span></div>
   ${A.domains.map(d=>`<h4 style="margin:12px 0 6px">${esc(d.domain||'—')} <span class="chip st-${d.status}">${STATUS[d.status]} · ${pc(d.pct_correct)} correct</span></h4>
    <div class="tw" style="max-height:none"><table><tr><th>Subtopic</th><th>Questions</th><th>Correct</th><th>Incorrect</th><th>Blank</th><th style="width:30%">Share of answers</th><th>Status</th><th>Students struggling</th></tr>
    ${A.subtopics.filter(t=>(t.domain||'')===(d.domain||'')).map(t=>`<tr class="click" onclick="topicModal('${qid}','${encodeURIComponent(t.domain||'')}','${encodeURIComponent(t.topic)}')"><td><b>${esc(t.topic)}</b>${t.low_sample?' <span class="small">(few answers)</span>':''}</td><td>${t.question_nos.map(n=>'Q'+n).join(', ')}</td><td>${t.correct} <span class="small">(${pc(t.pct_correct)})</span></td><td>${t.incorrect} <span class="small">(${pc(t.pct_incorrect)})</span></td><td>${t.unanswered}</td>
     <td><div class="bar"><i class="bc" style="width:${t.pct_correct}%"></i><i class="bi" style="width:${t.pct_incorrect}%"></i><i class="bu" style="width:${t.pct_unanswered}%"></i></div></td><td><span class="chip st-${t.status}">${STATUS[t.status]}</span></td><td>${t.students_struggling} of ${t.students} ↗</td></tr>`).join('')}</table></div>`).join('')}
   ${says(`green = share of correct answers on each topic. Strong = 70%+ correct, Developing = 50–69%, Weak = below 50%.`)}</div>

  <div class="card"><h3>3 · Question-wise performance</h3><p class="desc">Click a question for its text and which options students chose</p>
   <div class="chartbox"><canvas id="cQs"></canvas></div>
   <div class="tw" style="margin-top:10px"><table><tr><th>Q</th><th>Subtopic</th><th>Correct</th><th>Incorrect</th><th>Blank</th><th>Difficulty</th><th>Most common wrong answer</th><th>Note</th></tr>
   ${A.questions.map(q=>`<tr class="click" onclick="questionModal('${qid}',${q.question_no})"><td><b>Q${q.question_no}</b></td><td>${esc(q.topic)}</td><td>${q.correct} <span class="small">(${pc(q.pct_correct)})</span></td><td>${q.incorrect}</td><td>${q.unanswered}</td><td><span class="chip d-${q.difficulty}">${q.difficulty}</span></td>
    <td>${q.versions.map(v=>v.top_wrong_option?`${esc(v.top_wrong_option.option)} — ${v.top_wrong_option.pct}%${q.has_class_versions?` <span class="small">(${v.classes.map(esc).join(', ')})</span>`:''}`:'—').join('<br>')}</td>
    <td>${q.misconception?'⚠ Common misunderstanding':''}${q.review_flag?`<span class="small">🔎 ${esc(q.review_flag)}</span>`:''}${q.has_class_versions?' <span class="small">different paper per class</span>':''}</td></tr>`).join('')}</table></div>
   ${says((()=>{const h=[...A.questions].sort((a,b)=>a.pct_correct-b.pct_correct);return `the share of students who answered each question correctly. Hardest: Q${h[0].question_no} (${pc(h[0].pct_correct)}); easiest: Q${h[h.length-1].question_no} (${pc(h[h.length-1].pct_correct)}). ⚠ marks questions where many students chose the same wrong option.`})())}</div>

  <div class="card"><h3>4 · Whole-class picture</h3><p class="desc">Strong and weak areas of the class, misunderstandings, and who to re-teach</p>
   <div class="grid g2"><div><h4 style="margin:4px 0">💪 Strong areas</h4>${cp.strong_areas.length?cp.strong_areas.map(t=>`<div class="pill" style="background:var(--goodbg)">${esc(t.topic)} · ${pc(t.pct_correct)}</div>`).join(''):'<span class="small">No topic reached 70% yet.</span>'}</div>
    <div><h4 style="margin:4px 0">🎯 Weak areas — re-teach first</h4>${cp.weak_areas.length?cp.weak_areas.map(t=>`<div class="pill" style="background:var(--badbg)">${esc(t.topic)} · ${pc(t.pct_correct)}</div>`).join(''):'<span class="small">No weak topic.</span>'}</div></div>
   ${cp.misconceptions.length?`<h4 style="margin:14px 0 4px">⚠ Common misunderstandings</h4><ul style="margin:0;padding-left:18px">${cp.misconceptions.map(m=>`<li>Q${m.question_no} (${esc(m.topic)}): ${esc(m.note)}</li>`).join('')}</ul>`:''}
   <h4 style="margin:14px 0 4px">👥 Remedial groups</h4><p class="desc">For each weak topic, the students who got less than half of its questions right</p>
   ${cp.remedial_groups.length?`<div class="tw" style="max-height:none"><table><tr><th>Topic</th><th>Class % correct</th><th>Students to re-teach</th></tr>${cp.remedial_groups.map(g=>`<tr><td><b>${esc(g.topic)}</b></td><td>${pc(g.pct_correct)}</td><td>${g.students.map(s=>`<span class="pill">${esc(s.student_name)} ${s.correct}/${s.out_of}</span>`).join('')}</td></tr>`).join('')}</table></div>`:'<span class="small">No remedial group needed.</span>'}
   <h4 style="margin:14px 0 4px">🧑‍🎓 Students needing support (below 50%) · ${cp.students_needing_support.length}</h4>
   <div>${cp.students_needing_support.map(s=>`<span class="pill link" onclick="studentModal('${s.student_id}')">${esc(s.student_name)} · ${pc(s.score_pct)}${s.fast_finisher?' ⚡':''}</span>`).join('')||'<span class="small">None.</span>'}</div></div>

  <div class="card" id="plan"><div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap"><h3 style="margin:0">5 · Action plan — what to do before the next quiz</h3><span style="margin-left:auto;display:flex;gap:8px"><button class="btn" onclick="aiSuggestions('${qid}')">✨ AI suggestions</button><button class="btn pri" onclick="printPlan('${qid}')">🖨 Print / PDF</button></span></div>
   ${planHTML(A,qid,false)}</div>

  <div class="card"><h3>All students in this quiz</h3><div class="tw"><table><tr><th>Student</th><th>Marks</th><th>Score</th><th>Time</th><th>Weak topics</th></tr>
   ${A.students.map(s=>`<tr class="click" onclick="studentModal('${s.student_id}')"><td>${esc(s.student_name)}</td><td>${s.correct} / ${s.out_of}</td><td><b style="color:${scol(s.score_pct)}">${pc(s.score_pct)}</b></td><td>${mins(s.time_taken_min)}${s.fast_finisher?' ⚡':''}</td><td>${s.weak_topics.map(t=>`<span class="pill">${esc(t)}</span>`).join('')}</td></tr>`).join('')}</table></div></div>`;
  return {html,after:()=>{
    mk('cBands',{type:'bar',data:{labels:o.score_bands.map(b=>b.label),datasets:[{label:'Students',data:o.score_bands.map(b=>b.students),backgroundColor:['#e2525c','#f59e0b','#60a5fa','#22a565'],borderRadius:6}]},options:{plugins:{legend:{display:false}},scales:{y:{beginAtZero:true,ticks:{precision:0},title:{display:true,text:'Students'}}}}});
    mk('cQs',{type:'bar',data:{labels:A.questions.map(q=>'Q'+q.question_no),datasets:[{label:'% correct',data:A.questions.map(q=>q.pct_correct),backgroundColor:A.questions.map(q=>q.difficulty==='easy'?'#22a565':q.difficulty==='hard'?'#e2525c':'#f59e0b'),borderRadius:5}]},options:{onClick:(e,els)=>{if(els[0])questionModal(qid,A.questions[els[0].index].question_no)},plugins:{legend:{display:false},tooltip:{callbacks:{afterLabel:x=>A.questions[x.dataIndex].topic}}},scales:{y:{min:0,max:100,title:{display:true,text:'% of students correct'}}}}});
  }};
}
function topicModal(qid,d,t){d=decodeURIComponent(d);t=decodeURIComponent(t);const A=TA.quizAnalytics(S.data,qid,{classIds:[S.cls]});const x=A.subtopics.find(s=>(s.domain||'')===d&&s.topic===t);
  openModal(`<h3>${esc(x.topic)} <span class="chip st-${x.status}">${STATUS[x.status]}</span></h3><p class="desc">${esc(x.domain||'')} · questions ${x.question_nos.map(n=>'Q'+n).join(', ')} · ${x.correct} correct, ${x.incorrect} incorrect, ${x.unanswered} blank (${pc(x.pct_correct)} correct)</p>
  <p><b>${x.students_mastered}</b> students mastered it (70%+), <b>${x.students_struggling}</b> struggled (below 50%).</p>
  <table><tr><th>Student who struggled</th><th>Correct on this topic</th></tr>${x.struggling_students.map(s=>`<tr class="click" onclick="studentModal('${s.student_id}')"><td>${esc(s.student_name)}</td><td>${s.correct} of ${s.out_of}</td></tr>`).join('')||'<tr><td colspan=2>None</td></tr>'}</table>`)}
function questionModal(qid,no){const A=TA.quizAnalytics(S.data,qid,{classIds:[S.cls]});const q=A.questions.find(x=>x.question_no===no);
  openModal(`<h3>Q${q.question_no} · ${esc(q.topic)} <span class="chip d-${q.difficulty}">${q.difficulty}</span></h3><p class="desc">${q.correct} of ${q.responses} correct (${pc(q.pct_correct)})${q.discrimination!==null?` · discrimination ${q.discrimination}`:''}</p>
  ${q.versions.map((v,i)=>`<div class="card" style="margin:8px 0">${q.has_class_versions?`<div class="small">Version ${v.version} · ${v.classes.map(esc).join(', ')}</div>`:''}<p style="white-space:pre-wrap">${esc(v.text)}</p><p>Correct answer: <b>${esc(v.correct_option)}</b></p><div class="chartbox sm"><canvas id="qopt${i}"></canvas></div>${v.misconception?`<div class="warn">⚠ ${v.top_wrong_option.pct}% chose ${esc(v.top_wrong_option.option)} — a common misunderstanding worth discussing in class.</div>`:''}</div>`).join('')}`,
  ()=>q.versions.forEach((v,i)=>{const keys=[...new Set(['A','B','C','D',...Object.keys(v.option_counts)])].sort((a,b)=>a==='Blank'?1:b==='Blank'?-1:a.localeCompare(b));mk('qopt'+i,{type:'bar',data:{labels:keys,datasets:[{label:'Students',data:keys.map(k=>v.option_counts[k]||0),backgroundColor:keys.map(k=>k===v.correct_option?'#22a565':k==='Blank'?'#c4c8d3':'#e2525c'),borderRadius:5}]},options:{plugins:{legend:{display:false}},scales:{y:{beginAtZero:true,ticks:{precision:0}}}}})}))}

/* ---------------- 3. class trends ---------------- */
function viewTrends(){
  const T=S.trends;const qs=T.meta.quizzes;const tl=T.timeline;
  const L=T.learning.filter(l=>l.has_data&&l.points.some(p=>p.minutes>0));if(!S.trendQuiz||!L.find(l=>l.quiz_id===S.trendQuiz))S.trendQuiz=L.length?L[L.length-1].quiz_id:null;const lq=L.find(l=>l.quiz_id===S.trendQuiz);
  const heat=v=>v===null||v===undefined?'#f3f4f6':v>=70?'#bbf7d0':v>=50?'#fde68a':'#fecaca';
  const last=tl[tl.length-1],first=tl[0];
  const html=`<h2>Class trends</h2><div class="answer"><ul style="margin:0;padding-left:18px">${T.summary.map(s=>`<li>${esc(s)}</li>`).join('')}</ul></div>
  ${T.alerts.length?`<div class="card"><h3>🔔 Needs attention</h3><ul style="margin:6px 0 0;padding-left:18px">${T.alerts.map(a=>`<li>${esc(a.message)}${a.students?` <span class="small">${a.students.slice(0,10).map(esc).join(', ')}${a.students.length>10?'…':''}</span>`:''}</li>`).join('')}</ul></div>`:''}
  ${trendPlanHTML()}
  <div class="card"><h3>Class average across quizzes</h3><p class="desc">Average score (line) and share of students who passed (bars) in each quiz · click a point for that quiz</p><div class="chartbox"><canvas id="tAvg"></canvas></div>
   ${says(first&&last&&first!==last?`the class went from ${pc(first.average_score_pct)} on ${esc(first.title)} to ${pc(last.average_score_pct)} on ${esc(last.title)}. Each quiz covers different topics, so look at the topic table below for like-for-like progress.`:'')}</div>
  <div class="card"><h3>Topic strength over time</h3><p class="desc">% correct on each topic in each quiz it appeared · green 70%+, yellow 50–69%, red below 50%</p>
   <div class="tw"><table class="heat"><tr><th>Domain</th><th>Topic</th>${qs.map(q=>`<th style="text-align:center">${esc(q.title.replace(/ - Mathematics IX/,''))}<br><span class="small">${sd(q.quiz_date)}</span></th>`).join('')}<th>Change</th></tr>
   ${T.topics.map(t=>`<tr><td class="small">${esc(t.domain||'')}</td><td>${esc(t.topic)}</td>${qs.map(q=>{const c=t.by_quiz[q.quiz_id];return `<td class="h" style="background:${heat(c&&c.pct_correct)}">${c?c.pct_correct+'%':''}</td>`}).join('')}<td>${t.change_pct===null?'—':(t.change_pct>0?'+':'')+t.change_pct+' pts'}</td></tr>`).join('')}</table></div>
   ${says((()=>{const w=T.topics.filter(t=>t.status==='weak').sort((a,b)=>a.latest_pct_correct-b.latest_pct_correct);return w.length?`${w.length} topics are weak on their latest test; weakest: ${w.slice(0,3).map(t=>`${esc(t.topic)} (${t.latest_pct_correct}%)`).join(', ')}.`:'no topic is weak on its latest test.'})())}</div>
  <div class="card"><h3>Learning Chat & AI-Guided Practice vs results</h3><p class="desc">One dot per student: time spent in the period before the quiz vs correct answers</p>
   ${L.length?`<div class="chips">${L.map(l=>`<button class="${l.quiz_id===S.trendQuiz?'on':''}" onclick="S.trendQuiz='${l.quiz_id}';render()">${esc(l.title.replace(/ - Mathematics IX/,''))} · ${sd(l.quiz_date)}</button>`).join('')}</div>
   <div class="chips">${[['both','Both'],['practice','🧩 AI-Guided Practice'],['chat','💬 Learning Chat']].map(([k,n])=>`<button class="${S.learnK===k?'on':''}" onclick="S.learnK='${k}';render()">${n}</button>`).join('')}</div>
   <div class="chartbox"><canvas id="tLearn"></canvas></div>
   ${says(lq?`before ${esc(lq.title)}, ${lq.students_using} of ${lq.students_with_data} students used Learning Chat or AI-Guided Practice (${mins(lq.learning_chat_min_total)} chat, ${mins(lq.ai_practice_min_total)} practice in total). There is ${esc(lq.link)} between time spent and marks${lq.extra_correct_answers_per_hour!==null&&Math.abs(lq.correlation_minutes_vs_score||0)>=0.15?` (about ${lq.extra_correct_answers_per_hour>0?'+':''}${lq.extra_correct_answers_per_hour} correct answers per extra hour)`:''}.${lq.non_users_average_score_pct!==null&&lq.users_average_score_pct!==null?` Users averaged ${pc(lq.users_average_score_pct)}, non-users ${pc(lq.non_users_average_score_pct)}.`:''}`:'')}`:'<p class="small">No learning time recorded for this class yet.</p>'}</div>`;
  return {html,after:()=>{
    mk('tAvg',{data:{labels:tl.map(t=>`${t.title.replace(/ - Mathematics IX/,'')} · ${sd(t.quiz_date)}`),datasets:[{type:'line',label:'Class average %',data:tl.map(t=>t.average_score_pct),borderColor:ccol(S.cls),backgroundColor:ccol(S.cls),borderWidth:3,pointRadius:5,tension:.2,yAxisID:'y'},{type:'bar',label:'Passed (50%+) %',data:tl.map(t=>t.pass_rate_pct),backgroundColor:'rgba(148,163,184,.35)',borderRadius:5,yAxisID:'y'}]},
      options:{onClick:(e,els)=>{if(els[0])openQuiz(tl[els[0].index].quiz_id)},plugins:{tooltip:{callbacks:{afterBody:it=>{const t=tl[it[0].dataIndex];return `${t.students_attempted} of ${t.students_expected} took it`}}}},scales:{y:{min:0,max:100,title:{display:true,text:'%'}}}}});
    if(lq){const k=S.learnK;const val=p=>k==='chat'?(p.chat||0):k==='practice'?(p.practice||0):p.minutes;const pts=lq.points.filter(p=>p.score!==null);const qz=qs.find(q=>q.quiz_id===lq.quiz_id);
      const xs=pts.map(val),ys=pts.map(p=>Math.round(p.score*qz.total_questions));const n=xs.length,mx=xs.reduce((a,b)=>a+b,0)/n,my=ys.reduce((a,b)=>a+b,0)/n;let sxy=0,sxx=0;xs.forEach((x,i)=>{sxy+=(x-mx)*(ys[i]-my);sxx+=(x-mx)**2});const sl=sxx?sxy/sxx:0,xmax=Math.max(10,...xs)*1.05;
      mk('tLearn',{type:'scatter',data:{datasets:[{label:'Students',data:pts.map((p,i)=>({x:Math.round(xs[i]*10)/10,y:ys[i],p})),backgroundColor:ccol(S.cls),pointRadius:6,pointHoverRadius:8},{type:'line',label:'Trend',data:[{x:0,y:my-sl*mx},{x:xmax,y:my-sl*mx+sl*xmax}],borderColor:'#dc2626',borderDash:[7,5],pointRadius:0}]},
        options:{onClick:(e,els)=>{const el=els[0];if(el&&el.datasetIndex===0)studentModal(pts[el.index].student_id)},plugins:{tooltip:{callbacks:{label:x=>x.raw.p?`${x.raw.p.student_name}: ${mins(x.raw.x)} · ${x.raw.y}/${qz.total_questions} correct`:'Trend'}}},scales:{x:{min:0,max:Math.ceil(xmax/10)*10,title:{display:true,text:'Minutes in the period before the quiz'}},y:{min:0,max:qz.total_questions,title:{display:true,text:`Correct answers (out of ${qz.total_questions})`}}}}})}
  }};
}

/* ---------------- 4. students ---------------- */
function viewStudents(){
  const T=S.trends;const qs=T.meta.quizzes;const col=v=>v===undefined?'#f3f4f6':v.score_pct>=70?'#bbf7d0':v.score_pct>=50?'#fde68a':'#fecaca';
  return {html:`<h2>Students</h2><div class="answer">${T.students.length} students · ${T.students.filter(s=>s.change_since_first_pct>0).length} improved since their first quiz · ${T.students.filter(s=>s.below_pass_latest).length} below 50% on their latest quiz. Click a name for the full report.<div style="margin-top:8px;display:flex;gap:8px;flex-wrap:wrap"><button class="btn" onclick="printReportCards(S.trends.students.map(s=>s.student_id),'en')">🖨 All report cards (English)</button><button class="btn" onclick="printReportCards(S.trends.students.map(s=>s.student_id),'ur')">🖨 تمام رپورٹ کارڈ (اردو)</button></div></div>
  <div class="card"><div class="tw"><table class="heat"><tr><th>Student</th>${qs.map(q=>`<th style="text-align:center">${esc(q.title.replace(/ - Mathematics IX/,''))}<br><span class="small">${sd(q.quiz_date)}</span></th>`).join('')}<th>Change since first</th><th>Badges</th><th>Next target</th></tr>
  ${T.students.map(s=>`<tr class="click" onclick="studentModal('${s.student_id}')"><td>${esc(s.student_name)}${s.declining_twice?' <span title="Lower in each of the last 2 quizzes">📉</span>':''}</td>${qs.map(q=>{const m=s.marks[q.quiz_id];return `<td class="h" style="background:${col(m)}">${m?`${m.correct}/${m.out_of}`:'<span class="small">absent</span>'}</td>`}).join('')}<td>${s.change_since_first_pct===null?'—':(s.change_since_first_pct>0?'+':'')+s.change_since_first_pct+' pts'}</td><td>${s.badges.map(b=>`<span title="${esc(b.label)}: ${esc(b.reason)}">${b.icon}</span>`).join(' ')}</td><td>${s.goal.next_quiz_target_pct}%</td></tr>`).join('')}</table></div><div class="small" style="margin-top:8px">${Object.values(TA.BADGES).map(b=>`${b.icon} ${esc(b.label)}`).join(' · ')}</div></div>`};
}
function studentModal(id){const R=TA.studentReport(S.data,id);
  openModal(`<h3>${esc(R.student.student_name)} <span class="small">· ${esc(R.student.class_name||'')}</span></h3><p class="desc">${R.summary.quizzes_taken} quizzes · first ${pc(R.summary.first_score_pct)} → latest ${pc(R.summary.latest_score_pct)}${R.summary.change_since_first_pct!==null?` (${R.summary.change_since_first_pct>0?'+':''}${R.summary.change_since_first_pct} points)`:''}</p>
  <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px"><button class="btn" onclick="printReportCards(['${R.student.student_id}'],'en')">🖨 Report card (English)</button><button class="btn" onclick="printReportCards(['${R.student.student_id}'],'ur')">🖨 رپورٹ کارڈ (اردو)</button></div>
  ${R.badges.length?`<div>${R.badges.map(b=>`<span class="badge" title="${esc(b.reason)}">${b.icon} ${esc(b.label)} — <span class="small">${esc(b.reason)}</span></span>`).join('')}</div>`:''}
  <div class="grid g2" style="margin:8px 0"><div class="goal"><div class="l">🎯 Next quiz target</div><b>${R.goal.next_quiz_target_pct}%</b> or more</div><div class="goal"><div class="l">💪 Weekly practice goal</div><b>${R.goal.weekly_practice_target_min} min</b> <span class="small">(last period: ${mins(R.goal.last_period_practice_min)})</span></div></div>
  <div class="answer"><b>Next steps</b><ul style="margin:4px 0 0;padding-left:18px">${R.report_card.en.map(l=>`<li>${esc(l)}</li>`).join('')}</ul></div>
  <div class="chartbox sm"><canvas id="sLine"></canvas></div>
  <table style="margin-top:10px"><tr><th>Quiz</th><th>Marks</th><th>Time</th><th>💬 Chat / 🧩 Practice before it</th><th>Weak topics</th></tr>${R.quizzes.map(q=>`<tr><td>${esc(q.title)}<br><span class="small">${fmtD(q.quiz_date)}</span></td><td>${q.took?`${q.correct}/${q.out_of} (${pc(q.score_pct)})`:'<span class="small">did not take it</span>'}</td><td>${mins(q.time_taken_min)}${q.fast_finisher?' ⚡':''}</td><td>${mins(q.learning_chat_min)} / ${mins(q.ai_practice_min)}</td><td>${q.weak_topics.map(t=>`<span class="pill">${esc(t.topic)} ${t.correct}/${t.out_of}</span>`).join('')}</td></tr>`).join('')}</table>`,
  ()=>mk('sLine',{type:'line',data:{labels:R.quizzes.map(q=>sd(q.quiz_date)),datasets:[{label:'Score %',data:R.quizzes.map(q=>q.score_pct),borderColor:ccol(R.student.class_id),backgroundColor:ccol(R.student.class_id),spanGaps:true,borderWidth:3,pointRadius:5}]},options:{plugins:{legend:{display:false}},scales:{y:{min:0,max:100}}}}))}
function openModal(html,after){$('mbox').innerHTML=`<button class="x" onclick="closeModal()">✕ Close</button>`+html;$('modal').classList.remove('hidden');if(window.renderMathInElement)try{renderMathInElement($('mbox'),{delimiters:[{left:'$$',right:'$$',display:true},{left:'$',right:'$',display:false}],throwOnError:false})}catch(e){}after&&after()}
function closeModal(){$('modal').classList.add('hidden')}

/* ---------------- 5. action plan, tracking, print, AI suggestions, report cards ---------------- */
const URDU_CSS='https://cdn.jsdelivr.net/npm/@fontsource/noto-nastaliq-urdu@5.3.1/400.css';
const ActionStore={ // where "Mark as done" is saved: the backend when ANALYTICS_API is set, otherwise this browser (demo)
  load(){try{return JSON.parse(localStorage.getItem('ta_action_status')||'[]')}catch(e){return []}},
  async save(row){
    if(window.ANALYTICS_API){const r=await fetch(`${window.ANALYTICS_API}/classes/${encodeURIComponent(row.class_id)}/action-status`,{method:'PUT',credentials:'include',headers:{'Content-Type':'application/json'},body:JSON.stringify(row)});if(!r.ok)throw new Error('server '+r.status);return}
    try{const all=this.load().filter(r=>!(r.class_id===row.class_id&&r.action_key===row.action_key));all.push(row);localStorage.setItem('ta_action_status',JSON.stringify(all))}catch(e){}
  }
};
function applyActionStatus(){ if(window.ANALYTICS_API)return; const rows=ActionStore.load(); const keep=(S.data.action_status||[]).filter(r=>!rows.some(x=>x.class_id===r.class_id&&x.action_key===r.action_key)); S.data.action_status=[...keep,...rows]; }
function isDone(key){return (S.data.action_status||[]).some(r=>r.class_id===S.cls&&r.action_key===key&&r.status==='done')}
const KEYS=[];function keyIdx(k){let i=KEYS.indexOf(k);if(i<0){KEYS.push(k);i=KEYS.length-1}return i}
function toggleDoneAt(i,qid,el){return toggleDone(KEYS[i],qid,el)}
async function toggleDone(key,qid,el){
  const row={class_id:S.cls,quiz_id:qid,action_key:key,status:el.checked?'done':'todo',done_at:el.checked?new Date().toISOString().slice(0,10):null,teacher_id:S.teacher};
  const before=S.data.action_status||[];
  S.data.action_status=before.filter(r=>!(r.class_id===row.class_id&&r.action_key===row.action_key));S.data.action_status.push(row);
  try{await ActionStore.save(row)}catch(e){S.data.action_status=before;el.checked=!el.checked;alert('Could not save: '+e.message);return}
  S.trends=TA.classTrends(S.data,{classIds:[S.cls]});
  const card=el.closest('.act');if(card)card.classList.toggle('done',el.checked);
}
const goalTxt=g=>g.unit==='%'?`${pc(g.current)} → <b>${pc(g.target)}</b>`:`${g.current}${g.out_of?`/${g.out_of}`:''} → <b>${g.target}</b>`;
function namesHTML(list,max=8){if(!list.length)return '';const id='n'+Math.random().toString(36).slice(2,8);const chip=x=>`<span class="pill">${esc(x.student_name)}${x.note?` · ${esc(x.note)}`:''}</span>`;
  return `<div>${list.slice(0,max).map(chip).join('')}${list.length>max?`<span id="${id}" style="display:none">${list.slice(max).map(chip).join('')}</span><span class="link small" onclick="document.getElementById('${id}').style.display='inline';this.remove()"> +${list.length-max} more</span>`:''}</div>`}
function actionsHTML(actions,qid,forPrint){return `<div class="alist">${actions.map(a=>`<div class="arow ${a.key&&!forPrint&&isDone(a.key)?'done':''}"><span class="prio">${a.priority}</span><div style="flex:1;min-width:0"><b class="atitle">${esc(a.title)}</b>${a.why?` <span class="small">— ${esc(a.why)}</span>`:''}
  <ul class="steps">${a.steps.map(s=>`<li>${esc(s)}</li>`).join('')}</ul>${namesHTML(a.students||[],forPrint?99:8)}${a.pairs?namesHTML(a.pairs.map(p=>({student_name:`${p.helper} → ${p.learner}`,note:p.topic||''})),99):''}${a.success_check?`<div class="succ">🎯 ${esc(a.success_check)}</div>`:''}</div>
  ${a.key&&qid&&!forPrint?`<label class="donebox"><input type="checkbox" ${isDone(a.key)?'checked':''} onchange="toggleDoneAt(${keyIdx(a.key)},'${qid}',this)"> Done</label>`:''}</div>`).join('')}</div>`}
function planHTML(A,qid,forPrint){
  const P=A.action_plan;
  return `<div class="answer" style="background:#eefbf3;border-color:#bfe8cf"><b>🧭 ${esc(P.headline)}</b></div>
   <div class="goals">${P.goals.map(g=>`<div class="goal"><div class="l">${esc(g.label)}</div><div>${goalTxt(g)}</div></div>`).join('')}</div>
   <h4 style="margin:14px 0 6px">✅ Do this</h4>${actionsHTML(P.actions,qid,forPrint)}
   <h4 style="margin:14px 0 6px">🗓 This week</h4><div class="days">${P.week_plan.map(d=>`<div class="day"><div class="dn">Day ${d.day}</div><b>${esc(d.focus)}</b><div class="small">${esc(d.activities[0]||'')}</div></div>`).join('')}</div>
   <h4 style="margin:14px 0 6px">👥 Groups</h4><div class="grps">${P.groups.map(g=>`<div class="grp g-${g.key}"><b>${esc(g.label)}</b> <span class="small">${esc(g.range)} · ${g.students.length}</span><div class="small" style="margin:2px 0 4px">${esc(g.what_to_do)}</div>${namesHTML(g.students.map(s=>({student_name:s.student_name,note:pc(s.score_pct)})),forPrint?99:6)||'<span class="small">—</span>'}</div>`).join('')}</div>`;
}
const PRINT_CSS=`body{font-family:Inter,Segoe UI,Arial,sans-serif;color:#1f2937;font-size:12px;margin:18px}h1{font-size:18px;color:#1f2865;margin:0 0 4px}h4{color:#1f2865}.small{color:#6b7280;font-size:11px}.pill{display:inline-block;margin:1px 3px 1px 0;padding:1px 7px;border-radius:9px;background:#f1f2f8;font-size:11px}
.answer{background:#eefbf3;border:1px solid #bfe8cf;border-radius:8px;padding:8px 10px}.goals{display:grid;grid-template-columns:repeat(4,1fr);gap:6px}.goal{border:1px solid #e5e7ef;border-radius:8px;padding:6px 8px}.goal .l{font-weight:700;font-size:11px;color:#6b7280}
.act,.arow{border:1px solid #e5e7ef;border-radius:8px;padding:8px 10px;margin-bottom:6px;break-inside:avoid;display:flex;gap:8px}.alist{display:block}.acth{display:flex;gap:8px;align-items:center}.prio{background:#1f2865;color:#fff;border-radius:50%;width:20px;height:20px;display:inline-flex;align-items:center;justify-content:center;font-size:11px}.steps{margin:4px 0 4px 18px;padding:0}.succ{color:#15803d;font-size:11px;margin-top:4px}
.days{display:grid;grid-template-columns:repeat(5,1fr);gap:6px}.day{border:1px solid #e5e7ef;border-radius:8px;padding:6px 8px;break-inside:avoid}.day ul{margin:4px 0 0 14px;padding:0}.dn{font-size:11px;color:#6b7280;font-weight:700}
.grps{display:grid;grid-template-columns:repeat(4,1fr);gap:6px}.grp{border:1px solid #e5e7ef;border-radius:8px;padding:6px 8px;break-inside:avoid}table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid #e5e7ef;padding:3px 5px;text-align:left}
.card{border:1.5px solid #1f2865;border-radius:12px;padding:16px 18px;margin-bottom:14px;break-after:page}.card:last-child{break-after:auto}.ur{direction:rtl;text-align:right;font-family:'Noto Nastaliq Urdu',serif;line-height:2.3;font-size:14px}.ur ul{margin:4px 20px 4px 0;padding:0}.badge{display:inline-block;border:1px solid #f3e3a3;background:#fffbea;border-radius:10px;padding:2px 8px;margin:2px}
@page{size:A4;margin:12mm}`;
function printDoc(title,body,urdu){
  const html=`<!DOCTYPE html><html><head><meta charset="utf-8"><title>${esc(title)}</title>${urdu?`<link rel="stylesheet" href="${URDU_CSS}">`:''}<style>${PRINT_CSS}</style></head><body>${body}</body></html>`;
  window.__lastPrint=html; let f=$('printFrame'); if(f)f.remove(); f=document.createElement('iframe'); f.id='printFrame'; f.style.cssText='position:fixed;width:0;height:0;border:0;right:0;bottom:0';
  document.body.appendChild(f); f.onload=()=>setTimeout(()=>{try{f.contentWindow.focus();f.contentWindow.print()}catch(e){}},urdu?700:150); f.srcdoc=html;
}
function printPlan(qid){const A=TA.quizAnalytics(S.data,qid,{classIds:[S.cls]});const c=S.allClasses.find(x=>x.class_id===S.cls);const t=S.allTeachers.find(x=>x.teacher_id===S.teacher);
  printDoc(`Action plan — ${A.meta.title}`,`<h1>Action plan · ${esc(A.meta.title)}</h1><div class="small">${esc(c?c.class_name:'')} · ${esc(t?t.teacher_name:'')} · quiz on ${fmtD(A.meta.quiz_date)} · class average ${pc(A.overview.average_score_pct)}</div><br>${planHTML(A,qid,true)}`)}
function reportCardHTML(R,lang){
  const rc=R.report_card, ur=lang==='ur', lines=ur?rc.ur:rc.en;
  const rows=R.quizzes.map(q=>`<tr><td>${esc(q.title)}</td><td>${fmtD(q.quiz_date)}</td><td>${q.took?`${q.correct}/${q.out_of} (${pc(q.score_pct)})`:(ur?'غیر حاضر':'absent')}</td></tr>`).join('');
  const T=ur?{t:'رپورٹ کارڈ',c:'کلاس',m:'نمبر',n:'اگلے اقدامات',b:'بیجز',p:'والدین کے لیے',s:'استاد کے دستخط'}:{t:'Report card',c:'Class',m:'Marks',n:'Next steps',b:'Badges',p:'For parents',s:"Teacher's signature"};
  return `<div class="card"><h1>${T.t} · ${esc(R.student.student_name)}</h1><div class="small">${T.c}: ${esc(R.student.class_name||'')}</div>
   <table style="margin:8px 0" dir="ltr"><tr><th>Quiz</th><th>Date</th><th>${ur?'Marks':T.m}</th></tr>${rows}</table>
   <div class="${ur?'ur':''}"><b>${T.n}</b><ul>${lines.map(l=>`<li>${esc(l)}</li>`).join('')}</ul>
   ${R.badges.length?`<b>${T.b}</b><div>${R.badges.map(b=>`<span class="badge">${b.icon} ${esc(ur?b.label_ur:b.label)} — ${esc(ur?b.reason_ur:b.reason)}</span>`).join('')}</div>`:''}
   <p><b>${T.p}:</b> ${esc(ur?rc.parent_note_ur:rc.parent_note_en)}</p><p style="margin-top:24px">${T.s}: ____________________</p></div></div>`;
}
function printReportCards(ids,lang){const body=ids.map(id=>reportCardHTML(TA.studentReport(S.data,id),lang)).join('');printDoc(lang==='ur'?'رپورٹ کارڈ':'Report cards',body,lang==='ur')}
async function aiSuggestions(qid){
  const A=TA.quizAnalytics(S.data,qid,{classIds:[S.cls]});const P=TA.aiSuggestionPrompt(A,{language:'en'});
  if(window.AI_SUGGEST_API){openModal('<h3>✨ AI suggestions</h3><div class="loading">Asking IqbalAI…</div>');
    try{const r=await fetch(`${window.AI_SUGGEST_API}/classes/${encodeURIComponent(S.cls)}/quizzes/${encodeURIComponent(qid)}/ai-suggestions`,{method:'POST',credentials:'include',headers:{'Content-Type':'application/json'},body:JSON.stringify({language:'en',context:P.context})});const j=await r.json();if(!r.ok)throw new Error(j.error||('server '+r.status));openModal(renderAi(j))}catch(e){openModal(`<h3>✨ AI suggestions</h3><div class="warn">Could not get suggestions: ${esc(e.message)}</div>`)}return}
  openModal(`<h3>✨ AI suggestions</h3><p class="desc">The action plan above uses built-in rules: free, fast and always the same. This button asks IqbalAI's AI for <b>topic-specific</b> teaching ideas, a worked example and 3 practice questions for each weak topic, plus how to correct each common misunderstanding.</p>
   <div class="warn">Demo mode: no AI is connected. In the live system the backend sends the prompt below to IqbalAI's model (<code>POST /api/classes/{classId}/quizzes/{quizId}/ai-suggestions</code>) and this window shows the answer.</div>
   <details><summary class="link">Show the prompt that will be sent</summary><pre style="white-space:pre-wrap;font-size:12px;background:#f6f7fb;padding:10px;border-radius:8px;max-height:320px;overflow:auto">${esc(P.system+'\n\n'+P.user)}</pre></details>`)}
function renderAi(j){return `<h3>✨ AI suggestions <span class="small">— written by AI, check before use</span></h3>${(j.topics||[]).map(t=>`<div class="card"><h3>${esc(t.topic)}</h3><p><b>Why students struggle:</b> ${esc(t.why_students_struggle)}</p><p><b>How to teach it:</b> ${esc(t.how_to_teach_it)}</p><p><b>Worked example:</b> ${esc(t.worked_example)}</p><b>Practice questions</b><ol>${(t.practice_questions||[]).map(q=>`<li>${esc(q)}</li>`).join('')}</ol></div>`).join('')}
  ${(j.misconceptions||[]).map(m=>`<div class="warn"><b>Q${m.question_no}:</b> ${esc(m.what_students_think)} → ${esc(m.how_to_correct_it)}</div>`).join('')}${j.general_tip?`<div class="says">💡 ${esc(j.general_tip)}</div>`:''}`}
function trendPlanHTML(){
  const P=S.trends.action_plan, fs=P.follow_up_summary;
  const vcls={'now strong':'st-strong','improved':'st-strong','no real change':'st-developing','worse':'st-weak','not tested again yet':''};
  const fu=P.follow_up.filter(f=>f.retaught||f.verdict!=='not tested again yet');
  return `<div class="card"><h3>🧭 What to do next (across all quizzes)</h3>${P.actions.length?actionsHTML(P.actions,null,false):'<span class="small">Nothing urgent.</span>'}</div>
  <div class="card"><h3>✅ Did it work? Weak topics and what happened next</h3><p class="desc">Each time a topic was weak, its % correct the next time it was tested. "Re-taught" = the teacher ticked Done on that quiz's action plan.</p>
   ${fs.retaught_topics?`<div class="answer">Topics you re-taught changed by <b>${fs.retaught_avg_change_pts>0?'+':''}${fs.retaught_avg_change_pts} points</b> on average; other weak topics changed by ${fs.other_avg_change_pts>0?'+':''}${fs.other_avg_change_pts??'—'} points.</div>`:`<div class="small" style="margin-bottom:8px">Tick "Done" on a quiz's re-teach actions to compare re-taught topics with the rest.</div>`}
   <div class="tw"><table><tr><th>Topic</th><th>Weak in</th><th>Before</th><th>Next tested in</th><th>After</th><th>Change</th><th>Re-taught</th><th>Result</th></tr>
   ${fu.map(f=>`<tr><td><b>${esc(f.topic)}</b></td><td>${esc(f.weak_quiz_title.replace(/ - Mathematics IX/,''))}</td><td>${pc(f.before_pct)}</td><td>${f.after_quiz_title?esc(f.after_quiz_title.replace(/ - Mathematics IX/,'')):'—'}</td><td>${pc(f.after_pct)}</td><td>${f.change_pts===null?'—':(f.change_pts>0?'+':'')+f.change_pts+' pts'}</td><td>${f.retaught?`✔ ${esc(f.done_at||'')}`:'—'}</td><td><span class="chip ${vcls[f.verdict]||''}">${esc(f.verdict)}</span></td></tr>`).join('')||'<tr><td colspan=8 class="small">No weak topic has been tested twice yet.</td></tr>'}</table></div>
   ${(()=>{const w=P.follow_up.filter(f=>f.verdict==='not tested again yet');return w.length?`<p class="small" style="margin-top:8px">Waiting for a re-test: ${w.map(f=>esc(f.topic)).join(', ')}.</p>`:''})()}</div>`;
}

document.addEventListener('keydown',e=>{if(e.key==='Escape')closeModal()});
boot();
