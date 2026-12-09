/* Teacher → Scenario Assessments. List, guided setup (essentials + auto-uploading documents),
   AI question drafts (review / edit / approve / reject / regenerate / publish) and submission
   review (AI breakdown, evidence, override, retry). All text from the server is escaped. */
(function () {
  var API = '/api/lms/scenario';
  var state = { list: [], detail: null, tab: 'setup', subs: null, sub: null, classes: [], poll: null, editing: {}, draft: null, moreOpen: false };
  var DOC_TYPES = [
    ['learning', 'Learning content', 'Course material. The AI only uses this for facts and concepts.', 'fa-book-open'],
    ['sample_questions', 'Sample questions', 'Your example questions. Used for style and difficulty, never copied.', 'fa-list-check'],
    ['reference_answers', 'Reference answers', 'Model explanations used only for grading. Never shown to students.', 'fa-key']
  ];
  var DIFFS = [['easy', 'Easy'], ['medium', 'Medium'], ['hard', 'Hard']];
  var RUBRIC_COLORS = ['#5f3c76', '#0ea5e9', '#8b5cf6', '#14b8a6', '#f59e0b', '#ec4899'];

  function $(id) { return document.getElementById(id); }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function badge(s, label) { return '<span class="sba-badge sba-b-' + esc(s) + '">' + esc(label || String(s).replace(/_/g, ' ')) + '</span>'; }
  function toast(msg, type) { if (typeof window.showToast === 'function') window.showToast(msg, type || 'success'); }
  function fmt(d) { if (!d) return '—'; try { return new Date(d + (d.endsWith('Z') ? '' : 'Z')).toLocaleString(); } catch (e) { return d; } }
  function ago(d) {
    if (!d) return '';
    var t = Date.parse(d + (d.endsWith('Z') ? '' : 'Z'));
    if (isNaN(t)) return '';
    var s = Math.max(0, (Date.now() - t) / 1000);
    if (s < 60) return 'just now';
    if (s < 3600) return Math.round(s / 60) + ' min ago';
    if (s < 86400) return Math.round(s / 3600) + ' h ago';
    return new Date(t).toLocaleDateString();
  }
  function pages(r) { return r.page_start === r.page_end || !r.page_end ? 'p. ' + r.page_start : 'pp. ' + r.page_start + '–' + r.page_end; }
  function plural(n, w) { return n + ' ' + w + (n === 1 ? '' : 's'); }

  async function api(url, opts) { return lmsApi(API + url, opts); }
  function jsonOpts(method, body) { return { method: method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) }; }

  /* ── list ─────────────────────────────────────────────────────────── */
  async function load() {
    stopPoll();
    $('tdSbaList').style.display = '';
    $('tdSbaDetail').style.display = 'none';
    state.detail = null;
    state.draft = null;
    var box = $('tdSbaTable');
    box.innerHTML = '<div class="td-empty"><div class="td-spinner"></div></div>';
    try {
      state.list = await api('/assessments');
    } catch (e) {
      box.innerHTML = '<div class="td-empty"><p class="td-error">' + esc(e.message) + '</p></div>';
      return;
    }
    if (!state.list.length) {
      box.innerHTML = '<div class="sba-empty"><div class="sba-empty-ico"><i class="fas fa-clipboard-list"></i></div>' +
        '<h3>No scenario assessments yet</h3><p>Upload a chapter PDF and the AI drafts real-world scenario questions for you to review. Students answer in writing and get rubric-based feedback.</p>' +
        '<button type="button" class="td-btn td-btn-primary" onclick="tdScenario.openCreate()"><i class="fas fa-plus"></i> Create your first assessment</button></div>';
      return;
    }
    box.innerHTML = '<div class="td-card td-card-flush"><table class="sba-table sba-table-list" id="tdSbaTableEl"><thead><tr><th>Assessment</th><th>Class</th><th>Status</th>' +
      '<th>Questions</th><th>Submissions</th><th>Needs review</th></tr></thead><tbody>' +
      state.list.map(function (a) {
        return '<tr class="sba-click" data-sba-open="' + a.id + '" tabindex="0"><td><div class="sba-list-title">' + esc(a.title) + '</div>' + (a.topic ? '<div class="sba-note">' + esc(a.topic) + '</div>' : '') + '</td>' +
          '<td>' + esc(a.class_name || '—') + '</td><td>' + statusPill(a.status) + '</td>' +
          '<td><b>' + a.questions.approved + '</b> <span class="sba-note">approved</span>' + (a.questions.draft ? ' · ' + a.questions.draft + ' <span class="sba-note">draft</span>' : '') + '</td>' +
          '<td>' + a.submissions + '</td><td>' + (a.pending_review ? badge('review', a.pending_review + ' to review') : '<span class="sba-note">—</span>') + '</td></tr>';
      }).join('') + '</tbody></table></div>';
    box.querySelectorAll('[data-sba-open]').forEach(function (tr) {
      var go = function () { open(+tr.getAttribute('data-sba-open')); };
      tr.addEventListener('click', go);
      tr.addEventListener('keydown', function (e) { if (e.key === 'Enter') go(); });
    });
  }
  function statusPill(s) {
    var map = { published: ['live', 'Live'], draft: ['draft', 'Draft'], archived: ['old', 'Archived'] };
    var m = map[s] || [s, String(s).replace(/_/g, ' ')];
    return '<span class="sba-pill sba-pill-' + esc(m[0]) + '"><span class="sba-dot"></span>' + esc(m[1]) + '</span>';
  }

  async function loadClasses() {
    try { state.classes = await lmsApi('/api/lms/classes'); } catch (e) { state.classes = []; }
    return state.classes;
  }
  function classOptions(selected) {
    return '<option value="">— choose a class —</option>' + state.classes.map(function (c) {
      return '<option value="' + c.id + '"' + (String(c.id) === String(selected) ? ' selected' : '') + '>' + esc(c.name) + '</option>';
    }).join('');
  }

  async function openCreate() {
    $('tdSbaCreate').style.display = '';
    await loadClasses();
    $('tdSbaNewClass').innerHTML = classOptions(null);
    $('tdSbaNewTitle').focus();
  }
  function closeCreate() { $('tdSbaCreate').style.display = 'none'; }
  async function create() {
    var title = $('tdSbaNewTitle').value.trim();
    var cls = $('tdSbaNewClass').value;
    var msg = $('tdSbaCreateMsg');
    if (!title) { msg.textContent = 'Enter a title.'; return; }
    $('tdSbaCreateBtn').disabled = true;
    try {
      var a = await api('/assessments', jsonOpts('POST', { title: title, class_id: cls ? +cls : null }));
      closeCreate();
      $('tdSbaNewTitle').value = '';
      msg.textContent = '';
      state.tab = 'setup';
      await open(a.id);
    } catch (e) { msg.textContent = e.message; }
    $('tdSbaCreateBtn').disabled = false;
  }

  /* ── detail ───────────────────────────────────────────────────────── */
  async function open(id, keepTab) {
    if (!keepTab) { state.tab = 'setup'; state.sub = null; state.subs = null; state.draft = null; }
    else if (state.detail && state.detail.id === id) captureDraft();
    $('tdSbaList').style.display = 'none';
    var box = $('tdSbaDetail');
    box.style.display = '';
    if (!state.detail || state.detail.id !== id) box.innerHTML = '<div class="td-empty"><div class="td-spinner"></div></div>';
    if (!state.classes.length) await loadClasses();
    try {
      state.detail = await api('/assessments/' + id);
    } catch (e) {
      box.innerHTML = '<div class="td-empty"><p class="td-error">' + esc(e.message) + '</p></div>';
      return;
    }
    if (state.tab === 'submissions') await loadSubs(true);
    render();
    schedulePoll();
  }

  /* Unsaved setup edits survive re-renders (uploads, polling). */
  function captureDraft() {
    if (state.tab !== 'setup' || !$('sbaTitle')) return;
    var checked = function (name) { var el = document.querySelector('input[name="' + name + '"]:checked'); return el ? el.value : null; };
    state.draft = {
      title: $('sbaTitle').value, class_id: $('sbaClass').value, topic: $('sbaTopic').value, question_count: $('sbaCount').value,
      difficulty: checked('sbaDiff'), max_score_per_question: $('sbaMax').value, release_mode: checked('sbaRelease'),
      objectives: $('sbaObjectives').value, instructions: $('sbaInstr').value,
      rubric: Array.prototype.map.call(document.querySelectorAll('[data-rubric]'), function (x) { return x.value; })
    };
  }
  function userIsTyping() {
    var a = document.activeElement;
    return !!(a && $('tdSbaDetail') && $('tdSbaDetail').contains(a) && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName) && a.type !== 'file');
  }

  function needsPoll() {
    var d = state.detail;
    if (!d) return false;
    if (d.generation_status === 'running') return true;
    if (d.documents.some(function (x) { return x.is_active && (x.status === 'pending' || x.status === 'processing'); })) return true;
    if (state.tab === 'submissions' && state.subs && state.subs.some(function (s) { return s.status === 'submitted' || s.status === 'evaluating'; })) return true;
    return false;
  }
  function stopPoll() { if (state.poll) { clearTimeout(state.poll); state.poll = null; } }
  function schedulePoll() {
    stopPoll();
    if (needsPoll() && window.tdCurrentView && window.tdCurrentView() === 'assessments') {
      state.poll = setTimeout(function () {
        if (state.detail && !Object.keys(state.editing).length && !userIsTyping()) open(state.detail.id, true); else schedulePoll();
      }, 3000);
    }
  }

  /* Where the teacher is in the flow. */
  function progress(d) {
    var learning = d.documents.filter(function (x) { return x.is_active && x.doc_type === 'learning'; });
    var live = d.items.filter(function (q) { return q.status !== 'rejected'; });
    return {
      classSet: !!d.class_id,
      docs: learning.some(function (x) { return x.status === 'ready'; }),
      docsStarted: learning.length > 0,
      docsFailed: learning.length > 0 && learning.every(function (x) { return x.status === 'failed'; }),
      running: d.generation_status === 'running',
      liveCount: live.length,
      approved: d.items.filter(function (q) { return q.status === 'approved'; }).length,
      drafts: d.items.filter(function (q) { return q.status === 'draft'; }).length,
      published: d.status === 'published'
    };
  }

  function render() {
    var d = state.detail;
    var box = $('tdSbaDetail');
    var p = progress(d);
    var setupDone = p.classSet && p.docs;
    var steps = [
      { tab: 'setup', n: 1, label: 'Setup', done: setupDone,
        cap: setupDone ? 'Ready' : p.docsFailed ? 'PDF failed' : p.docsStarted ? 'Processing PDF…' : 'Add learning PDF' },
      { tab: 'questions', n: 2, label: 'Questions', done: p.approved > 0,
        cap: p.running ? 'Generating…' : p.liveCount ? p.approved + ' approved · ' + p.drafts + ' draft' : 'Not generated' },
      { tab: 'questions', n: 3, label: 'Publish', done: p.published, step: 'publish',
        cap: p.published ? 'Live for class' : 'Not published' },
      { tab: 'submissions', n: 4, label: 'Submissions', done: false,
        cap: d.submissions ? plural(d.submissions, 'answer') : 'None yet' }
    ];
    var activeN = state.tab === 'setup' ? 1 : state.tab === 'questions' ? 2 : 4;
    /* On the Questions step the toolbar owns publishing, so the header stays quiet. */
    var publishBtn = p.published
      ? '<button class="td-btn td-btn-outline td-btn-sm" id="tdSbaUnpublish"><i class="fas fa-eye-slash"></i> Unpublish</button>'
      : state.tab === 'questions' ? ''
      : '<button class="td-btn td-btn-green td-btn-sm" id="tdSbaPublish"' + (p.approved ? '' : ' disabled title="Approve at least one question first"') + '><i class="fas fa-paper-plane"></i> Publish to class</button>';
    box.innerHTML =
      '<a href="#assessments" class="sba-back" onclick="tdScenario.load(); return false;"><i class="fas fa-arrow-left"></i> Scenario assessments</a>' +
      '<div class="sba-hero">' +
        '<div class="sba-hero-row"><div class="sba-hero-main">' +
          '<div class="sba-hero-kicker">Scenario assessment</div>' +
          '<h2 id="tdSbaTitle">' + esc(d.title) + '</h2>' +
          '<div class="sba-chips">' + statusPill(d.status) +
            '<span class="sba-chip"><i class="fas fa-users"></i> ' + esc(d.class_name || 'No class') + '</span>' +
            (d.topic ? '<span class="sba-chip"><i class="fas fa-tag"></i> ' + esc(d.topic) + '</span>' : '') +
            '<span class="sba-chip sba-cap"><i class="fas fa-signal"></i> ' + esc(d.difficulty) + '</span>' +
          '</div></div>' +
          '<div class="sba-hero-actions">' +
            (d.release_mode === 'manual' && !d.results_released && d.submissions ? '<button class="td-btn td-btn-outline td-btn-sm" id="tdSbaRelease"><i class="fas fa-lock-open"></i> Release results</button>' : '') +
            publishBtn +
          '</div></div>' +
        '<nav class="sba-stepper" role="tablist" aria-label="Assessment steps">' + steps.map(function (s) {
          var cls = 'sba-stp' + (s.done ? ' is-done' : '') + (s.n === activeN ? ' is-active' : '');
          return '<button type="button" role="tab" aria-selected="' + (s.n === activeN) + '" data-sba-tab="' + s.tab + '"' + (s.step ? ' data-sba-step="' + s.step + '"' : '') + ' class="' + cls + '">' +
            '<span class="sba-stp-n">' + (s.done ? '<i class="fas fa-check"></i>' : s.n) + '</span>' +
            '<span class="sba-stp-txt"><span class="sba-stp-label">' + esc(s.label) + '</span><span class="sba-stp-cap">' + esc(s.cap) + '</span></span></button>';
        }).join('') + '</nav>' +
      '</div>' +
      '<div id="tdSbaTabBody" class="sba-body"></div>';
    box.querySelectorAll('[data-sba-tab]').forEach(function (b) {
      b.addEventListener('click', async function () {
        captureDraft();
        state.tab = b.getAttribute('data-sba-tab');
        state.sub = null;
        if (state.tab === 'submissions') await loadSubs(true);
        render();
        schedulePoll();
      });
    });
    bind('tdSbaUnpublish', function () { return act('/assessments/' + d.id + '/unpublish', 'Unpublished.'); });
    bind('tdSbaRelease', function () { return act('/assessments/' + d.id + '/release-results', 'Results released to students.'); });
    if (state.tab === 'setup') renderSetup();
    else if (state.tab === 'questions') renderQuestions();
    else renderSubs();
    /* Bound last: on the Questions step the button lives in the toolbar. */
    bind('tdSbaPublish', async function () {
      try {
        await act('/assessments/' + d.id + '/publish', 'Published. Students in the class can now answer.');
      } catch (e) {
        if (/approve at least one/i.test((e && e.message) || '')) {
          state.tab = 'questions';
          render();
          toast('Approve at least one question, then publish.', 'error');
        } else {
          throw e;
        }
      }
    });
  }

  function bind(id, fn) {
    var el = $(id);
    if (!el) return;
    el.addEventListener('click', async function () {
      el.disabled = true;
      try { await fn(); } catch (e) { toast(e.message, 'error'); }
      el.disabled = false;
    });
  }
  async function act(url, okMsg, body) {
    await api(url, jsonOpts('POST', body));
    if (okMsg) toast(okMsg);
    await open(state.detail.id, true);
  }

  /* ── setup tab ────────────────────────────────────────────────────── */
  function segmented(name, options, value, label) {
    return '<div class="sba-seg" role="radiogroup" aria-label="' + esc(label) + '">' + options.map(function (o) {
      var id = name + '_' + o[0];
      return '<input type="radio" name="' + name + '" id="' + id + '" value="' + o[0] + '"' + (o[0] === value ? ' checked' : '') + '><label for="' + id + '">' + esc(o[1]) + '</label>';
    }).join('') + '</div>';
  }
  function panelHead(icon, title, sub, extra) {
    return '<div class="sba-panel-head"><span class="sba-panel-ico"><i class="fas ' + icon + '"></i></span><div><h3>' + esc(title) + '</h3>' +
      (sub ? '<p>' + sub + '</p>' : '') + '</div>' + (extra || '') + '</div>';
  }

  function renderSetup() {
    var d = state.detail;
    var body = $('tdSbaTabBody');
    var v = state.draft || {};
    var val = function (k, fallback) { return v[k] != null ? v[k] : fallback; };
    var docsBy = {};
    d.documents.forEach(function (x) { (docsBy[x.doc_type] = docsBy[x.doc_type] || []).push(x); });
    var p = progress(d);
    var classId = val('class_id', d.class_id);
    var count = val('question_count', d.question_count);
    var diff = val('difficulty', d.difficulty);
    var maxScore = val('max_score_per_question', d.max_score_per_question);
    var release = val('release_mode', d.release_mode);
    var weights = d.rubric.map(function (c, i) { return v.rubric ? Number(v.rubric[i]) : Number(c.weight); });
    var hasAdvanced = (d.learning_objectives || []).length || d.instructions;

    var main =
      '<section class="sba-panel">' + panelHead('fa-sliders', 'Basics', 'What students will be assessed on.') +
        '<div class="sba-form" id="tdSbaConfig">' +
          '<div class="sba-wide"><label for="sbaTitle">Title</label><input id="sbaTitle" maxlength="255" value="' + esc(val('title', d.title)) + '"></div>' +
          '<div><label for="sbaClass">Class</label><select id="sbaClass"' + (classId ? '' : ' class="is-missing"') + '>' + classOptions(classId) + '</select></div>' +
          '<div><label for="sbaTopic">Topic <span class="sba-opt">optional</span></label><input id="sbaTopic" maxlength="500" placeholder="e.g. Bullwhip effect" value="' + esc(val('topic', d.topic || '')) + '"></div>' +
          '<div><label for="sbaCount">Number of questions</label><div class="sba-num">' +
            '<button type="button" data-num="-1" aria-label="Fewer questions"><i class="fas fa-minus"></i></button>' +
            '<input id="sbaCount" type="number" min="1" max="20" value="' + esc(count) + '">' +
            '<button type="button" data-num="1" aria-label="More questions"><i class="fas fa-plus"></i></button></div></div>' +
          '<div><label>Difficulty</label>' + segmented('sbaDiff', DIFFS, diff, 'Difficulty') + '</div>' +
        '</div>' +
      '</section>' +

      '<section class="sba-panel">' + panelHead('fa-folder-open', 'Source documents', 'Drop a PDF on a card or click it. Uploads start immediately.') +
        '<div class="sba-docs">' + DOC_TYPES.map(function (t) {
          var list = (docsBy[t[0]] || []).filter(function (x) { return x.is_active; });
          var old = (docsBy[t[0]] || []).filter(function (x) { return !x.is_active; });
          var required = t[0] === 'learning';
          return '<div class="sba-upload' + (list.length ? ' has-doc' : '') + (required && !list.length ? ' is-required' : '') + '" data-doc-type="' + t[0] + '">' +
            '<div class="sba-upload-head"><span class="sba-upload-ico"><i class="fas ' + t[3] + '"></i></span>' +
              '<div><h4>' + esc(t[1]) + '</h4>' + (required ? '<span class="sba-req">Required</span>' : '<span class="sba-opt">Optional</span>') + '</div></div>' +
            '<p>' + esc(t[2]) + '</p>' +
            (list.length ? list.map(docRow).join('') :
              '<label class="sba-drop" for="sbaFile_' + t[0] + '"><i class="fas fa-cloud-arrow-up"></i><span><b>Click to upload</b> or drag a PDF here</span></label>') +
            '<input type="file" accept="application/pdf,.pdf" id="sbaFile_' + t[0] + '" class="sba-file-hidden" data-upload-input="' + t[0] + '" aria-label="' + esc(t[1]) + ' PDF">' +
            '<div class="sba-upload-msg" data-upload-msg="' + t[0] + '"></div>' +
            (old.length ? '<details class="sba-old"><summary>' + plural(old.length, 'earlier version') + '</summary>' + old.map(docRow).join('') + '</details>' : '') +
          '</div>';
        }).join('') + '</div>' +
        (d.sample_questions.length ? '<details class="sba-old sba-samples"><summary><i class="fas fa-list-ol"></i> ' + plural(d.sample_questions.length, 'sample question') + ' extracted — the AI copies their style only</summary>' +
          d.sample_questions.map(function (s) {
            return '<div class="sba-sample"><div class="sba-sample-meta">p. ' + esc(s.page || '?') + (s.question_type ? ' · ' + esc(s.question_type) : '') + (s.difficulty ? ' · ' + esc(s.difficulty) : '') +
              '<button class="sba-link sba-link-danger" data-sample-del="' + s.id + '">Remove</button></div><div>' + esc(s.text) + '</div></div>';
          }).join('') + '</details>' : '') +
      '</section>' +

      '<details class="sba-panel sba-advanced" id="tdSbaMore"' + (state.moreOpen ? ' open' : '') + '><summary>' +
        panelHead('fa-gear', 'Grading & advanced options', 'Marks, result release, objectives, AI instructions and rubric.' + (hasAdvanced ? '' : ' Defaults work for most classes.'),
          '<i class="fas fa-chevron-down sba-chev"></i>') + '</summary>' +
        '<div class="sba-form" style="margin-top:4px;">' +
          '<div><label for="sbaMax">Marks per question</label><input id="sbaMax" type="number" min="1" max="100" value="' + esc(maxScore) + '"></div>' +
          '<div><label>Show results to students</label>' + segmented('sbaRelease', [['immediate', 'When graded'], ['manual', 'When I release']], release, 'Result release') + '</div>' +
          '<div class="sba-wide"><label for="sbaObjectives">Learning objectives <span class="sba-opt">one per line</span></label><textarea id="sbaObjectives" placeholder="Explain the bullwhip effect and its causes">' + esc(val('objectives', (d.learning_objectives || []).join('\n'))) + '</textarea></div>' +
          '<div class="sba-wide"><label for="sbaInstr">Instructions for the AI question writer</label><textarea id="sbaInstr" placeholder="e.g. Use local business examples students will recognise">' + esc(val('instructions', d.instructions || '')) + '</textarea></div>' +
          '<div class="sba-wide"><div class="sba-rubric-head"><label style="margin:0;">Grading rubric <span class="sba-opt">v' + d.rubric_version + '</span></label><span class="sba-total" id="tdSbaRubricTotal"></span></div>' +
            '<div class="sba-rubric-bar" id="tdSbaRubricBar"></div>' +
            '<div class="sba-rubric-rows">' + d.rubric.map(function (c, i) {
              return '<div class="sba-rubric-row"><span class="sba-swatch" style="background:' + RUBRIC_COLORS[i % RUBRIC_COLORS.length] + '"></span><span class="sba-rubric-label">' + esc(c.label) + '</span>' +
                '<span class="sba-pct"><input type="number" min="0" max="100" step="1" data-rubric="' + i + '" value="' + weights[i] + '" aria-label="Weight for ' + esc(c.label) + '">%</span></div>';
            }).join('') + '</div>' +
            '<div class="sba-note">Default weights are a starting point, not an approved grading policy.</div></div>' +
        '</div></details>';

    var checks = [
      [p.classSet, 'Class selected', p.classSet ? '' : 'Choose one in Basics', false],
      [p.docs, 'Learning content', p.docs ? 'Ready' : p.docsFailed ? 'Processing failed — retry or replace' : p.docsStarted ? 'Processing…' : 'Upload a PDF', p.docsStarted && !p.docs && !p.docsFailed],
      [!!(docsBy.sample_questions || []).some(function (x) { return x.is_active && x.status === 'ready'; }), 'Sample questions', 'Optional', false, true],
      [!!(docsBy.reference_answers || []).some(function (x) { return x.is_active && x.status === 'ready'; }), 'Reference answers', 'Optional', false, true]
    ];
    var canGenerate = p.classSet && p.docs && !p.running;
    var side =
      '<aside class="sba-side"><div class="sba-side-card">' +
        '<h4>Ready to generate?</h4>' +
        '<ul class="sba-check">' + checks.map(function (c) {
          var st = c[0] ? 'ok' : c[3] ? 'wait' : c[4] ? 'opt' : 'todo';
          var ico = { ok: 'fa-circle-check', wait: 'fa-spinner fa-spin', opt: 'fa-circle', todo: 'fa-circle-exclamation' }[st];
          return '<li class="is-' + st + '"><i class="fas ' + ico + '"></i><span><b>' + esc(c[1]) + '</b>' + (c[2] && !(c[0] && c[4]) ? '<small>' + esc(c[2]) + '</small>' : '') + '</span></li>';
        }).join('') + '</ul>' +
        '<div class="sba-summary"><div><b id="tdSbaSumCount">' + esc(count) + '</b><span>questions</span></div><div><b id="tdSbaSumDiff">' + esc(diff) + '</b><span>difficulty</span></div><div><b>' + esc(maxScore) + '</b><span>marks each</span></div></div>' +
        (p.liveCount
          ? '<button class="td-btn td-btn-primary sba-block" id="tdSbaGoQuestions">Review ' + plural(p.liveCount, 'question') + ' <i class="fas fa-arrow-right"></i></button>'
          : '<button class="td-btn td-btn-primary sba-block" id="tdSbaSaveGenerate"' + (canGenerate ? '' : ' disabled') + '>' +
              (p.running ? '<i class="fas fa-spinner fa-spin"></i> Generating…' : '<i class="fas fa-wand-magic-sparkles"></i> Generate questions') + '</button>') +
        '<button class="sba-link sba-block" id="tdSbaSave"><i class="fas fa-floppy-disk"></i> Save without generating</button>' +
        '<div class="sba-save-msg" id="tdSbaSaveMsg"></div>' +
        '<p class="sba-side-foot">Questions stay as private drafts until you approve them.</p>' +
      '</div></aside>';

    body.innerHTML = '<div class="sba-setup"><div class="sba-main">' + main + '</div>' + side + '</div>';

    var more = $('tdSbaMore');
    if (more) more.addEventListener('toggle', function () { state.moreOpen = more.open; });

    function paintRubric() {
      var inputs = body.querySelectorAll('[data-rubric]');
      var tot = 0;
      var segs = '';
      inputs.forEach(function (x, i) {
        var w = Math.max(0, Number(x.value || 0));
        tot += w;
        segs += '<span style="flex:' + w + ' 1 0;background:' + RUBRIC_COLORS[i % RUBRIC_COLORS.length] + '"></span>';
      });
      $('tdSbaRubricBar').innerHTML = segs;
      var t = $('tdSbaRubricTotal');
      t.textContent = tot === 100 ? 'Total 100% ✓' : 'Total ' + tot + '% — must be 100';
      t.className = 'sba-total ' + (tot === 100 ? 'is-ok' : 'is-bad');
    }
    paintRubric();
    body.querySelectorAll('[data-rubric]').forEach(function (inp) { inp.addEventListener('input', paintRubric); });

    body.querySelectorAll('[data-num]').forEach(function (b) {
      b.addEventListener('click', function () {
        var inp = $('sbaCount');
        inp.value = Math.min(20, Math.max(1, (Number(inp.value) || 1) + Number(b.getAttribute('data-num'))));
        inp.dispatchEvent(new Event('input'));
      });
    });
    $('sbaCount').addEventListener('input', function () { $('tdSbaSumCount').textContent = $('sbaCount').value; });
    body.querySelectorAll('input[name="sbaDiff"]').forEach(function (r) { r.addEventListener('change', function () { $('tdSbaSumDiff').textContent = r.value; }); });
    $('sbaClass').addEventListener('change', function () { $('sbaClass').classList.toggle('is-missing', !$('sbaClass').value); });

    body.querySelectorAll('[data-upload-input]').forEach(function (inp) {
      inp.addEventListener('change', function () { if (inp.files && inp.files[0]) uploadOne(inp.getAttribute('data-upload-input'), inp.files[0]); });
    });
    body.querySelectorAll('.sba-upload').forEach(function (card) {
      var type = card.getAttribute('data-doc-type');
      card.addEventListener('dragover', function (e) { e.preventDefault(); card.classList.add('is-drag'); });
      card.addEventListener('dragleave', function (e) { if (!card.contains(e.relatedTarget)) card.classList.remove('is-drag'); });
      card.addEventListener('drop', function (e) {
        e.preventDefault();
        card.classList.remove('is-drag');
        var f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
        if (f) uploadOne(type, f);
      });
    });

    bind('tdSbaSave', function () { return saveSettings(); });
    bind('tdSbaGoQuestions', async function () {
      if (!(await saveSettings(true))) return;
      state.tab = 'questions';
      render();
    });
    bind('tdSbaSaveGenerate', async function () {
      if (!(await saveSettings(true))) return;
      await api('/assessments/' + d.id + '/generate', jsonOpts('POST', {}));
      toast('Generating questions… this can take a minute.');
      state.tab = 'questions';
      await open(d.id, true);
    });
    body.querySelectorAll('[data-doc-del]').forEach(function (b) {
      b.addEventListener('click', async function () {
        if (!confirm('Remove this document? It stays in history for answers already graded.')) return;
        captureDraft();
        try { await api('/documents/' + b.getAttribute('data-doc-del'), { method: 'DELETE' }); toast('Document removed.'); await open(state.detail.id, true); } catch (e) { toast(e.message, 'error'); }
      });
    });
    body.querySelectorAll('[data-doc-reprocess]').forEach(function (b) {
      b.addEventListener('click', async function () {
        captureDraft();
        try { await api('/documents/' + b.getAttribute('data-doc-reprocess') + '/reprocess', jsonOpts('POST')); await open(state.detail.id, true); } catch (e) { toast(e.message, 'error'); }
      });
    });
    body.querySelectorAll('[data-doc-replace]').forEach(function (b) {
      b.addEventListener('click', function () {
        var input = document.createElement('input');
        input.type = 'file';
        input.accept = 'application/pdf,.pdf';
        input.onchange = async function () {
          if (!input.files[0]) return;
          var fd = new FormData();
          fd.append('file', input.files[0]);
          captureDraft();
          try { await api('/documents/' + b.getAttribute('data-doc-replace') + '/replace', { method: 'POST', body: fd }); toast('New version uploaded. Processing…'); await open(state.detail.id, true); } catch (e) { toast(e.message, 'error'); }
        };
        input.click();
      });
    });
    body.querySelectorAll('[data-sample-del]').forEach(function (b) {
      b.addEventListener('click', async function () {
        captureDraft();
        try { await api('/samples/' + b.getAttribute('data-sample-del'), { method: 'DELETE' }); await open(state.detail.id, true); } catch (e) { toast(e.message, 'error'); }
      });
    });
  }

  function docRow(x) {
    var busy = x.status === 'pending' || x.status === 'processing';
    var st = x.is_active ? badge(x.status, busy ? 'processing' : null) : badge('old', 'replaced');
    var meta = ['v' + x.version];
    if (x.page_count) meta.push(x.page_count + ' pp');
    meta.push(ago(x.created_at) || fmt(x.created_at));
    var detail = ['Version ' + x.version];
    if (x.page_count) detail.push(plural(x.page_count, 'page'));
    if (x.chunk_count) detail.push(plural(x.chunk_count, 'section'));
    if (x.status === 'ready') detail.push(x.embedded ? 'semantic search' : 'keyword search');
    detail.push('uploaded ' + fmt(x.created_at));
    return '<div class="sba-file' + (x.status === 'failed' ? ' is-failed' : '') + '" data-doc-id="' + x.id + '" title="' + esc(detail.join(' · ')) + '">' +
      '<div class="sba-file-row"><i class="fas fa-file-pdf sba-file-ico"></i><div class="sba-file-main"><div class="sba-file-name">' + esc(x.filename) + '</div>' +
      '<div class="sba-file-meta">' + esc(meta.join(' · ')) + ' ' + st + '</div></div></div>' +
      (busy && x.is_active ? '<div class="sba-indet"><span></span></div>' : '') +
      (x.error_message ? '<div class="sba-err">' + esc(x.error_message) + '</div>' : '') +
      ((x.warnings || []).length ? '<div class="sba-warn">' + x.warnings.map(esc).join('<br>') + '</div>' : '') +
      (x.is_active ? '<div class="sba-file-actions"><button class="sba-link" data-doc-replace="' + x.id + '"><i class="fas fa-arrow-right-arrow-left"></i> Replace</button>' +
        (x.status === 'failed' ? '<button class="sba-link" data-doc-reprocess="' + x.id + '"><i class="fas fa-rotate"></i> Retry</button>' : '') +
        '<button class="sba-link sba-link-danger" data-doc-del="' + x.id + '"><i class="fas fa-trash-can"></i> Remove</button></div>' : '') +
      '</div>';
  }

  /* Uploads as soon as a PDF is picked or dropped: no separate "upload" click. */
  async function uploadOne(type, file) {
    var msg = document.querySelector('[data-upload-msg="' + type + '"]');
    var card = document.querySelector('.sba-upload[data-doc-type="' + type + '"]');
    if (!/\.pdf$/i.test(file.name) && file.type !== 'application/pdf') {
      toast('Please choose a PDF file.', 'error');
      return;
    }
    captureDraft();
    if (card) card.classList.add('is-uploading');
    if (msg) { msg.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Uploading ' + esc(file.name) + '…'; msg.className = 'sba-upload-msg'; }
    var fd = new FormData();
    fd.append('doc_type', type);
    fd.append('file', file);
    try {
      await api('/assessments/' + state.detail.id + '/documents', { method: 'POST', body: fd });
      toast('Uploaded. Processing…');
      await open(state.detail.id, true);
    } catch (e) {
      if (card) card.classList.remove('is-uploading');
      if (msg) { msg.textContent = e.message || 'Upload failed.'; msg.className = 'sba-upload-msg td-error'; }
      toast(e.message || 'Upload failed.', 'error');
    }
  }

  /* silent: used before generate/continue; returns true on success and does not re-render. */
  async function saveSettings(silent) {
    var d = state.detail;
    var checked = function (name, fallback) { var el = document.querySelector('input[name="' + name + '"]:checked'); return el ? el.value : fallback; };
    var rubric = d.rubric.map(function (c, i) { return { key: c.key, label: c.label, weight: Number(document.querySelector('[data-rubric="' + i + '"]').value) }; });
    var payload = {
      title: $('sbaTitle').value, class_id: $('sbaClass').value ? +$('sbaClass').value : null, topic: $('sbaTopic').value,
      question_count: +$('sbaCount').value, difficulty: checked('sbaDiff', d.difficulty), max_score_per_question: +$('sbaMax').value,
      release_mode: checked('sbaRelease', d.release_mode), learning_objectives: $('sbaObjectives').value, instructions: $('sbaInstr').value, rubric: rubric
    };
    var msg = $('tdSbaSaveMsg');
    try {
      state.detail = await api('/assessments/' + d.id, jsonOpts('PUT', payload));
      state.draft = null;
      if (!silent) { toast('Settings saved.'); render(); }
      return true;
    } catch (e) {
      if (msg) { msg.textContent = e.message; msg.className = 'sba-save-msg td-error'; }
      if (/rubric|weight|marks|score|release|objective|instruction/i.test(e.message || '') && $('tdSbaMore')) { $('tdSbaMore').open = true; state.moreOpen = true; }
      toast(e.message, 'error');
      return false;
    }
  }

  /* ── questions tab ────────────────────────────────────────────────── */
  function renderQuestions() {
    var d = state.detail;
    var body = $('tdSbaTabBody');
    var p = progress(d);
    var ready = p.docs;
    var running = p.running;
    var drafts = d.items.filter(function (q) { return q.status === 'draft'; });
    var approved = d.items.filter(function (q) { return q.status === 'approved'; });
    var rejected = d.items.length - drafts.length - approved.length;
    var published = p.published;
    var canFinish = drafts.length || (approved.length && !published);
    var pct = p.liveCount ? Math.round(100 * approved.length / p.liveCount) : 0;

    var toolbar =
      '<div class="sba-qbar">' +
        '<div class="sba-qstats">' +
          '<div class="sba-qstat"><b>' + approved.length + '</b><span>Approved</span></div>' +
          '<div class="sba-qstat"><b>' + drafts.length + '</b><span>Drafts</span></div>' +
          (rejected ? '<div class="sba-qstat is-muted"><b>' + rejected + '</b><span>Rejected</span></div>' : '') +
          '<div class="sba-qprog"><div class="sba-qprog-track"><span style="width:' + pct + '%"></span></div><small>' +
            (published ? 'Live — students see approved questions' : p.liveCount ? pct + '% reviewed' : 'Nothing to review yet') + '</small></div>' +
        '</div>' +
        '<div class="sba-qactions">' +
          '<button class="td-btn td-btn-outline td-btn-sm" id="tdSbaGenerate"' + (ready && !running ? '' : ' disabled' + (ready ? '' : ' title="Upload a learning-content PDF in Setup first"')) + '>' +
            (running ? '<i class="fas fa-spinner fa-spin"></i> Generating…' : '<i class="fas fa-wand-magic-sparkles"></i> ' + (d.items.length ? 'Generate more' : 'Generate ' + d.question_count)) + '</button>' +
          (drafts.length && !running ? '<button class="td-btn td-btn-outline td-btn-sm" id="tdSbaApproveAll"><i class="fas fa-check"></i> Approve all</button>' : '') +
          (canFinish && !running
            ? (drafts.length
                ? '<button class="td-btn td-btn-green td-btn-sm" id="tdSbaApprovePublish"><i class="fas fa-paper-plane"></i> ' + (published ? 'Approve ' + drafts.length + ' & go live' : 'Approve all & publish') + '</button>'
                : '<button class="td-btn td-btn-green td-btn-sm" id="tdSbaPublish"><i class="fas fa-paper-plane"></i> Publish ' + plural(approved.length, 'question') + '</button>')
            : '') +
        '</div>' +
      '</div>';

    var content;
    if (!d.items.length && running) {
      content = '<div class="sba-gen-banner"><i class="fas fa-wand-magic-sparkles"></i><div><b>Writing ' + plural(d.question_count, 'scenario question') + ' from your PDF…</b><span>Usually under a minute. You can leave this page.</span></div></div>' +
        Array.apply(null, Array(Math.min(3, d.question_count || 3))).map(function () { return '<div class="sba-skel"><span></span><span></span><span></span></div>'; }).join('');
    } else if (!d.items.length) {
      content = '<div class="sba-empty sba-empty-sm"><div class="sba-empty-ico"><i class="fas fa-wand-magic-sparkles"></i></div><h3>No questions yet</h3>' +
        '<p>' + (ready ? 'Generate ' + plural(d.question_count, 'scenario question') + ' from your learning content. You review every one before students see it.' : 'Upload a learning-content PDF in Setup, then come back here.') + '</p>' +
        (ready ? '' : '<button type="button" class="td-btn td-btn-outline" data-sba-goto="setup"><i class="fas fa-arrow-left"></i> Go to Setup</button>') + '</div>';
    } else {
      content = (running ? '<div class="sba-gen-banner"><i class="fas fa-spinner fa-spin"></i><div><b>Generating more questions…</b><span>They will appear below as drafts.</span></div></div>' : '') +
        d.items.map(questionCard).join('');
    }

    body.innerHTML = toolbar +
      (d.generation_error ? '<div class="' + (d.generation_status === 'failed' ? 'sba-err' : 'sba-warn') + '">' + esc(d.generation_error) + '</div>' : '') +
      '<div id="tdSbaQs" class="sba-qlist">' + content + '</div>';

    body.querySelectorAll('[data-sba-goto]').forEach(function (b) { b.addEventListener('click', function () { state.tab = b.getAttribute('data-sba-goto'); render(); }); });
    bind('tdSbaGenerate', async function () {
      await api('/assessments/' + d.id + '/generate', jsonOpts('POST', {}));
      toast('Generating questions… this can take a minute.');
      await open(d.id, true);
    });
    async function approveDrafts() {
      var ok = 0;
      for (var i = 0; i < drafts.length; i++) {
        try {
          await api('/questions/' + drafts[i].id, jsonOpts('PUT', { status: 'approved' }));
          ok += 1;
        } catch (e) {
          toast((drafts[i].question_text || 'Question').slice(0, 40) + '…: ' + e.message, 'error');
        }
      }
      return ok;
    }
    bind('tdSbaApproveAll', async function () {
      var ok = await approveDrafts();
      toast(ok ? plural(ok, 'question') + ' approved.' : 'No questions approved.');
      await open(d.id, true);
    });
    bind('tdSbaApprovePublish', async function () {
      var ok = await approveDrafts();
      if (!ok && !approved.length) { toast('No questions approved.', 'error'); await open(d.id, true); return; }
      if (published) { toast(plural(ok, 'question') + ' approved and visible to students.'); await open(d.id, true); return; }
      await act('/assessments/' + d.id + '/publish', 'Published. Students in the class can now answer.');
    });
    body.querySelectorAll('[data-q-act]').forEach(function (b) {
      b.addEventListener('click', function () { questionAction(+b.getAttribute('data-q'), b.getAttribute('data-q-act'), b); });
    });
  }

  function questionCard(q, i) {
    var meta = q.generation_meta || {};
    var issues = (meta.validation && meta.validation.issues) || [];
    if (state.editing[q.id]) {
      return '<article class="sba-qc is-editing" data-q-card="' + q.id + '"><header class="sba-qc-head"><span class="sba-qc-num">Q' + (i + 1) + '</span><b>Editing</b></header>' +
        '<label class="sba-qc-label" for="sbaEdS' + q.id + '">Scenario</label><textarea id="sbaEdS' + q.id + '">' + esc(q.scenario) + '</textarea>' +
        '<label class="sba-qc-label" for="sbaEdQ' + q.id + '">Question</label><textarea id="sbaEdQ' + q.id + '" style="min-height:60px;">' + esc(q.question_text) + '</textarea>' +
        '<label class="sba-qc-label" for="sbaEdC' + q.id + '">Grading points <span class="sba-opt">teacher-only, one per line</span></label><textarea id="sbaEdC' + q.id + '" style="min-height:60px;">' + esc((q.evaluation_criteria || []).join('\n')) + '</textarea>' +
        '<footer class="sba-qc-foot"><button class="td-btn td-btn-primary td-btn-sm" data-q="' + q.id + '" data-q-act="save">Save changes</button>' +
        '<button class="td-btn td-btn-outline td-btn-sm" data-q="' + q.id + '" data-q-act="cancel">Cancel</button></footer></article>';
    }
    var locked = q.has_submissions;
    var srcs = (q.source_refs || []).map(function (r) { return esc(pages(r) + (r.heading ? ' (' + r.heading + ')' : '')); }).join('; ');
    var crit = q.evaluation_criteria || [];
    return '<article class="sba-qc is-' + esc(q.status) + '" data-q-card="' + q.id + '" data-q-status="' + q.status + '">' +
      '<header class="sba-qc-head"><span class="sba-qc-num">Q' + (i + 1) + '</span>' + badge(q.status) + badge('old', q.difficulty) +
        (q.edited_by_teacher ? badge('old', 'edited') : '') + (locked ? badge('old', 'answered') : '') +
        '<span class="sba-qc-tools">' +
          (!locked ? '<button class="sba-icon-btn" data-q="' + q.id + '" data-q-act="edit" title="Edit" aria-label="Edit question ' + (i + 1) + '"><i class="fas fa-pen"></i></button>' : '') +
          (!locked ? '<button class="sba-icon-btn" data-q="' + q.id + '" data-q-act="regenerate" title="Regenerate" aria-label="Regenerate question ' + (i + 1) + '"><i class="fas fa-rotate"></i></button>' : '') +
        '</span></header>' +
      '<div class="sba-qc-label">Scenario</div><div class="sba-q-scenario">' + esc(q.scenario) + '</div>' +
      '<div class="sba-qc-label">Question</div><div class="sba-q-text">' + esc(q.question_text) + '</div>' +
      ((q.concepts || []).length ? '<div class="sba-tags">' + q.concepts.map(function (c) { return '<span class="sba-tag">' + esc(c) + '</span>'; }).join('') + '</div>' : '') +
      (issues.length ? '<div class="sba-warn"><i class="fas fa-triangle-exclamation"></i> Quality check: ' + issues.map(esc).join('; ') + '</div>' : '') +
      '<details class="sba-qc-more"><summary>Grading points' + (crit.length ? ' (' + crit.length + ')' : '') + ' & sources <span class="sba-opt">teacher-only</span></summary>' +
        '<ul class="sba-list">' + crit.map(function (c) { return '<li>' + esc(c) + '</li>'; }).join('') + '</ul>' +
        '<div class="sba-q-meta"><b>Sources:</b> ' + (srcs || '—') + '</div></details>' +
      '<footer class="sba-qc-foot">' +
        (q.status !== 'approved'
          ? '<button class="td-btn td-btn-green td-btn-sm" data-q="' + q.id + '" data-q-act="approve"><i class="fas fa-check"></i> Approve</button>'
          : '<span class="sba-approved"><i class="fas fa-circle-check"></i> Approved for students</span>') +
        (q.status === 'approved' && !locked ? '<button class="sba-link" data-q="' + q.id + '" data-q-act="draft">Move back to draft</button>' : '') +
        (q.status !== 'rejected' && !locked ? '<button class="sba-link sba-link-danger" data-q="' + q.id + '" data-q-act="reject">Reject</button>' : '') +
      '</footer></article>';
  }

  async function questionAction(id, action, btn) {
    btn.disabled = true;
    try {
      if (action === 'edit') { state.editing[id] = true; renderQuestions(); return; }
      if (action === 'cancel') { delete state.editing[id]; renderQuestions(); return; }
      if (action === 'save') {
        await api('/questions/' + id, jsonOpts('PUT', { scenario: $('sbaEdS' + id).value, question_text: $('sbaEdQ' + id).value, evaluation_criteria: $('sbaEdC' + id).value }));
        delete state.editing[id];
        toast('Question saved.');
      } else if (action === 'regenerate') {
        btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i>';
        var card = document.querySelector('[data-q-card="' + id + '"]');
        if (card) card.classList.add('is-busy');
        await api('/questions/' + id + '/regenerate', jsonOpts('POST'));
        toast('Question regenerated.');
      } else {
        var status = { approve: 'approved', reject: 'rejected', draft: 'draft' }[action];
        await api('/questions/' + id, jsonOpts('PUT', { status: status }));
      }
      await open(state.detail.id, true);
    } catch (e) { toast(e.message, 'error'); btn.disabled = false; }
  }

  /* ── submissions tab ──────────────────────────────────────────────── */
  async function loadSubs(silent) {
    try { state.subs = await api('/assessments/' + state.detail.id + '/submissions'); } catch (e) { state.subs = []; if (!silent) toast(e.message, 'error'); }
    if (state.sub) { try { state.sub = await api('/submissions/' + state.sub.id); } catch (e) { state.sub = null; } }
  }

  function renderSubs() {
    var body = $('tdSbaTabBody');
    var subs = state.subs || [];
    var table = subs.length ? '<div class="sba-panel sba-panel-flush"><table class="sba-table" id="tdSbaSubsTable"><thead><tr><th>Student</th><th>Q</th><th>Status</th><th>AI score</th><th>Final</th><th>Submitted</th></tr></thead><tbody>' +
      subs.map(function (s) {
        var final = s.teacher_score != null ? s.teacher_score : s.ai_score;
        return '<tr class="sba-click' + (state.sub && state.sub.id === s.id ? ' is-selected' : '') + '" data-sub="' + s.id + '" tabindex="0"><td><b>' + esc(s.student_name) + '</b></td><td>' + esc(s.question_no || '?') + '</td><td>' + badge(s.status) +
          (s.review_required ? ' ' + badge('review', 'needs review') : (s.reviewed ? ' ' + badge('ready', 'reviewed') : '')) + '</td>' +
          '<td>' + (s.ai_score != null ? s.ai_score + ' / ' + s.max_score : '—') + '</td><td>' + (final != null ? '<b>' + final + '</b>' : '—') + '</td><td>' + esc(ago(s.submitted_at) || fmt(s.submitted_at)) + '</td></tr>';
      }).join('') + '</tbody></table></div>'
      : '<div class="sba-empty sba-empty-sm"><div class="sba-empty-ico"><i class="fas fa-inbox"></i></div><h3>No submissions yet</h3><p>' +
        (state.detail.status === 'published' ? 'Students in ' + esc(state.detail.class_name || 'the class') + ' can answer now. Their work will appear here.' : 'Publish the assessment so students can start answering.') + '</p></div>';
    body.innerHTML = '<div class="sba-row"><div>' + table + '</div><div id="tdSbaSubDetail">' +
      (state.sub ? subDetail(state.sub) : (subs.length ? '<div class="sba-empty sba-empty-sm"><div class="sba-empty-ico"><i class="fas fa-hand-pointer"></i></div><p>Select a submission to review the AI grading.</p></div>' : '')) + '</div></div>';
    body.querySelectorAll('[data-sub]').forEach(function (tr) {
      var go = async function () {
        try { state.sub = await api('/submissions/' + tr.getAttribute('data-sub')); } catch (e) { toast(e.message, 'error'); return; }
        renderSubs();
      };
      tr.addEventListener('click', go);
      tr.addEventListener('keydown', function (e) { if (e.key === 'Enter') go(); });
    });
    bind('tdSbaSaveReview', saveReview);
    bind('tdSbaRetry', async function () {
      await api('/submissions/' + state.sub.id + '/retry', jsonOpts('POST'));
      toast('Re-evaluating…');
      await loadSubs(true);
      renderSubs();
      schedulePoll();
    });
  }

  function subDetail(s) {
    var ev = (s.evaluations || [])[0];
    var html = '<div class="sba-panel" id="tdSbaSubCard"><h3 style="margin-top:0;">' + esc(s.student_name) + '</h3>' +
      '<div class="sba-q-scenario">' + esc(s.question.scenario) + '</div><div class="sba-q-text">' + esc(s.question.question_text) + '</div>' +
      '<h4>Student answer</h4><div class="sba-excerpt" style="max-height:220px;" id="tdSbaAnswer">' + esc(s.answer_text || '(empty)') + '</div>';
    if (s.status === 'failed') html += '<div class="sba-err">Evaluation failed: ' + esc(s.error || 'unknown error') + '</div>';
    if (s.status === 'submitted' || s.status === 'evaluating') html += '<p class="sba-note"><i class="fas fa-spinner fa-spin"></i> AI evaluation in progress…</p>';
    if (ev) {
      var r = ev.result || {};
      html += '<h4>AI evaluation <span class="sba-note">(' + esc(ev.model_name || '') + ', prompt ' + esc(ev.prompt_version || '') + ', rubric v' + esc((ev.rubric_snapshot || {}).version) + ')</span></h4>' +
        '<div class="sba-score" id="tdSbaAiScore">' + ev.total_score + ' / ' + ev.max_score + '</div>' +
        (ev.review_reasons && ev.review_reasons.length ? '<div class="' + (ev.review_required ? 'sba-warn' : 'sba-note') + '">' + ev.review_reasons.map(esc).join('<br>') + '</div>' : '') +
        ev.criteria.map(function (c) {
          return '<div class="sba-crit"><span>' + esc(c.label) + ' (' + c.weight + '%) · level ' + c.level + '/4</span><b>' + c.score + ' / ' + c.max + '</b>' +
            '<div class="sba-bar"><span style="width:' + (c.max ? Math.round(100 * c.score / c.max) : 0) + '%"></span></div><small>' + esc(c.justification || '') + '</small></div>';
        }).join('') +
        list('Correct concepts', r.correct_concepts) + list('Missing concepts', r.missing_concepts) + list('Incorrect claims', r.incorrect_claims) +
        (r.reasoning_feedback ? '<h4>Feedback to student</h4><p>' + esc(r.reasoning_feedback) + '</p>' : '') +
        list('Suggested improvements', r.suggested_improvements) +
        '<h4>Supporting evidence</h4>' + ((r.supporting_references || []).length ? r.supporting_references.map(function (x) {
          return '<div class="sba-q-meta"><b>' + (x.doc_type === 'reference_answers' ? 'Reference answer' : 'Learning content') + '</b> v' + esc(x.doc_version) + ', ' + esc(pages(x)) +
            (x.heading ? ' — ' + esc(x.heading) : '') + (x.excerpt ? '<div class="sba-excerpt">' + esc(x.excerpt) + '</div>' : '') + '</div>';
        }).join('') : '<p class="sba-note">None cited.</p>') +
        '<h4>Teacher review</h4><div class="sba-form"><div><label for="tdSbaOverride">Final score (blank = keep AI score)</label><input id="tdSbaOverride" type="number" min="0" max="' + ev.max_score + '" step="0.5" value="' + (ev.teacher_score != null ? ev.teacher_score : '') + '"></div>' +
        '<div class="sba-wide"><label for="tdSbaTFeedback">Feedback to the student</label><textarea id="tdSbaTFeedback">' + esc(ev.teacher_feedback || '') + '</textarea></div></div>' +
        '<div class="sba-actions"><button class="td-btn td-btn-primary td-btn-sm" id="tdSbaSaveReview">' + (ev.reviewed_at ? 'Update review' : 'Save review') + '</button>' +
        (ev.reviewed_at ? '<span class="sba-note">Reviewed ' + esc(fmt(ev.reviewed_at)) + '</span>' : '') + '</div>' +
        (s.evaluations.length > 1 ? '<p class="sba-note">' + (s.evaluations.length - 1) + ' earlier evaluation(s) kept in history.</p>' : '');
    }
    if (s.status === 'failed' || s.status === 'evaluated') html += '<div class="sba-actions"><button class="td-btn td-btn-outline td-btn-sm" id="tdSbaRetry"><i class="fas fa-rotate"></i> Re-run AI evaluation</button></div>';
    return html + '</div>';
  }
  function list(title, items) {
    if (!items || !items.length) return '';
    return '<h4>' + esc(title) + '</h4><ul class="sba-list">' + items.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul>';
  }
  async function saveReview() {
    var v = $('tdSbaOverride').value;
    await api('/submissions/' + state.sub.id + '/review', jsonOpts('POST', { teacher_score: v === '' ? null : Number(v), teacher_feedback: $('tdSbaTFeedback').value }));
    toast('Review saved. The student can now see the result.');
    await loadSubs(true);
    renderSubs();
  }

  window.tdScenario = { load: load, open: open, openCreate: openCreate, closeCreate: closeCreate, create: create };
})();
