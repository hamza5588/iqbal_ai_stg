/* Teacher → Quiz Analysis: whole-class performance summary of one quiz assignment.
   Used by Quizzes → Performance (mountForQuiz) and Class Analytics → Quiz Results (mount).
   GET /api/lms/quizzes/:qid/class-assignments          → classes this quiz was assigned to
   GET /api/lms/classes/:cid/assignments/:aid/analysis  → overview, subtopics, questions, class picture
   Read-only; all state lives here, keyed by host element id. */
(function () {
  var U = window.tdUtil;
  var cache = {};    // 'cid:aid' -> {loading} | {data} | {error}
  var hosts = {};    // host id -> {classId, aid, tab, openQ:{}}
  var pickers = {};  // host id -> {quizId, list, selected}
  var seq = 0;

  function hostId(el) {
    if (!el.id) el.id = 'tdQaHost' + (++seq);
    return el.id;
  }

  function typeset(el) {
    if (window.typesetMathIn) window.typesetMathIn(el).catch(function () { /* plain text fallback */ });
  }

  /* ── Single assignment ── */
  function mount(el, classId, aid) {
    if (!el || !classId || !aid) return;
    var id = hostId(el);
    var prev = hosts[id];
    if (!prev || String(prev.classId) !== String(classId) || prev.aid !== aid) {
      hosts[id] = { classId: classId, aid: aid, tab: (prev && prev.tab) || 'summary', openQ: {}, openS: {} };
    }
    paint(id);
    load(id);
  }

  function load(id) {
    var h = hosts[id];
    var key = h.classId + ':' + h.aid;
    if (cache[key]) return;
    cache[key] = { loading: true };
    lmsApi('/api/lms/classes/' + h.classId + '/assignments/' + h.aid + '/analysis').then(function (data) {
      cache[key] = { data: data };
    }).catch(function (err) {
      cache[key] = { error: (err && err.message) || 'Could not load quiz analysis.' };
    }).then(function () {
      Object.keys(hosts).forEach(function (hid) {
        var x = hosts[hid];
        if (x.classId + ':' + x.aid === key) paint(hid);
      });
    });
  }

  function paint(id) {
    var el = document.getElementById(id);
    var h = hosts[id];
    if (!el || !h) return;
    el.innerHTML = html(id, h);
    typeset(el);
  }

  function retry(id) {
    var h = hosts[id];
    if (!h) return;
    delete cache[h.classId + ':' + h.aid];
    paint(id);
    load(id);
  }

  function setTab(id, tab) {
    if (!hosts[id]) return;
    hosts[id].tab = tab;
    paint(id);
  }

  function toggleQuestion(id, qid) {
    var h = hosts[id];
    if (!h) return;
    h.openQ[qid] = !h.openQ[qid];
    paint(id);
  }

  function toggleStudent(id, sid) {
    var h = hosts[id];
    if (!h) return;
    h.openS = h.openS || {};
    h.openS[sid] = !h.openS[sid];
    paint(id);
  }

  function fmtDuration(sec) {
    if (sec == null) return '—';
    var m = Math.floor(sec / 60), s = sec % 60;
    return m ? m + 'm ' + (s < 10 ? '0' : '') + s + 's' : s + 's';
  }

  var BAND = {
    strong: '<span class="td-qa-band td-qa-strong">Strong</span>',
    developing: '<span class="td-qa-band td-qa-dev">Developing</span>',
    weak: '<span class="td-qa-band td-qa-weak">Weak</span>',
    low_evidence: '<span class="td-qa-band td-qa-low" title="Too few responses to judge">Low evidence</span>'
  };

  function splitBar(c, i, s) {
    var t = (c || 0) + (i || 0) + (s || 0);
    if (!t) return '<span class="td-qa-split td-qa-split-empty"></span>';
    var w = function (n) { return (100 * n / t).toFixed(1) + '%'; };
    return '<span class="td-qa-split" title="' + c + ' correct · ' + i + ' incorrect · ' + s + ' skipped">' +
      '<span class="td-qa-c" style="width:' + w(c) + '"></span><span class="td-qa-i" style="width:' + w(i) + '"></span>' +
      '<span class="td-qa-s" style="width:' + w(s) + '"></span></span>';
  }

  function countPct(n, p) {
    return '<b>' + n + '</b> <span class="td-desc">(' + (p == null ? '—' : p + '%') + ')</span>';
  }

  function html(id, h) {
    var entry = cache[h.classId + ':' + h.aid];
    var title = '<h4 class="td-qa-title"><i class="fas fa-chart-pie"></i> Quiz Analysis</h4>';
    if (!entry || entry.loading) return title + '<div class="td-empty" style="padding:18px;"><div class="td-spinner"></div></div>';
    if (entry.error) {
      return title + '<p class="td-error">' + U.esc(entry.error) +
        ' <button type="button" class="td-btn td-btn-outline-blue td-btn-sm" onclick="tdQuizAnalysis.retry(\'' + id + '\')">Retry</button></p>';
    }
    var d = entry.data || {};
    var o = d.overview || {};
    if (!o.submitted_count) {
      return title + '<p class="td-desc">No submissions yet (' + (o.enrolled_students || 0) +
        ' students enrolled). The analysis appears once students submit this quiz.</p>';
    }
    var tabs = [['summary', 'Overview'], ['subtopics', 'Subtopics'], ['questions', 'Questions'], ['students', 'Students'], ['picture', 'Strong &amp; Weak Areas']];
    var bar = '<div class="td-qa-tabs" role="tablist">' + tabs.map(function (t) {
      return '<button type="button" role="tab" aria-selected="' + (h.tab === t[0]) + '" class="td-qa-tab' + (h.tab === t[0] ? ' active' : '') +
        '" data-qa-tab="' + t[0] + '" onclick="tdQuizAnalysis.setTab(\'' + id + '\',\'' + t[0] + '\')">' + t[1] + '</button>';
    }).join('') + '</div>';
    var body;
    if (h.tab === 'subtopics') body = subtopicsHtml(d);
    else if (h.tab === 'questions') body = questionsHtml(d, id, h);
    else if (h.tab === 'students') body = studentsHtml(d, id, h);
    else if (h.tab === 'picture') body = pictureHtml(d);
    else body = summaryHtml(d);
    return title + bar + '<div class="td-qa-body" data-qa-body="' + h.tab + '">' + body + '</div>';
  }

  /* 1. Overall performance and statistics */
  function summaryHtml(d) {
    var o = d.overview;
    var p = function (v) { return v == null ? '—' : v + '%'; };
    var stat = function (label, value, sub) {
      return '<div class="td-qa-stat"><span class="td-desc">' + label + '</span><b>' + value + '</b>' +
        (sub ? '<small class="td-desc">' + sub + '</small>' : '') + '</div>';
    };
    var maxBucket = Math.max.apply(null, (o.score_distribution || []).map(function (b) { return b.count; }).concat([1]));
    var dist = (o.score_distribution || []).map(function (b) {
      return '<div class="td-qa-dist-row"><span>' + U.esc(b.label) + '</span><span class="td-progress-track"><span class="td-progress-fill" style="width:' +
        (100 * b.count / maxBucket) + '%;"></span></span><b>' + b.count + '</b></div>';
    }).join('');
    return '<div class="td-qa-stats" data-qa-stats>' +
      stat('Submitted', o.submitted_count + ' / ' + o.enrolled_students, p(o.completion_percent) + ' completion') +
      stat('Class average', p(o.average_percent), 'Median ' + p(o.median_percent)) +
      stat('Highest / Lowest', p(o.highest_percent) + ' / ' + p(o.lowest_percent)) +
      stat('Questions', o.question_count) +
      stat('Avg. time taken', fmtDuration(o.average_duration_seconds)) +
      '</div><div class="td-qa-grid">' +
      '<div class="td-detail-card"><h4>All responses</h4><p class="td-desc">' + o.total_responses + ' answers across the class.</p>' +
      splitBar(o.correct, o.incorrect, o.skipped) +
      '<div class="td-qa-legend"><span><i class="td-qa-dot td-qa-c"></i>Correct ' + countPct(o.correct, o.percent_correct) + '</span>' +
      '<span><i class="td-qa-dot td-qa-i"></i>Incorrect ' + countPct(o.incorrect, o.percent_incorrect) + '</span>' +
      '<span><i class="td-qa-dot td-qa-s"></i>Skipped ' + countPct(o.skipped, o.percent_skipped) + '</span></div></div>' +
      '<div class="td-detail-card"><h4>Score distribution</h4><p class="td-desc">Students per score range.</p>' + dist + '</div>' +
      '</div>';
  }

  /* 2. Subtopic-wise correct / incorrect (counts and percentages) */
  function subtopicsHtml(d) {
    var rows = d.subtopics || [];
    if (!rows.length) return '<p class="td-desc">No questions to group.</p>';
    return '<div class="td-table-wrap"><table class="td-data td-qa-table"><thead><tr><th>Subtopic</th><th>Questions</th><th>Correct</th>' +
      '<th>Incorrect</th><th>Skipped</th><th style="min-width:140px;">Split</th><th>Status</th></tr></thead><tbody>' +
      rows.map(function (s) {
        return '<tr data-qa-subtopic="' + U.esc(s.subtopic_name) + '"><td><b>' + U.esc(s.subtopic_name) + '</b>' +
          (s.domain_name ? '<div class="td-desc">' + U.esc(s.domain_name) + '</div>' : '') +
          (!s.mapped && s.subtopic_name !== 'Not mapped' ? '<div class="td-desc" title="Topic printed on the paper; not yet matched to a curriculum subtopic">(printed topic)</div>' : '') + '</td>' +
          '<td>' + s.question_count + ' <span class="td-desc">Q' + s.question_numbers.join(', Q') + '</span></td>' +
          '<td>' + countPct(s.correct, s.percent_correct) + '</td><td>' + countPct(s.incorrect, s.percent_incorrect) + '</td>' +
          '<td>' + countPct(s.skipped, s.percent_skipped) + '</td><td>' + splitBar(s.correct, s.incorrect, s.skipped) + '</td>' +
          '<td>' + BAND[s.band] + '</td></tr>';
      }).join('') + '</tbody></table></div>';
  }

  /* 3. Question-wise performance */
  function questionsHtml(d, id, h) {
    var rows = d.questions || [];
    if (!rows.length) return '<p class="td-desc">This quiz has no questions.</p>';
    return '<p class="td-desc">Click a question to see how many students picked each option.</p>' +
      '<div class="td-table-wrap"><table class="td-data td-qa-table"><thead><tr><th>#</th><th>Question</th><th>Subtopic</th><th>Correct</th>' +
      '<th>Incorrect</th><th>Skipped</th><th>Most chosen wrong</th><th>Avg. time</th><th>Status</th></tr></thead><tbody>' +
      rows.map(function (q) {
        var open = !!h.openQ[q.question_id];
        var text = String(q.question_text || '');
        var head = '<tr class="td-clickable' + (open ? ' td-expanded' : '') + '" data-qa-q="' + q.number + '" onclick="tdQuizAnalysis.toggleQuestion(\'' + id + '\',' + q.question_id + ')">' +
          '<td><b>Q' + q.number + '</b></td><td class="td-qa-qtext">' + U.esc(open || text.length <= 110 ? text : text.slice(0, 107) + '…') + '</td>' +
          '<td>' + U.esc(q.area.subtopic_name) + '</td>' +
          '<td>' + countPct(q.correct, q.percent_correct) + '</td><td>' + countPct(q.incorrect, q.percent_incorrect) + '</td>' +
          '<td>' + countPct(q.skipped, q.percent_skipped) + '</td>' +
          '<td>' + (q.most_common_wrong_option ? '<b>' + U.esc(q.most_common_wrong_option) + '</b> <span class="td-desc">(' + q.most_common_wrong_count + ')</span>' : '—') + '</td>' +
          '<td>' + fmtDuration(q.avg_time_seconds) + '</td><td>' + BAND[q.band] + '</td></tr>';
        if (!open) return head;
        var answered = q.correct + q.incorrect;
        var opts = (q.options || []).map(function (op, i) {
          var right = i === q.correct_option_index;
          var w = answered ? (100 * op.picked / answered) : 0;
          return '<div class="td-qa-opt' + (right ? ' td-qa-opt-right' : '') + '"><span class="td-qa-opt-label">' + U.esc(op.label) + '</span>' +
            '<span class="td-qa-opt-text">' + U.esc(op.text) + (right ? ' <i class="fas fa-check" title="Correct answer"></i>' : '') + '</span>' +
            '<span class="td-progress-track"><span class="td-progress-fill' + (right ? ' green' : ' red') + '" style="width:' + w.toFixed(1) + '%;"></span></span>' +
            '<b>' + op.picked + '</b></div>';
        }).join('');
        var meta = [q.difficulty ? 'Difficulty: ' + U.esc(q.difficulty) : '', q.cognitive_level ? 'Cognitive level: ' + U.esc(q.cognitive_level) : '']
          .filter(Boolean).join(' · ');
        return head + '<tr class="td-qa-qdetail"><td></td><td colspan="8">' + (meta ? '<p class="td-desc">' + meta + '</p>' : '') +
          (opts || '<p class="td-desc">No options recorded.</p>') + '</td></tr>';
      }).join('') + '</tbody></table></div>';
  }

  /* Per student: score, time, own subtopic results; click for question-by-question answers */
  var RESULT = {
    correct: '<span class="td-qa-res td-qa-res-c"><i class="fas fa-check"></i> Correct</span>',
    incorrect: '<span class="td-qa-res td-qa-res-i"><i class="fas fa-xmark"></i> Incorrect</span>',
    skipped: '<span class="td-qa-res td-qa-res-s"><i class="fas fa-minus"></i> Skipped</span>'
  };

  function studentsHtml(d, id, h) {
    var rows = d.students || [];
    var openS = h.openS || {};
    var pct = function (v) { return v == null ? '—' : v + '%'; };
    var table = '<p class="td-desc">Lowest score first. Click a student to see each answer they gave.</p>' +
      '<div class="td-table-wrap"><table class="td-data td-qa-table"><thead><tr><th>Student</th><th>Score</th><th>Correct</th>' +
      '<th>Time taken</th><th>Subtopics (weakest first)</th></tr></thead><tbody>' +
      rows.map(function (s) {
        var open = !!openS[s.student_id];
        var chips = (s.subtopics || []).map(function (m) {
          return '<span class="td-qa-schip td-qa-schip-' + m.band + '" title="' + U.esc(m.subtopic_name) + ': ' + m.correct + ' correct, ' +
            m.incorrect + ' incorrect, ' + m.skipped + ' skipped">' + U.esc(m.subtopic_name) + ' <b>' + m.correct + '/' + m.responses + '</b></span>';
        }).join('');
        var low = s.score_percent != null && s.score_percent < ((d.thresholds || {}).weak_percent || 50);
        var head = '<tr class="td-clickable' + (open ? ' td-expanded' : '') + '" data-qa-student="' + s.student_id + '" onclick="tdQuizAnalysis.toggleStudent(\'' + id + '\',' + s.student_id + ')">' +
          '<td><i class="fas fa-chevron-' + (open ? 'down' : 'right') + ' td-desc"></i> <b>' + U.esc(s.username) + '</b></td>' +
          '<td><b' + (low ? ' class="td-qa-low-score"' : '') + '>' + pct(s.score_percent) + '</b></td>' +
          '<td>' + s.correct + ' / ' + s.total + '</td><td>' + fmtDuration(s.duration_seconds) + '</td>' +
          '<td><div class="td-qa-schips">' + (chips || '—') + '</div></td></tr>';
        if (!open) return head;
        var subs = (s.subtopics || []).map(function (m) {
          return '<div class="td-qa-area-row"><div class="td-qa-area-head"><b>' + U.esc(m.subtopic_name) + '</b>' +
            '<b class="td-qa-area-pct">' + pct(m.percent_correct) + '</b> ' + BAND[m.band] + '</div>' + splitBar(m.correct, m.incorrect, m.skipped) +
            '<div class="td-desc">' + m.correct + ' correct · ' + m.incorrect + ' incorrect · ' + m.skipped + ' skipped</div></div>';
        }).join('');
        var ans = (s.answers || []).map(function (a) {
          return '<tr><td><b>Q' + a.number + '</b></td><td>' + U.esc(a.subtopic_name) + '</td>' +
            '<td>' + (a.selected_label ? '<b>' + U.esc(a.selected_label) + '</b>' : '—') + '</td>' +
            '<td>' + (a.correct_label ? U.esc(a.correct_label) : '—') + '</td>' +
            '<td>' + (RESULT[a.result] || '') + '</td><td>' + fmtDuration(a.time_spent_seconds) + '</td></tr>';
        }).join('');
        return head + '<tr class="td-qa-qdetail" data-qa-student-detail="' + s.student_id + '"><td colspan="5"><div class="td-qa-grid">' +
          '<div class="td-detail-card"><h4>By subtopic</h4>' + (subs || '<p class="td-desc">No answers.</p>') + '</div>' +
          '<div class="td-detail-card"><h4>Question by question</h4><div class="td-table-wrap"><table class="td-data td-qa-table td-qa-ans">' +
          '<thead><tr><th>#</th><th>Subtopic</th><th>Chose</th><th>Answer</th><th>Result</th><th>Time</th></tr></thead><tbody>' + ans +
          '</tbody></table></div></div></div></td></tr>';
      }).join('') + '</tbody></table></div>';
    var waiting = d.not_submitted || [];
    if (waiting.length) {
      table += '<div class="td-detail-card" style="margin-top:12px;"><h4>Not submitted yet <span class="td-desc">(' + waiting.length + ')</span></h4>' +
        '<div class="td-qa-chips">' + waiting.map(function (w) {
          return '<span class="td-qa-chip td-qa-chip-muted">' + U.esc(w.username) + ' <span class="td-desc">' +
            (w.status === 'in_progress' ? 'in progress' : 'not started') + '</span></span>';
        }).join('') + '</div></div>';
    }
    return table;
  }

  /* 4. Strong and weak areas across the class */
  function pictureHtml(d) {
    var c = d.class_picture || {};
    var th = d.thresholds || {};
    var area = function (list, tone, emptyMsg) {
      if (!list.length) return '<p class="td-desc">' + emptyMsg + '</p>';
      return list.map(function (s) {
        return '<div class="td-qa-area-row td-qa-area-' + tone + '"><div class="td-qa-area-head"><b>' + U.esc(s.subtopic_name) + '</b>' +
          (s.domain_name ? ' <span class="td-desc">' + U.esc(s.domain_name) + '</span>' : '') +
          '<b class="td-qa-area-pct">' + (s.percent_correct == null ? '—' : s.percent_correct + '%') + '</b></div>' +
          '<span class="td-progress-track"><span class="td-progress-fill' + (tone === 'weak' ? ' red' : ' green') + '" style="width:' + (s.percent_correct || 0) + '%;"></span></span>' +
          '<div class="td-desc">' + s.correct + ' correct · ' + s.incorrect + ' incorrect · ' + s.skipped + ' skipped · Q' + s.question_numbers.join(', Q') + '</div></div>';
      }).join('');
    };
    var qList = function (list, emptyMsg) {
      if (!list.length) return '<p class="td-desc">' + emptyMsg + '</p>';
      return '<ul class="td-qa-list">' + list.map(function (q) {
        return '<li><b>Q' + q.number + '</b> · ' + U.esc(q.subtopic_name) + ' — ' + (q.percent_correct == null ? '—' : q.percent_correct + '% correct') +
          (q.most_common_wrong_option ? ' <span class="td-desc">(most picked wrong option ' + U.esc(q.most_common_wrong_option) + ')</span>' : '') + '</li>';
      }).join('') + '</ul>';
    };
    var support = c.students_needing_support || [];
    return '<p class="td-desc">Strong = at least ' + th.strong_percent + '% of responses correct; weak = below ' + th.weak_percent +
      '%. Areas with fewer than ' + th.min_responses + ' responses are not judged.</p>' +
      '<div class="td-qa-grid">' +
      '<div class="td-detail-card td-qa-card-strong" data-qa-strong><h4><i class="fas fa-circle-check"></i> Strong areas</h4>' +
        area(c.strong_areas || [], 'strong', 'No subtopic reached the strong level yet.') + '</div>' +
      '<div class="td-detail-card td-qa-card-weak" data-qa-weak><h4><i class="fas fa-triangle-exclamation"></i> Weak areas</h4>' +
        area(c.weak_areas || [], 'weak', 'No weak subtopics in this quiz.') + '</div>' +
      '<div class="td-detail-card"><h4>Hardest questions</h4>' + qList(c.hardest_questions || [], 'No question fell below the weak level.') + '</div>' +
      '<div class="td-detail-card"><h4>Best-answered questions</h4>' + qList(c.easiest_questions || [], 'No question reached the strong level yet.') + '</div>' +
      '<div class="td-detail-card" style="grid-column:1/-1;"><h4>Students needing support <span class="td-desc">(scored below ' + th.weak_percent + '%)</span></h4>' +
      (support.length ? '<div class="td-qa-chips">' + support.map(function (s) {
        return '<span class="td-qa-chip">' + U.esc(s.username) + ' <b>' + (s.score_percent == null ? '—' : s.score_percent + '%') + '</b></span>';
      }).join('') + '</div>' : '<p class="td-desc">Every student who submitted scored ' + th.weak_percent + '% or more.</p>') +
      '</div></div>';
  }

  /* ── Quizzes → Performance: pick which class assignment to analyse ── */
  function mountForQuiz(el, quizId) {
    if (!el) return;
    var id = hostId(el);
    if (!pickers[id] || pickers[id].quizId !== quizId) pickers[id] = { quizId: quizId, list: null, selected: null };
    var p = pickers[id];
    if (p.list) { paintPicker(id); return; }
    el.innerHTML = '<div class="td-empty" style="padding:18px;"><div class="td-spinner"></div></div>';
    lmsApi('/api/lms/quizzes/' + quizId + '/class-assignments').then(function (list) {
      p.list = list || [];
      if (p.list.length && p.selected == null) p.selected = 0;
      paintPicker(id);
    }).catch(function (err) {
      var box = document.getElementById(id);
      if (box) box.innerHTML = '<p class="td-error">' + U.esc((err && err.message) || 'Could not load classes for this quiz.') + '</p>';
    });
  }

  function paintPicker(id) {
    var el = document.getElementById(id);
    var p = pickers[id];
    if (!el || !p) return;
    if (!p.list.length) {
      el.innerHTML = '<div class="td-empty" style="padding:18px;"><p>This quiz has not been assigned to any of your classes yet. ' +
        'Use <b>Assign</b> to share it with a class; results appear here once students submit.</p></div>';
      return;
    }
    var sel = p.list[p.selected] || p.list[0];
    var opts = p.list.map(function (a, i) {
      return '<option value="' + i + '"' + (i === p.selected ? ' selected' : '') + '>' + U.esc(a.class_name) +
        (a.title ? ' — ' + U.esc(a.title) : '') + ' (' + a.submitted_count + '/' + a.enrolled_students + ' submitted)</option>';
    }).join('');
    el.innerHTML = '<div class="td-qa-picker"><label class="td-desc" for="' + id + '-sel">Class</label>' +
      '<select id="' + id + '-sel" class="td-select" data-qa-class-select onchange="tdQuizAnalysis.pick(\'' + id + '\', this.value)"' +
      (p.list.length === 1 ? ' disabled' : '') + '>' + opts + '</select></div>' +
      '<div class="td-qa" id="' + id + '-ana"></div>';
    mount(document.getElementById(id + '-ana'), sel.class_id, sel.assignment_id);
  }

  function pick(id, idx) {
    if (!pickers[id]) return;
    pickers[id].selected = Number(idx) || 0;
    paintPicker(id);
  }

  // Drop cached numbers (e.g. after new submissions) so the next mount refetches.
  function invalidate() { cache = {}; Object.keys(pickers).forEach(function (k) { pickers[k].list = null; }); }

  window.tdQuizAnalysis = {
    mount: mount, mountForQuiz: mountForQuiz, pick: pick, setTab: setTab, toggleQuestion: toggleQuestion, toggleStudent: toggleStudent,
    retry: retry, invalidate: invalidate
  };
})();
