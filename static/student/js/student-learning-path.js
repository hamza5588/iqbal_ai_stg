/* 03 My Learning Path. Topic rows = the student's assessed topics (dashboard `mastery`; Weak ones are the
   dashboard `weak_topics`). Start Learning Path opens Learning Chat (lms-deficiency-chat.js). Guided Practice
   is no longer embedded here - it is the independent AI Guided Practice tab (student-ai-guided-practice.js).
   Path steps keep the old overview's actions. */
(function () {
  var state = { open: {} };
  var STATUS_LABEL = {
    mastered: 'Mastered',
    improving: 'Still learning',
    needs_practice: 'Still learning',
    weak: 'Still learning'
  };

  // Live Domain -> weak Subtopic breakdown (learning_path.weak_areas), keyed by Domain id.
  function weakAreasByDomain() {
    var d = window.sdDashboard || {};
    var out = {};
    (((d.learning_path || {}).weak_areas) || []).forEach(function (w) { out[w.domain_topic_id] = w; });
    return out;
  }

  function subtopicListHtml(area) {
    if (!area || !area.subtopics || !area.subtopics.length) {
      return area && area.scope_level === 'domain'
        ? '<p class="sd-note" style="margin:8px 0 0;">Practised at topic level (this paper did not list subtopics).</p>'
        : '';
    }
    // Per-row Practice / Learning Chat buttons are intentionally omitted — the
    // Domain row already has Start Learning Chat once.
    return '<div class="sd-subtopics" style="margin-top:10px;"><div class="sd-label" style="margin-bottom:4px;">Weak subtopics</div>' +
      area.subtopics.map(function (s) {
        var pct = s.score_percent != null ? Math.round(s.score_percent) + '%' : '—';
        return '<div class="sd-meta-line" style="align-items:center;gap:8px;flex-wrap:wrap;padding:4px 0;">' +
          '<b>' + escapeHtml(s.subtopic_name) + '</b><span>' + pct + '</span></div>';
      }).join('') + '</div>';
  }

  function topicRows() {
    var d = window.sdDashboard || {};
    var weakIds = {};
    (d.weak_topics || []).forEach(function (t) { weakIds[t.topic_id] = true; });
    // A Domain whose own score is full can still have a weak Subtopic.
    var areas = weakAreasByDomain();
    Object.keys(areas).forEach(function (id) {
      if ((areas[id].subtopics || []).length) weakIds[id] = true;
    });
    var rows = (d.mastery || []).map(function (m) {
      return Object.assign({}, m, { isWeak: !!weakIds[m.topic_id] });
    });
    // No live mastery yet: weak topics still get a row.
    if (!rows.length) rows = (d.weak_topics || []).map(function (t) { return Object.assign({}, t, { isWeak: true }); });
    rows.sort(function (a, b) {
      if (a.isWeak !== b.isWeak) return a.isWeak ? -1 : 1;
      return (a.score_percent || 0) - (b.score_percent || 0);
    });
    return rows;
  }

  function topicRowHtml(t) {
    var name = t.topic_name || ('Topic #' + t.topic_id);
    var pct = t.score_percent != null ? Math.round(t.score_percent) : null;
    var open = !!state.open[t.topic_id];
    var meta = '<div><span class="sd-label">Subject</span><b>Math</b></div>' +
      '<div><span class="sd-label">Mastery</span><b>' + escapeHtml(STATUS_LABEL[t.mastery_status] || t.mastery_status || '—') + '</b></div>' +
      '<div><span class="sd-label">Score</span><b>' + (pct != null ? pct + '%' : '—') + '</b></div>' +
      (t.last_assessed_at ? '<div><span class="sd-label">Last assessed</span><b><i class="far fa-calendar"></i> ' + escapeHtml(window.sdFmtDate(t.last_assessed_at)) + '</b></div>' : '');
    var side;
    var area = weakAreasByDomain()[t.topic_id];
    if (t.isWeak) {
      side = '<span class="sd-pill green">Available</span>' +
        '<button type="button" class="sd-btn sd-btn-primary sd-btn-sm" data-testid="topic-chat-btn" onclick="openDeficiencyChat(false, \'practice\', ' + (Number(t.topic_id) || 0) + ')">Start Learning Chat <i class="fas fa-chevron-right"></i></button>';
    } else {
      side = '<span class="sd-pill grey">Completed</span>' +
        '<button type="button" class="sd-btn sd-btn-outline blue sd-btn-sm" aria-expanded="' + open + '" onclick="sdTogglePathResult(' + Number(t.topic_id) + ')">' +
        '<i class="fas fa-chart-bar"></i> View Results <i class="fas fa-chevron-' + (open ? 'up' : 'down') + '"></i></button>';
    }
    var result = '';
    if (open) {
      var n = t.sample_size || null;
      result = '<div class="sd-result"><div class="sd-result-banner soft"><span class="sd-title">Learning Path Result</span>' +
        '<button type="button" class="sd-close-x" aria-label="Close result" onclick="sdTogglePathResult(' + Number(t.topic_id) + ')"><i class="fas fa-times"></i></button></div>' +
        '<div class="sd-result-body">' +
        '<div class="sd-score-big"><b class="' + window.sdPctClass(pct) + '">' + (pct != null ? pct + '%' : '—') + '</b>' +
        '<span>' + (n ? 'Based on ' + n + ' question' + (n === 1 ? '' : 's') : 'Topic score') + '</span>' +
        '<span class="sd-progress-track"><span class="sd-progress-fill' + (pct >= 70 ? ' green' : '') + '" style="width:' + Math.max(0, Math.min(100, pct || 0)) + '%;"></span></span>' +
        (t.last_assessed_at ? '<div class="sd-note"><i class="far fa-calendar"></i> Last assessed<br><b style="color:var(--sd-ink);">' + escapeHtml(window.sdFmtDateTime(t.last_assessed_at)) + '</b></div>' : '') +
        '</div>' +
        '<div><div class="sd-block-title">Topic-wise performance</div><table class="sd-mini"><thead><tr><th>Topic</th><th>Questions</th><th>%</th></tr></thead><tbody>' +
        '<tr><td>' + escapeHtml(name) + '</td><td>' + (n || '—') + '</td><td>' + (pct != null ? pct + '%' : '—') + '</td></tr></tbody></table>' +
        '<p class="sd-note">Your live mastery score for this topic across Learning Chat and quizzes.</p></div>' +
        '<div><div class="sd-block-title" style="color:var(--sd-green);">Status</div>' +
        '<div class="sd-improve-grid"><div class="sd-improve-box strong"><b>' + (pct != null ? pct + '%' : '—') + '</b><small>' +
        escapeHtml(STATUS_LABEL[t.mastery_status] || 'Cleared') + '</small><div class="sd-frac">Not a weak area any more</div></div></div>' +
        '</div></div></div>';
    }
    var bar = t.isWeak ? 'purple' : 'grey';
    return '<div class="sd-list-row" data-topic-row="' + (t.isWeak ? 'weak' : 'done') + '"><div class="sd-num-bar ' + bar + '"><i class="fas fa-book-open"></i></div>' +
      '<div class="sd-row-body"><div class="sd-row-top"><div class="sd-title-chip"><div class="sd-avatar-sm purple"><i class="fas fa-book-open"></i></div>' +
      '<div><h3>' + escapeHtml(name) + ' Learning Path</h3><div class="sd-meta-line">' + meta + '</div>' +
      (t.isWeak ? subtopicListHtml(area) : '') + '</div></div>' +
      '<div class="sd-side-actions">' + side + '</div></div>' + result + '</div></div>';
  }

  window.sdRenderPathTopics = function () {
    var box = document.getElementById('sdPathTopics');
    if (!box) return;
    var d = window.sdDashboard;
    if (!d) { box.innerHTML = '<div class="sd-spinner"></div>'; return; }
    var rows = topicRows();
    if (!rows.length) {
      box.innerHTML = '<div class="sd-empty"><b>No topics assessed yet</b>Take a quiz from My Classes. Your learning path is built from your quiz results.<br>' +
        '<button type="button" class="sd-btn sd-btn-primary" style="margin-top:12px;" onclick="sdShowView(\'classes\')">Go to My Classes</button></div>';
      return;
    }
    var q = ((document.getElementById('sdPathSearch') || {}).value || '').trim().toLowerCase();
    var st = (document.getElementById('sdPathStatus') || {}).value || '';
    var shown = rows.filter(function (t) {
      if (st === 'available' && !t.isWeak) return false;
      if (st === 'completed' && t.isWeak) return false;
      return !q || String(t.topic_name || '').toLowerCase().indexOf(q) !== -1;
    });
    box.innerHTML = shown.length ? shown.map(topicRowHtml).join('') : '<div class="sd-empty"><b>No topics match your search.</b></div>';
  };

  window.sdTogglePathResult = function (topicId) {
    state.open[topicId] = !state.open[topicId];
    window.sdRenderPathTopics();
  };

  /* Path steps — same actions as the old student overview (Open Learning Chat, Start, Mark done, Practice again). */
  function renderSteps() {
    var box = document.getElementById('sdPathSteps');
    var card = document.getElementById('sdPathStepsCard');
    if (!box) return;
    var d = window.sdDashboard || {};
    var path = d.learning_path;
    // The combined "Learning Chat for all weak areas" step is not listed: each weak
    // topic above has its own Learning Chat.
    var items = ((path && path.items) || []).filter(function (item) {
      return !(item.item_type === 'practice' && item.item_id === 0);
    });
    if (!items.length) {
      if (card) card.hidden = true;
      return;
    }
    if (card) card.hidden = false;
    var weakProg = path.weak_area_progress || null;
    var sub = document.getElementById('sdPathStepsSub');
    var pct = path.percent != null ? Math.round(path.percent) : (path.total_count ? Math.round(100 * (path.completed_count || 0) / path.total_count) : 0);
    if (sub) {
      sub.textContent = weakProg && weakProg.total
        ? (weakProg.cleared + ' of ' + weakProg.total + ' topics cleared — ' + pct + '% done')
        : (pct + '% done');
    }
    box.innerHTML = items.map(function (item, i) {
      var isDone = item.status === 'completed';
      var isCurrent = !isDone && path.current_step && path.current_step.id === item.id;
      var action = '';
      if (isCurrent) {
        if (item.item_type === 'enrichment') {
          action = '<button type="button" class="sd-btn sd-btn-primary sd-btn-sm" onclick="openDeficiencyChat(false, \'enrichment\')">Start challenge</button>';
        } else {
          action = '<button type="button" class="sd-btn sd-btn-primary sd-btn-sm" onclick="lmsLaunchPathStep(\'' + escapeHtml(item.item_type) + '\',' + (item.item_id || 'null') + ',' + item.id + ')">Start</button>' +
            '<button type="button" class="sd-btn sd-btn-outline sd-btn-sm" onclick="markLmsPathItemComplete(' + item.id + ')">Mark done</button>';
        }
      }
      var pill = isDone ? '<span class="sd-pill grey">Completed</span>' : (isCurrent ? '<span class="sd-pill green">Current</span>' : '<span class="sd-pill">Up next</span>');
      return '<div class="sd-list-row"><div class="sd-num-bar' + (isDone ? ' grey' : '') + '">' + String(i + 1).padStart(2, '0') + '</div>' +
        '<div class="sd-row-body"><div class="sd-row-top"><div class="sd-title-chip"><div>' +
        '<h3>' + escapeHtml(item.title || item.label || 'Step') + '</h3>' +
        '<div class="sd-meta-line"><div><span class="sd-label">Type</span><b>' + escapeHtml(String(item.item_type || '').replace(/_/g, ' ')) + '</b></div>' +
        (item.completed_at ? '<div><span class="sd-label">Completed on</span><b>' + escapeHtml(window.sdFmtDate(item.completed_at)) + '</b></div>' : '') +
        '</div></div></div><div class="sd-side-actions">' + pill + action + '</div></div></div></div>';
    }).join('');
  }

  /* Old overview: mark a path step done (PUT /api/lms/students/me/learning-path). Also used by lmsLaunchPathStep. */
  window.markLmsPathItemComplete = async function (itemId) {
    try {
      await lmsApi('/api/lms/students/me/learning-path', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ item_id: itemId })
      });
      window.loadLmsStudentDashboard();
    } catch (err) {
      window.showToast(err.message || 'Failed', 'error', 3000);
    }
  };

  window.sdOnDashboard(function () {
    window.sdRenderPathTopics();
    renderSteps();
  });

  window.sdViews = window.sdViews || {};
  window.sdViews['learning-path'] = {
    onShow: function () {
      window.sdRenderPathTopics();
      renderSteps();
      window.loadLmsStudentDashboard();
    }
  };

  /* Learning path step actions */
  window.lmsLaunchPathStep = function (itemType, itemId, pathItemId) {
    if (itemType === 'lesson' && itemId) {
      if (typeof viewLesson === 'function') {
        viewLesson(itemId);
      } else {
        window.location.href = '/student_dashboard#lesson-' + itemId;
      }
      return;
    }
    if (itemType === 'quiz' && itemId) {
      if (typeof startLmsQuiz === 'function') {
        startLmsQuiz(itemId, null);
        lmsOpenModal('lmsStudentModal');
      } else {
        lmsShowToast('Open My Quizzes to take this quiz', 'error');
      }
      return;
    }
    if (itemType === 'practice') {
      if (itemId === 0 && typeof openDeficiencyChat === 'function') {
        openDeficiencyChat();
        return;
      }
      // Guided practice is hidden; send per-topic practice steps to that topic's Learning Chat.
      if (typeof openDeficiencyChat === 'function') {
        openDeficiencyChat(false, 'practice', Number(itemId) || 0);
      }
      return;
    }
    if (itemType === 'enrichment') {
      if (typeof openDeficiencyChat === 'function') {
        openDeficiencyChat(false, 'enrichment');
      }
      return;
    }
    if (itemType === 'reassessment') {
      if (typeof startLmsQuiz === 'function' && itemId && itemId > 5) {
        startLmsQuiz(itemId, null);
        if (typeof lmsOpenModal === 'function') lmsOpenModal('lmsStudentModal');
      } else {
        lmsShowToast('Complete the practice quiz for this topic first');
      }
      return;
    }
    if (pathItemId && typeof markLmsPathItemComplete === 'function') {
      markLmsPathItemComplete(pathItemId);
    }
  };

  document.addEventListener('pagehide', function () {
    if (diagState.attemptId && diagState.questions.length) {
      persistDiagAnswers().catch(function () {});
    }
  });
})();
