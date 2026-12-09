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

  /* ── Students tab ─────────────────────────────────────────────────────────
     One card per submitted student: tier (needs support / on track / excelling),
     score, a mastery strip (one segment per subtopic, same order for every student
     so the list reads like a heatmap) and their focus areas. Opening a card shows
     subtopic mastery bars and an answer sheet; a tile opens that question with the
     student's choice against the right answer. State: h.sFilter, h.sSort, h.sQuery,
     h.openS {sid: true}, h.selQ {sid: qid}. */
  var TIER = {
    support: { label: 'Needs support', icon: 'fa-triangle-exclamation' },
    ontrack: { label: 'On track', icon: 'fa-arrow-trend-up' },
    excel: { label: 'Excelling', icon: 'fa-star' }
  };

  function tierOf(s, th) {
    var p = s.score_percent;
    if (p == null) return 'ontrack';
    if (p < (th.weak_percent || 50)) return 'support';
    if (p >= (th.strong_percent || 75)) return 'excel';
    return 'ontrack';
  }

  function initials(name) {
    var parts = String(name || '?').replace(/^QA\s+/i, '').trim().split(/\s+/);
    return ((parts[0] || '?')[0] + (parts.length > 1 ? parts[parts.length - 1][0] : '')).toUpperCase();
  }

  function studentList(d, h) {
    var th = d.thresholds || {};
    var q = (h.sQuery || '').trim().toLowerCase();
    var rows = (d.students || []).filter(function (s) {
      if (h.sFilter && h.sFilter !== 'all' && tierOf(s, th) !== h.sFilter) return false;
      return !q || String(s.username || '').toLowerCase().indexOf(q) >= 0;
    });
    var score = function (s) { return s.score_percent == null ? -1 : s.score_percent; };
    var sorters = {
      low: function (a, b) { return score(a) - score(b); },
      high: function (a, b) { return score(b) - score(a); },
      name: function (a, b) { return String(a.username).localeCompare(String(b.username)); },
      time: function (a, b) { return (b.duration_seconds || 0) - (a.duration_seconds || 0); }
    };
    return rows.sort(sorters[h.sSort] || sorters.low);
  }

  function studentsHtml(d, id, h) {
    var th = d.thresholds || {};
    var all = d.students || [];
    var counts = { all: all.length, support: 0, ontrack: 0, excel: 0 };
    all.forEach(function (s) { counts[tierOf(s, th)] += 1; });
    var f = h.sFilter || 'all';
    var pill = function (key, label, icon) {
      return '<button type="button" class="td-qs-pill td-qs-pill-' + key + (f === key ? ' active' : '') + '" aria-pressed="' + (f === key) + '"' +
        ' onclick="tdQuizAnalysis.studentFilter(\'' + id + '\',\'' + key + '\')">' + (icon ? '<i class="fas ' + icon + '"></i>' : '') +
        '<span>' + label + '</span><b>' + counts[key] + '</b></button>';
    };
    var sort = h.sSort || 'low';
    var sortOpt = function (v, label) { return '<option value="' + v + '"' + (sort === v ? ' selected' : '') + '>' + label + '</option>'; };
    var order = (d.subtopics || []).map(function (s) { return s.subtopic_name; });
    var legend = order.length ? '<details class="td-qs-legend"><summary>Mastery strip: ' + order.length + ' subtopics, weakest for the class first</summary><ol>' +
      order.map(function (n) { return '<li>' + U.esc(n) + '</li>'; }).join('') + '</ol></details>' : '';

    return '<div class="td-qs" data-qa-students>' +
      '<div class="td-qs-toolbar">' +
        '<div class="td-qs-pills" role="group" aria-label="Filter students">' +
          pill('all', 'All') + pill('support', TIER.support.label, TIER.support.icon) +
          pill('ontrack', TIER.ontrack.label, TIER.ontrack.icon) + pill('excel', TIER.excel.label, TIER.excel.icon) +
        '</div>' +
        '<div class="td-qs-tools">' +
          '<label class="td-qs-search"><i class="fas fa-magnifying-glass" aria-hidden="true"></i>' +
          '<input type="search" placeholder="Search student" aria-label="Search student" value="' + U.esc(h.sQuery || '') + '"' +
          ' oninput="tdQuizAnalysis.studentSearch(\'' + id + '\', this.value)"></label>' +
          '<select class="td-select td-qs-sort" aria-label="Sort students" onchange="tdQuizAnalysis.studentSort(\'' + id + '\', this.value)">' +
          sortOpt('low', 'Lowest score first') + sortOpt('high', 'Highest score first') + sortOpt('name', 'Name A–Z') + sortOpt('time', 'Longest time first') +
          '</select>' +
        '</div>' +
      '</div>' + legend +
      '<div class="td-qs-list" data-qs-list="' + id + '">' + studentCards(d, id, h) + '</div>' +
      notSubmittedHtml(d) +
      '</div>';
  }

  function studentCards(d, id, h) {
    var rows = studentList(d, h);
    if (!rows.length) {
      return '<div class="td-qs-empty"><i class="fas fa-user-slash"></i><p>No students match this filter.</p></div>';
    }
    var th = d.thresholds || {};
    var order = (d.subtopics || []).map(function (s) { return s.subtopic_name; });
    var openS = h.openS || {};
    return rows.map(function (s) {
      var tier = tierOf(s, th);
      var open = !!openS[s.student_id];
      var mine = {};
      (s.subtopics || []).forEach(function (m) { mine[m.subtopic_name] = m; });
      var strip = order.map(function (name) {
        var m = mine[name];
        var band = m ? m.band : 'none';
        var tip = name + (m ? ': ' + m.correct + '/' + m.responses + ' correct' : ': not answered');
        return '<span class="td-qs-seg td-qs-seg-' + band + '" title="' + U.esc(tip) + '"></span>';
      }).join('');
      var weak = (s.subtopics || []).filter(function (m) { return m.band === 'weak'; }).map(function (m) { return m.subtopic_name; });
      var focus = weak.length
        ? '<span class="td-qs-focus-label">Focus:</span> ' + U.esc(weak.slice(0, 2).join(', ')) + (weak.length > 2 ? ' <span class="td-qs-more">+' + (weak.length - 2) + ' more</span>' : '')
        : '<span class="td-qs-focus-ok"><i class="fas fa-circle-check"></i> No weak subtopic</span>';
      var pct = s.score_percent == null ? 0 : s.score_percent;
      var card = '<div class="td-qs-card td-qs-' + tier + (open ? ' open' : '') + '" data-qa-student="' + s.student_id + '">' +
        '<button type="button" class="td-qs-row" aria-expanded="' + open + '" onclick="tdQuizAnalysis.toggleStudent(\'' + id + '\',' + s.student_id + ')">' +
          '<span class="td-qs-avatar" aria-hidden="true">' + U.esc(initials(s.username)) + '</span>' +
          '<span class="td-qs-who"><b>' + U.esc(s.username) + '</b>' +
            '<small><span class="td-qs-tier"><i class="fas ' + TIER[tier].icon + '"></i> ' + TIER[tier].label + '</span>' +
            ' · ' + s.correct + '/' + s.total + ' correct · <i class="far fa-clock"></i> ' + fmtDuration(s.duration_seconds) + '</small></span>' +
          '<span class="td-qs-score"><b>' + (s.score_percent == null ? '—' : s.score_percent + '%') + '</b>' +
            '<span class="td-qs-bar"><span style="width:' + Math.max(0, Math.min(100, pct)) + '%"></span></span></span>' +
          '<span class="td-qs-mastery"><span class="td-qs-strip" aria-label="Subtopic mastery">' + strip + '</span>' +
            '<small class="td-qs-focus">' + focus + '</small></span>' +
          '<i class="fas fa-chevron-down td-qs-chev" aria-hidden="true"></i>' +
        '</button>';
      if (open) card += studentDetail(d, id, h, s);
      return card + '</div>';
    }).join('');
  }

  function studentDetail(d, id, h, s) {
    var qById = {};
    (d.questions || []).forEach(function (q) { qById[q.question_id] = q; });
    var subs = (s.subtopics || []).slice().sort(function (a, b) { return (a.percent_correct || 0) - (b.percent_correct || 0); });
    var bars = subs.map(function (m) {
      var p = m.percent_correct || 0;
      return '<div class="td-qs-mrow"><div class="td-qs-mhead"><span>' + U.esc(m.subtopic_name) + '</span>' +
        '<b>' + m.correct + '/' + m.responses + '</b></div>' +
        '<span class="td-qs-mbar td-qs-mbar-' + m.band + '"><span style="width:' + p + '%"></span></span>' +
        (m.skipped ? '<small class="td-desc">' + m.skipped + ' skipped</small>' : '') + '</div>';
    }).join('');
    var answers = s.answers || [];
    var selQ = (h.selQ || {})[s.student_id];
    if (selQ == null) {
      var firstWrong = answers.find(function (a) { return a.result !== 'correct'; });
      selQ = (firstWrong || answers[0] || {}).question_id;
    }
    var tally = { correct: 0, incorrect: 0, skipped: 0 };
    answers.forEach(function (a) { tally[a.result] = (tally[a.result] || 0) + 1; });
    var tiles = answers.map(function (a) {
      var icon = a.result === 'correct' ? 'fa-check' : a.result === 'incorrect' ? 'fa-xmark' : 'fa-minus';
      var label = 'Question ' + a.number + ', ' + a.result + (a.selected_label ? ', chose ' + a.selected_label : '') + ', answer ' + (a.correct_label || '?');
      return '<button type="button" class="td-qs-tile td-qs-tile-' + a.result + (a.question_id === selQ ? ' active' : '') + '" aria-label="' + U.esc(label) + '"' +
        ' aria-pressed="' + (a.question_id === selQ) + '" onclick="tdQuizAnalysis.studentQuestion(\'' + id + '\',' + s.student_id + ',' + a.question_id + ')">' +
        '<span>Q' + a.number + '</span><i class="fas ' + icon + '"></i>' +
        (a.result === 'incorrect' && a.selected_label ? '<small>' + U.esc(a.selected_label) + '→' + U.esc(a.correct_label || '?') + '</small>' : '') +
        '</button>';
    }).join('');
    var sel = answers.find(function (a) { return a.question_id === selQ; });
    var qd = sel ? qById[sel.question_id] : null;
    var focusPanel = '';
    if (sel && qd) {
      var opts = (qd.options || []).map(function (op, i) {
        var right = i === qd.correct_option_index;
        var picked = sel.selected_label != null && op.label === sel.selected_label;
        var cls = right ? ' right' : picked ? ' wrong' : '';
        var tag = right ? '<em>Correct answer</em>' : picked ? '<em>Student\'s choice</em>' : '';
        if (right && picked) tag = '<em>Student\'s choice · Correct</em>';
        return '<li class="td-qs-opt' + cls + '"><span class="td-qs-optl">' + U.esc(op.label) + '</span><span class="td-qs-optt">' + U.esc(op.text) + '</span>' + tag + '</li>';
      }).join('');
      var verdict = sel.result === 'correct' ? '<span class="td-qs-verdict ok"><i class="fas fa-check"></i> Answered correctly</span>'
        : sel.result === 'incorrect' ? '<span class="td-qs-verdict bad"><i class="fas fa-xmark"></i> Chose ' + U.esc(sel.selected_label || '?') + ', answer is ' + U.esc(sel.correct_label || '?') + '</span>'
        : '<span class="td-qs-verdict skip"><i class="fas fa-minus"></i> Skipped · answer is ' + U.esc(sel.correct_label || '?') + '</span>';
      focusPanel = '<div class="td-qs-qview" aria-live="polite"><div class="td-qs-qmeta"><b>Q' + sel.number + '</b>' +
        '<span class="td-qs-qsub">' + U.esc(sel.subtopic_name) + '</span>' + verdict +
        '<span class="td-desc"><i class="far fa-clock"></i> ' + fmtDuration(sel.time_spent_seconds) + '</span></div>' +
        '<p class="td-qs-qtext">' + U.esc(qd.question_text || '') + '</p><ul class="td-qs-opts">' + opts + '</ul></div>';
    }
    var weak = subs.filter(function (m) { return m.band === 'weak'; });
    var strong = subs.filter(function (m) { return m.band === 'strong'; });
    var callout = '<div class="td-qs-callouts">' +
      (weak.length ? '<div class="td-qs-callout bad"><i class="fas fa-bullseye"></i><div><b>Needs help with</b><span>' +
        U.esc(weak.map(function (m) { return m.subtopic_name; }).join(', ')) + '</span></div></div>' : '') +
      (strong.length ? '<div class="td-qs-callout ok"><i class="fas fa-medal"></i><div><b>Strong in</b><span>' +
        U.esc(strong.map(function (m) { return m.subtopic_name; }).join(', ')) + '</span></div></div>' : '') +
      '</div>';
    return '<div class="td-qs-detail" data-qa-student-detail="' + s.student_id + '">' + callout +
      '<div class="td-qs-cols">' +
        '<section class="td-qs-panel"><h5>Subtopic mastery</h5>' + (bars || '<p class="td-desc">No answers.</p>') + '</section>' +
        '<section class="td-qs-panel"><h5>Answer sheet <span class="td-qs-tally"><span class="c">' + tally.correct + ' correct</span>' +
          '<span class="i">' + tally.incorrect + ' wrong</span><span class="s">' + tally.skipped + ' skipped</span></span></h5>' +
          '<div class="td-qs-tiles">' + tiles + '</div>' + focusPanel + '</section>' +
      '</div></div>';
  }

  function notSubmittedHtml(d) {
    var waiting = d.not_submitted || [];
    if (!waiting.length) return '';
    return '<div class="td-qs-waiting"><h5><i class="far fa-hourglass-half"></i> Not submitted yet <span>' + waiting.length + '</span></h5>' +
      '<div class="td-qs-wlist">' + waiting.map(function (w) {
        var prog = w.status === 'in_progress';
        return '<span class="td-qs-wchip' + (prog ? ' prog' : '') + '"><span class="td-qs-avatar sm" aria-hidden="true">' + U.esc(initials(w.username)) + '</span>' +
          U.esc(w.username) + '<em>' + (prog ? 'In progress' : 'Not started') + '</em></span>';
      }).join('') + '</div></div>';
  }

  function studentFilter(id, key) { var h = hosts[id]; if (!h) return; h.sFilter = key; paint(id); }
  function studentSort(id, key) { var h = hosts[id]; if (!h) return; h.sSort = key; paint(id); }
  function studentSearch(id, value) {
    var h = hosts[id];
    if (!h) return;
    h.sQuery = value;
    var entry = cache[h.classId + ':' + h.aid];
    var list = document.querySelector('[data-qs-list="' + id + '"]');
    if (list && entry && entry.data) list.innerHTML = studentCards(entry.data, id, h);  // keep the input's focus
  }
  function studentQuestion(id, sid, qid) {
    var h = hosts[id];
    if (!h) return;
    h.selQ = h.selQ || {};
    h.selQ[sid] = qid;
    paint(id);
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
    studentFilter: studentFilter, studentSort: studentSort, studentSearch: studentSearch, studentQuestion: studentQuestion,
    retry: retry, invalidate: invalidate
  };
})();
